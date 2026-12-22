"""
Catalog-grounded intent extraction + deterministic table resolution.

Alternative to the embedding-driven `_do_terms()`/`_select_tables()` pair in
`retrieval.py`, for deployments with a small, well-curated ontology (gated by
`settings.DETERMINISTIC_INTENT_EXTRACTION`). One LLM call selects KPIs/dimensions
from the exact catalog (no free extraction, no embedding search); everything
downstream — table selection — is deterministic `table_mappings` set-intersection,
no further LLM judgment.

See the design in the approved plan (`Intent Extraction + Deterministic Table
Resolution`) for the full rationale.
"""
import json
import logging
from datetime import date
from typing import Any, Callable, Dict, List, Optional

from app.domain.nl_to_sql.prompts import intent_extraction_prompt

logger = logging.getLogger(__name__)


def _full_table_name(table_name: str, schema_name: Optional[str]) -> str:
    return f"{schema_name}.{table_name}" if schema_name else table_name


async def extract_query_intent(
    question: str,
    terms: List[Any],
    llm_builder: Callable,
) -> Dict[str, Any]:
    """
    One catalog-grounded LLM call. `terms` is the full active ontology term
    catalog (both KPI and Dimension categories) — only `term`/`group_name`/
    `definition`/`synonyms` are shown to the LLM (no `formula`, not needed to
    decide *which* terms apply).

    Returns {"kpis": [...], "dimensions": [...], "filters": [...],
             "grain": str|None, "time_period": str|None, "unmatched": [...],
             "ranking": {"direction", "n", "by"}|None}
    """
    active_terms = [t for t in terms if getattr(t, "is_active", True)]
    empty = {"kpis": [], "dimensions": [], "filters": [], "grain": None,
             "time_period": None, "unmatched": [], "ranking": None}
    if not active_terms:
        return empty

    catalog_lines = []
    for t in active_terms:
        synonyms = getattr(t, "synonyms", None) or []
        syn_str = f" (also called: {', '.join(synonyms)})" if synonyms else ""
        group = getattr(t, "group_name", None)
        group_str = f" [group: {group}]" if group else ""
        catalog_lines.append(
            f"- [{getattr(t, 'category', 'KPI')}]{group_str} {t.term}{syn_str}: {t.definition}"
        )
    catalog_text = "\n".join(catalog_lines)

    prompt = intent_extraction_prompt(
        question=question,
        catalog_text=catalog_text,
        current_date=date.today().isoformat(),
    )

    fallback = empty

    try:
        llm = llm_builder()
        response = await llm.ainvoke(prompt)
        content = response.content.strip().replace("```json", "").replace("```", "").strip()
        parsed = json.loads(content)
    except Exception as e:
        logger.warning(f"[IntentExtraction] LLM call/parse failed: {e}")
        return fallback

    if not isinstance(parsed, dict):
        return fallback

    catalog_term_names = {t.term for t in active_terms}

    def _keep_known(names):
        if not isinstance(names, list):
            return []
        return [n for n in names if n in catalog_term_names]

    kpis = _keep_known(parsed.get("kpis"))
    dimensions = _keep_known(parsed.get("dimensions"))

    filters = []
    raw_filters = parsed.get("filters")
    if isinstance(raw_filters, list):
        for f in raw_filters:
            if isinstance(f, dict) and f.get("dimension") in catalog_term_names and f.get("value"):
                filters.append({"dimension": f["dimension"], "value": f["value"]})

    unmatched = parsed.get("unmatched")
    unmatched = [u for u in unmatched if isinstance(u, str)] if isinstance(unmatched, list) else []

    # Safety net: the LLM can be inconsistent about actually using the synonyms
    # list even when a term's own curated synonym is an exact (case-insensitive)
    # match for an "unmatched" phrase. This isn't fuzzy/embedding retrieval —
    # it's validating against the authoritative synonym list the LLM was
    # already given, catching the model's own inconsistency rather than
    # reintroducing keyword search.
    if unmatched:
        exact_lookup: Dict[str, Any] = {}
        for t in active_terms:
            exact_lookup[t.term.strip().lower()] = t
            for syn in (getattr(t, "synonyms", None) or []):
                exact_lookup.setdefault(syn.strip().lower(), t)

        still_unmatched = []
        for phrase in unmatched:
            key = phrase.strip().lower()
            hit = exact_lookup.get(key)
            if hit is not None:
                if getattr(hit, "category", "KPI") == "Dimension":
                    if hit.term not in dimensions:
                        dimensions.append(hit.term)
                else:
                    if hit.term not in kpis:
                        kpis.append(hit.term)
                logger.info(f"[IntentExtraction] Reconciled unmatched '{phrase}' -> exact synonym match '{hit.term}'")
                continue
            still_unmatched.append(phrase)
        unmatched = still_unmatched

    logger.info(
        f"[IntentExtraction] kpis={kpis} dimensions={dimensions} "
        f"grain={parsed.get('grain')!r} time_period={parsed.get('time_period')!r} unmatched={unmatched}"
    )

    return {
        "kpis": kpis,
        "dimensions": dimensions,
        "filters": filters,
        "grain": parsed.get("grain") if isinstance(parsed.get("grain"), str) else None,
        "time_period": parsed.get("time_period") if isinstance(parsed.get("time_period"), str) else None,
        "ranking": _validate_ranking(parsed.get("ranking"), kpis),
        "unmatched": unmatched,
    }


def _validate_ranking(raw: Any, kpis: List[str]) -> Optional[Dict[str, Any]]:
    """Validate the LLM's "ranking" object — direction must be "top"/"bottom",
    n must be an int if present, and "by" (if given) must be one of the already
    -resolved catalog KPI terms, not an invented free-text metric name."""
    if not isinstance(raw, dict):
        return None
    direction = raw.get("direction")
    if direction not in ("top", "bottom"):
        return None
    n = raw.get("n")
    n = n if isinstance(n, int) else None
    by = raw.get("by")
    by = by if isinstance(by, str) and by in kpis else None
    return {"direction": direction, "n": n, "by": by}


def _canonicalize(name: str, tables_by_name: Dict[str, Any]) -> str:
    """Resolve a table_mappings name to the actual loaded table's own canonical
    name, so two mappings that reference the same physical table in different
    forms (e.g. one qualified `dbo.Foo`, another bare `Foo` because a KPI's
    mapping row has schema_name=null) collapse to one identity instead of being
    treated as two different tables by set operations / dedup. Falls back to
    the raw name unchanged if it isn't found in the loaded table pool (e.g. the
    ontology mapping references a table that hasn't been synced/extracted)."""
    t = tables_by_name.get(name)
    if t is None:
        # Try the bare/short form too, in case `name` came in schema-qualified
        # but the loader only indexed it under the short name (or vice versa).
        t = tables_by_name.get(name.split(".")[-1])
    if t is None:
        return name
    schema_name = getattr(t, "schema_name", None)
    table_name = getattr(t, "table_name", None) or name
    return f"{schema_name}.{table_name}" if schema_name else table_name


def _term_candidate_tables(term: Any, tables_by_name: Dict[str, Any]) -> List[str]:
    """Ordered, de-duplicated candidate table names from a term's
    `table_mappings`, canonicalized against the loaded table pool so the same
    physical table is never counted twice under different name forms. Order is
    treated as a priority ranking (first-listed = preferred/coarser, per the
    confirmed tie-break rule)."""
    mappings = getattr(term, "table_mappings", None) or []
    seen: set = set()
    out: List[str] = []
    for m in mappings:
        table_name = m.table_name if hasattr(m, "table_name") else m.get("table_name")
        schema_name = m.schema_name if hasattr(m, "schema_name") else m.get("schema_name")
        if not table_name:
            continue
        raw = _full_table_name(table_name, schema_name)
        full = _canonicalize(raw, tables_by_name)
        if full not in seen:
            seen.add(full)
            out.append(full)
    return out


def _find_join_path(table_a: str, table_b: str, join_signals: List[str]) -> Optional[Dict[str, str]]:
    """Look for a direct 'TableA.col -> TableB.col' (either direction) in the
    compact join-signal strings built from the already-loaded tables
    (see build_query_context_deterministic in retrieval.py)."""
    a_short = table_a.split(".")[-1]
    b_short = table_b.split(".")[-1]
    for sig in join_signals:
        try:
            left, right = sig.split(" -> ")
            from_table = left.rsplit(".", 1)[0]
            to_table = right.rsplit(".", 1)[0]
        except ValueError:
            continue
        from_short = from_table.split(".")[-1]
        to_short = to_table.split(".")[-1]
        if {from_short, to_short} == {a_short, b_short} or {from_table, to_table} == {table_a, table_b}:
            return {"from_table": from_table, "to_table": to_table, "join_instruction": sig}
    return None


def resolve_tables_deterministic(
    kpi_terms: List[Any],
    dimension_terms: List[Any],
    tables_by_name: Dict[str, Any],
    join_signals: List[str],
) -> Dict[str, Any]:
    """
    Per-KPI deterministic table resolution (see plan Section 2). Returns:
      {
        "selected_table_names": [...],
        "join_pairs": [{"from_table", "to_table", "join_instruction"}, ...],
        "unavailable_at_requested_grain": [{"kpi", "requested_dimension", "max_grain"}, ...],
      }
    """
    dim_candidate_sets = [set(_term_candidate_tables(d, tables_by_name)) for d in dimension_terms]
    dim_intersection: Optional[set] = None
    for s in dim_candidate_sets:
        dim_intersection = s if dim_intersection is None else (dim_intersection & s)

    def _grain(name: str) -> Optional[int]:
        t = tables_by_name.get(name)
        return getattr(t, "grain_level", None) if t is not None else None

    selected_table_names: List[str] = []
    join_pairs: List[Dict[str, str]] = []
    unavailable: List[Dict[str, str]] = []

    if not kpi_terms:
        # No KPI resolved — nothing to anchor table resolution to. Still return
        # any dimension-only tables so a pure dimension question isn't empty.
        if dim_intersection:
            selected_table_names = sorted(dim_intersection)[:1]
        return {
            "selected_table_names": selected_table_names,
            "join_pairs": join_pairs,
            "unavailable_at_requested_grain": unavailable,
        }

    for kpi in kpi_terms:
        kpi_candidates = _term_candidate_tables(kpi, tables_by_name)
        kpi_set = set(kpi_candidates)

        survivors = (kpi_set & dim_intersection) if dim_intersection is not None else kpi_set

        if len(survivors) == 1:
            chosen = next(iter(survivors))
            selected_table_names.append(chosen)
            continue

        if len(survivors) > 1:
            # Prefer first-listed mapping = coarser/default, per confirmed tie-break.
            # Fall back to highest grain_level (coarsest, per our numbering — see
            # TableInfo.grain_level docstring) among survivors when grain data exists.
            ordered = [n for n in kpi_candidates if n in survivors]
            graded = [n for n in ordered if _grain(n) is not None]
            chosen = max(graded, key=_grain) if graded else ordered[0]
            selected_table_names.append(chosen)
            continue

        # Zero survivors — tell apart "different table, same grain" (joinable)
        # from "grain mismatch" (not joinable, must be flagged), using grain_level.
        if not kpi_set or dim_intersection is None or not dim_intersection:
            # No dimension constraint at all, or KPI itself has no mapped table —
            # nothing to resolve/flag here.
            if kpi_candidates:
                selected_table_names.append(kpi_candidates[0])
            continue

        kpi_finest = min((_grain(n) for n in kpi_candidates if _grain(n) is not None), default=None)
        dim_grains = [_grain(n) for n in dim_intersection if _grain(n) is not None]
        dim_finest = min(dim_grains) if dim_grains else None

        grain_mismatch = (
            kpi_finest is not None and dim_finest is not None and dim_finest < kpi_finest
        )

        if grain_mismatch:
            unavailable.append({
                "kpi": getattr(kpi, "term", ""),
                "requested_dimension": ", ".join(getattr(d, "term", "") for d in dimension_terms),
                "max_grain": str(kpi_finest),
            })
            continue

        # Same-grain (or ungraded), different table — attempt a deterministic join.
        joined = False
        for kpi_table in kpi_candidates:
            for dim_table in dim_intersection:
                path = _find_join_path(kpi_table, dim_table, join_signals)
                if path:
                    selected_table_names.append(kpi_table)
                    selected_table_names.append(dim_table)
                    join_pairs.append(path)
                    joined = True
                    break
            if joined:
                break

        if not joined:
            # No known join path either — genuinely unresolvable for this KPI.
            # Fall back to including the KPI's own primary table so the caller
            # at least has partial context, but flag it as an open ambiguity.
            if kpi_candidates:
                selected_table_names.append(kpi_candidates[0])
            unavailable.append({
                "kpi": getattr(kpi, "term", ""),
                "requested_dimension": ", ".join(getattr(d, "term", "") for d in dimension_terms),
                "max_grain": "unknown (no join path found)",
            })

    # De-dupe, preserve order
    seen: set = set()
    final: List[str] = []
    for n in selected_table_names:
        if n and n not in seen:
            seen.add(n)
            final.append(n)

    return {
        "selected_table_names": final,
        "join_pairs": join_pairs,
        "unavailable_at_requested_grain": unavailable,
    }
