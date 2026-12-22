"""
NL-to-SQL retrieval phase: table pre-filtering, term/rule/tribal/example matching,
LLM table selection, and assembly of selected table objects + relationships.
"""
import asyncio
import logging
import time
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

from app.domain.nl_to_sql.prompts import table_selection_prompt

logger = logging.getLogger(__name__)

# Score filtering for Azure Search results.
#
# `client.py`'s `_vector_search()` overwrites Azure's raw @search.score (an RRF fusion
# of BM25 keyword rank + vector rank, unbounded and easily polluted by shared domain
# vocabulary — e.g. a question containing "spend" gives every KPI whose NAME contains
# "spend" a keyword hit regardless of relevance) with a genuine cosine similarity
# computed locally between the question vector and each candidate's own embedding.
# So the score here is trustworthy 0–1 cosine similarity again.
#
# Cosine similarity from embeddings clusters tightly (often 0.70–0.85 for both
# relevant and irrelevant results), so a ratio-only cutoff isn't enough — floor
# handles "everything came back weak", ratio handles "trim the tail below the top".
TERM_SCORE_FLOOR = 0.75
TERM_SCORE_RATIO_THRESHOLD = 0.90

EXAMPLE_SCORE_FLOOR = 0.78   # tighter — a mismatched example misleads SQL generation directly
EXAMPLE_SCORE_RATIO_THRESHOLD = 0.90

RULE_SCORE_FLOOR = 0.75
RULE_SCORE_RATIO_THRESHOLD = 0.90

TRIBAL_SCORE_FLOOR = 0.72    # looser — these are often broad contextual notes
TRIBAL_SCORE_RATIO_THRESHOLD = 0.90

MAX_TERMS = 8
MAX_EXAMPLES = 5
MAX_RULES = 8
MAX_TRIBAL = 5


def _score_cutoff(items: list, floor: float, ratio: float, max_keep: int) -> list:
    """Two-stage cutoff: drop anything below the absolute floor, then among
    survivors keep only those within `ratio` of the top score. Falls back to
    the single best item if nothing clears the floor. Caps at max_keep."""
    if not items:
        return []
    above_floor = [i for i in items if i.score >= floor]
    if above_floor:
        top_score = max(i.score for i in above_floor)
        result = sorted(
            (i for i in above_floor if i.score >= top_score * ratio),
            key=lambda i: i.score, reverse=True,
        )
        if result:
            return result[:max_keep]
    return [max(items, key=lambda i: i.score)]


def build_table_summary(t) -> str:
    schema = getattr(t, "schema_name", "") or ""
    name = t.table_name
    full_name = f"{schema}.{name}" if schema else name
    domain = getattr(t, "business_domain", "") or ""
    desc = (getattr(t, "description", "") or "")[:150]
    kpi = (getattr(t, "kpi_summary", "") or "")[:200]

    lines = [f"{full_name} [{domain}]" if domain else full_name]
    if desc:
        lines.append(f"  Description: {desc}")
    if kpi:
        kpi_lines = [k.strip() for k in kpi.split("\n") if k.strip() and k.strip() != "-"][:2]
        if kpi_lines:
            lines.append(f"  KPIs: {' | '.join(kpi_lines)}")

    # Deactivated columns (is_active=False, PK columns exempt/never deactivatable —
    # see ColumnInfo.is_active docstring) are excluded from context the same way
    # a deactivated table is.
    cols = [c for c in (getattr(t, "columns", []) or []) if getattr(c, "is_active", True)]
    key_col_lines = []
    for col in cols:
        ann = getattr(col, "annotation", None)
        if not ann:
            continue
        if ann.allowed_values:
            vals = ", ".join(ann.allowed_values[:5])
            key_col_lines.append(f"{col.name} (values: {vals})")
        elif ann.annotation_note:
            key_col_lines.append(f"{col.name} (note: {ann.annotation_note[:60]})")
    if key_col_lines:
        lines.append(f"  Key columns: {' | '.join(key_col_lines[:4])}")

    fks = getattr(t, "foreign_keys", []) or []
    if fks:
        targets = list(
            set(
                rel.get("to_table", "") if isinstance(rel, dict) else getattr(rel, "to_table", "")
                for rel in fks
            )
        )[:4]
        if targets:
            lines.append(f"  Joins to: {', '.join(targets)}")

    return "\n".join(lines)


def _build_schema_text(tables: list) -> str:
    lines = []
    for table in tables:
        schema = getattr(table, "schema_name", "") or ""
        name = table.table_name
        full_name = f"{schema}.{name}" if schema else name
        obj_type = getattr(table, "object_type", "TABLE").upper()

        lines.append(f"\n### {full_name} [{obj_type}]")

        desc = getattr(table, "description", None)
        if desc:
            lines.append(f"Description: {desc[:200]}")

        # Deactivated columns never reach the SQL-generation schema text (PK columns
        # are exempt/can't be deactivated — see ColumnInfo.is_active docstring).
        columns = [c for c in (getattr(table, "columns", []) or []) if getattr(c, "is_active", True)]
        if columns:
            lines.append("Columns:")
            for col in columns:
                ann = getattr(col, "annotation", None)

                flags = []
                if getattr(col, "is_primary_key", False):
                    flags.append("PK")
                if getattr(col, "is_foreign_key", False):
                    flags.append("FK")
                flag_str = f" [{', '.join(flags)}]" if flags else ""

                hints = []
                if ann:
                    if ann.business_alias:
                        hints.append(f'alias: "{ann.business_alias}"')
                    if ann.allowed_values:
                        vals = ", ".join(f'"{v}"' for v in ann.allowed_values[:8])
                        hints.append(f"values: [{vals}]")
                    if ann.annotation_note:
                        hints.append(f"note: {ann.annotation_note}")

                col_desc = getattr(col, "description", None)
                desc_str = f" — {col_desc[:80]}" if col_desc else ""
                hint_str = f"\n      → {' | '.join(hints)}" if hints else ""

                lines.append(f"  - {col.name} ({col.data_type}){flag_str}{desc_str}{hint_str}")
    return "\n".join(lines)


def _full_name(t) -> str:
    schema = getattr(t, "schema_name", "") or ""
    return f"{schema}.{t.table_name}" if schema else t.table_name


async def _select_tables(
    question: str,
    tables: list,
    llm_builder: Callable,
    terms=None,
    business_rules=None,
    tribal=None,
) -> list:
    """
    Two-tier table selection:
      Tier 1 — mandatory: tables explicitly mapped to matched KPI terms (enforced, no LLM).
      Tier 2 — supplemental: LLM picks additional tables from the remaining candidates.
    Returns a deduplicated list of fully-qualified table names.
    """
    # ── Tier 1: extract mandatory tables from KPI term mappings ──────────────
    mandatory: set = set()
    onto_lines: List[str] = []
    if terms:
        active_terms = [t for t in terms if getattr(t, "is_active", True)]
        for term in active_terms:
            mappings = getattr(term, "table_mappings", []) or []
            if not mappings:
                continue
            table_refs = list(
                set(
                    m.table_name if hasattr(m, "table_name") else m.get("table_name", "")
                    for m in mappings
                    if (m.table_name if hasattr(m, "table_name") else m.get("table_name", ""))
                )
            )[:3]
            if table_refs:
                mandatory.update(table_refs)
                synonyms = getattr(term, "synonyms", []) or []
                syn_str = f" (also: {', '.join(synonyms[:3])})" if synonyms else ""
                onto_lines.append(f"  '{term.term}'{syn_str} → {', '.join(table_refs)}")

    if mandatory:
        logger.info(f"[TableSelection] Tier-1 mandatory tables from KPI mappings: {sorted(mandatory)}")

    # Build the candidate pool for the LLM — exclude already-mandatory tables
    # so the prompt stays focused on supplemental selection.
    mandatory_short = {n.split(".")[-1] for n in mandatory}
    llm_candidates = [
        t for t in tables
        if _full_name(t) not in mandatory and t.table_name not in mandatory_short
    ]

    sem_tables = [t for t in llm_candidates if getattr(t, "schema_name", "") == "sem"]
    other_tables = [t for t in llm_candidates if getattr(t, "schema_name", "") != "sem"]

    # ── Build LLM context strings ─────────────────────────────────────────────
    onto_context = ""
    if onto_lines:
        onto_context = (
            "ALREADY-SELECTED TABLES (mandatory from KPI mappings — do NOT re-select these, "
            "only add supplemental tables if needed):\n" + "\n".join(onto_lines)
        )

    rules_context = ""
    if business_rules:
        table_rules = [
            r
            for r in business_rules
            if r.rule_type in ("always", "never")
            and any(
                keyword in r.rule.lower()
                for keyword in ["table", "view", "use", "from", "join", "sem.", "fact.", "dim."]
            )
        ][:5]
        if table_rules:
            rule_lines = [f"  [{r.rule_type.upper()}] {r.rule[:120]}" for r in table_rules]
            rules_context = "TABLE SELECTION RULES (must follow):\n" + "\n".join(rule_lines)

    tribal_context = ""
    if tribal:
        global_tribal = [
            tk for tk in tribal if getattr(tk, "scope", "global") == "global"
        ][:3]
        if global_tribal:
            tribal_lines = [f"  - {tk.title}: {tk.content[:100]}" for tk in global_tribal]
            tribal_context = (
                "INSTITUTIONAL KNOWLEDGE (context for table selection):\n"
                + "\n".join(tribal_lines)
            )

    # ── Tier 2: LLM supplemental selection ───────────────────────────────────
    llm_selected: list = []
    if llm_candidates:
        table_lines: List[str] = []
        if sem_tables:
            table_lines.append(
                "SEMANTIC VIEWS (pre-joined, pre-aggregated — "
                "STRONGLY PREFER for KPI/metric/aggregation questions):"
            )
            for t in sem_tables:
                table_lines.append(build_table_summary(t))
                table_lines.append("")

        table_lines.append("RAW TABLES (use when sem views don't cover the need):")
        for t in other_tables:
            table_lines.append(build_table_summary(t))
            table_lines.append("")

        table_list = "\n".join(table_lines)
        prompt = table_selection_prompt(
            question=question,
            table_list=table_list,
            onto_context=onto_context,
            rules_context=rules_context,
            tribal_context=tribal_context,
        )

        try:
            llm = llm_builder()
            response = await llm.ainvoke(prompt)
            content = response.content.strip().replace("```json", "").replace("```", "").strip()
            import json
            parsed = json.loads(content)
            if isinstance(parsed, list):
                llm_selected = parsed
                logger.info(f"[TableSelection] Tier-2 LLM supplemental tables: {llm_selected}")
        except Exception as e:
            logger.warning(f"Table selection LLM call failed: {e}")
            # Fallback: a few sem views + raw tables from the candidate pool
            llm_selected = [_full_name(t) for t in sem_tables[:2]]
            llm_selected += [_full_name(t) for t in other_tables[:3]]

    # ── Merge tiers, preserving order (mandatory first) ───────────────────────
    seen: set = set()
    final: List[str] = []
    for name in list(mandatory) + llm_selected:
        if name and name not in seen:
            seen.add(name)
            final.append(name)

    if not final:
        # Ultimate fallback: first sem view or first raw table
        fallback_pool = tables[:5]
        final = [_full_name(t) for t in fallback_pool]

    logger.info(f"[TableSelection] Final merged selection ({len(final)} tables): {final}")
    return final


async def build_query_context_deterministic(
    question: str,
    workspace_id: str,
    llm_builder: Callable,
    tables_loader: Callable,
    ontology_loader: Callable,
    emit: Callable,
) -> Dict[str, Any]:
    """
    Deterministic alternative to `build_query_context` (gated by
    `settings.DETERMINISTIC_INTENT_EXTRACTION`): catalog-grounded intent
    extraction replaces embedding-based term search entirely, and table
    selection is pure `table_mappings` set-intersection — no LLM table
    judgment, no Azure Search dependency. Business rules/tribal knowledge use
    the existing exact `applies_to`-vs-selected-tables matching as primary
    (query examples remain fuzzy-matched — the one piece with no catalog to
    ground against). See the approved plan for the full design.
    """
    from app.domain.nl_to_sql.intent_extraction import extract_query_intent, resolve_tables_deterministic

    # Exclude deactivated tables entirely — TableInfo.is_active=False means "excluded
    # from vector search and NL-to-SQL context" (see the field's own docstring in
    # connection/types.py), so an inactive table must never survive into table_mappings
    # resolution, business-rules/tribal matching, or schema text sent to SQL generation.
    tables = [t for t in (tables_loader() or []) if getattr(t, "is_active", True)]
    ontology = ontology_loader() or {}
    terms = [t for t in (ontology.get("terms") or []) if getattr(t, "is_active", True)]

    await emit({"type": "step", "step": 1, "name": "intent_extraction",
                "status": "running", "message": "Extracting KPIs/dimensions from the catalog…"})
    intent = await extract_query_intent(question, terms, llm_builder)
    kpi_terms = [t for t in terms if t.term in intent["kpis"]]
    dimension_terms = [t for t in terms if t.term in intent["dimensions"]]
    await emit({"type": "step", "step": 1, "name": "intent_extraction", "status": "done",
                "message": f"{len(kpi_terms)} KPI(s), {len(dimension_terms)} dimension(s) matched",
                "data": {"kpis": intent["kpis"], "dimensions": intent["dimensions"],
                          "unmatched": intent["unmatched"]}})

    await emit({"type": "step", "step": 2, "name": "table_resolution",
                "status": "running", "message": "Resolving tables deterministically…"})
    tables_by_name: Dict[str, Any] = {}
    for t in tables:
        tables_by_name[_full_name(t)] = t
        tables_by_name[t.table_name] = t

    # Compact join graph, built directly from the already-loaded tables
    # (no extra db round-trip needed).
    seen: set = set()
    for t in tables:
        for rel in list(getattr(t, "foreign_keys", None) or []) + list(getattr(t, "inferred_relationships", None) or []):
            from_table = getattr(rel, "from_table", None) or _full_name(t)
            to_table = getattr(rel, "to_table", None)
            from_col = getattr(rel, "from_column", None)
            to_col = getattr(rel, "to_column", None)
            if from_table and to_table:
                seen.add(f"{from_table}.{from_col} -> {to_table}.{to_col}")
    join_signals = sorted(seen)

    resolution = resolve_tables_deterministic(kpi_terms, dimension_terms, tables_by_name, join_signals)

    # A KPI flagged unavailable_at_requested_grain has no table backing it for this
    # question — it must not also appear in the "kpis"/matched_terms response as if
    # it were a normal resolved match, or a downstream consumer sees contradictory
    # signals (the KPI is "matched" AND "unavailable" at once). Drop it from the
    # matched set here; it's still fully described in unavailable_at_requested_grain.
    _unavailable_kpi_names = {u.get("kpi") for u in resolution["unavailable_at_requested_grain"]}
    if _unavailable_kpi_names:
        kpi_terms = [t for t in kpi_terms if t.term not in _unavailable_kpi_names]

    selected_table_names = resolution["selected_table_names"]
    # Dedupe by table identity (not just name) — a defensive backstop in case two
    # KPIs' table_mappings still reference the same table via names that weren't
    # canonicalized to equal strings (resolve_tables_deterministic already
    # canonicalizes internally; this catches anything that slips through).
    selected_table_objects = []
    _seen_table_ids: set = set()
    for n in selected_table_names:
        t = tables_by_name.get(n)
        if t is not None and id(t) not in _seen_table_ids:
            _seen_table_ids.add(id(t))
            selected_table_objects.append(t)

    # One-hop relationship expansion: table_mappings resolves to transaction/fact
    # tables, but those often need their directly-related master/dimension tables
    # (via foreign_keys/inferred_relationships) to actually answer the question —
    # e.g. a name/label column that only exists on the master table, not the fact
    # table. Pull in each selected table's directly-joined tables, one hop only
    # (not transitive/recursive — that would risk pulling in an unbounded chain).
    for t in list(selected_table_objects):
        for rel in list(getattr(t, "foreign_keys", None) or []) + list(getattr(t, "inferred_relationships", None) or []):
            to_table_name = getattr(rel, "to_table", None)
            if not to_table_name:
                continue
            related = tables_by_name.get(to_table_name) or tables_by_name.get(to_table_name.split(".")[-1])
            if related is not None and id(related) not in _seen_table_ids:
                _seen_table_ids.add(id(related))
                selected_table_objects.append(related)
                logger.info(f"[TableResolution] One-hop expansion: '{t.table_name}' -> pulled in related table '{to_table_name}'")

    await emit({"type": "step", "step": 2, "name": "table_resolution", "status": "done",
                "message": f"{len(selected_table_objects)} table(s) resolved",
                "data": {"tables": [t.table_name for t in selected_table_objects],
                          "unavailable_at_requested_grain": resolution["unavailable_at_requested_grain"]}})

    selected_names: set = set()
    for t in selected_table_objects:
        selected_names.add(t.table_name)
        if getattr(t, "schema_name", None):
            selected_names.add(_full_name(t))

    # ── Business rules / tribal knowledge — exact applies_to match, primary path ──
    business_rules = []
    for rule in (ontology.get("business_rules") or []):
        if rule.rule_type not in ("always", "never") or not getattr(rule, "is_active", True):
            continue
        applies_to = getattr(rule, "applies_to", []) or []
        if not applies_to:
            business_rules.append(rule)
            continue
        al = set(t.lower() for t in applies_to)
        ash = set(t.split(".")[-1].lower() for t in applies_to)
        names_lower = set(n.lower() for n in selected_names)
        short = set(n.split(".")[-1].lower() for n in selected_names)
        if al & names_lower or ash & short:
            business_rules.append(rule)

    tribal_knowledge = []
    for tk in (ontology.get("tribal_knowledge") or []):
        if not getattr(tk, "is_active", True):
            continue
        scope = getattr(tk, "scope", "global")
        applies_to = getattr(tk, "applies_to", []) or []
        if scope == "global" or not applies_to or scope == "time-bound":
            tribal_knowledge.append(tk)
            continue
        al = set(t.lower() for t in applies_to)
        ash = set(t.split(".")[-1].lower() for t in applies_to)
        names_lower = set(n.lower() for n in selected_names)
        short = set(n.split(".")[-1].lower() for n in selected_names)
        if al & names_lower or ash & short:
            tribal_knowledge.append(tk)

    # ── Query examples — stays fuzzy on purpose (no catalog to ground against) ──
    matched_examples = []
    query_examples = ontology.get("query_examples") or []
    if query_examples:
        try:
            from rapidfuzz import fuzz
            scored = []
            for ex in query_examples:
                if not getattr(ex, "is_active", True):
                    continue
                scored.append((fuzz.token_set_ratio(question.lower(), ex.natural_language.lower()), ex))
            scored.sort(key=lambda x: x[0], reverse=True)
            matched_examples = [ex for score, ex in scored if score >= 60][:3]
            if not matched_examples and scored:
                matched_examples = [ex for _, ex in scored[:2]]
        except ImportError:
            logger.warning("rapidfuzz not installed — skipping example matching")

    # Same scan as build_query_context's assembly step: any FK/inferred relationship
    # on a selected table pointing at another selected table. This covers the case
    # where two KPIs each independently resolved to their own table (Section 2's
    # per-KPI resolution) — the tables' own relationship data is what actually
    # surfaces the join needed to combine them, not the grain-mismatch fallback below.
    active_relationships = []
    for table in selected_table_objects:
        all_rels: list = []
        if getattr(table, "foreign_keys", None):
            all_rels.extend(table.foreign_keys)
        if getattr(table, "inferred_relationships", None):
            all_rels.extend(table.inferred_relationships)
        for rel in all_rels:
            to_table = getattr(rel, "to_table", "")
            to_table_short = to_table.split(".")[-1] if "." in to_table else to_table
            if to_table in selected_names or to_table_short in selected_names:
                active_relationships.append(rel)

    # Plus any join explicitly found during grain-mismatch-avoidance resolution
    # (Section 2 step 4's "same grain, different table" branch) — these tables may
    # not have been in `selected_table_objects`' own FK data if the join was only
    # discoverable via the compact join-signal graph.
    seen_rel_pairs = {(getattr(r, "from_table", ""), getattr(r, "to_table", "")) for r in active_relationships}
    for pair in resolution["join_pairs"]:
        key = (pair["from_table"], pair["to_table"])
        if key not in seen_rel_pairs:
            active_relationships.append(SimpleNamespace(
                from_table=pair["from_table"], to_table=pair["to_table"],
                from_column=None, to_column=None, join_instruction=pair["join_instruction"],
            ))

    return {
        "selected_tables": selected_table_objects,
        "matched_terms": kpi_terms + dimension_terms,
        "business_rules": business_rules,
        "tribal_knowledge": tribal_knowledge,
        "matched_examples": matched_examples,
        "relationships": active_relationships,
        "kpis": kpi_terms,
        "dimensions": dimension_terms,
        "filters": intent["filters"],
        "grain": intent["grain"],
        "time_period": intent["time_period"],
        "ranking": intent["ranking"],
        "unmatched": intent["unmatched"],
        "unavailable_at_requested_grain": resolution["unavailable_at_requested_grain"],
        "_timings": {},
        "_meta": {
            "tables_count": len(tables),
            "ontology_terms_count": len(terms),
        },
    }


async def build_query_context(
    question: str,
    workspace_id: str,
    llm_builder: Callable,
    tables_loader: Callable,
    ontology_loader: Optional[Callable],
    emit: Callable,
) -> Dict[str, Any]:
    """
    Runs the retrieval phase (steps 1-7) without generating SQL.

    Injected callables:
      tables_loader()         -> list of TableInfo (from MySQL, for fallback path)
      ontology_loader()       -> dict with keys: terms, business_rules, tribal_knowledge, query_examples
                                 (None disables MySQL ontology fallback)
      emit(event: dict)       -> async progress callback (no-op if None)
    """
    _timings: Dict[str, int] = {}
    _t0 = time.perf_counter()

    def _mark(name: str, since: float) -> float:
        now = time.perf_counter()
        _timings[name] = int((now - since) * 1000)
        return now

    from app.search.client import azure_search_client as _asc

    azure_on = _asc.is_configured()

    context: Optional[Dict] = None
    tables: list = []

    def _ensure_context():
        nonlocal context, tables
        if context is None and tables_loader is not None:
            try:
                context = {"tables": tables_loader()}
                tables = context["tables"]
            except Exception as e:
                logger.warning(f"tables_loader failed: {e}")
                context = {"tables": []}
                tables = []
        return context

    if not azure_on:
        _ensure_context()
        if not tables:
            raise ValueError("No tables found for this workspace")
    _mark("context_load", _t0)

    q_vector = None
    _t_embed = time.perf_counter()
    if azure_on:
        q_vector = await asyncio.to_thread(_asc.embed, question)
        if not q_vector:
            azure_on = False
            _ensure_context()
            if not tables:
                raise ValueError("No tables found for this workspace")
    _mark("embedding", _t_embed)

    ontology: Optional[Dict] = None
    if not azure_on and ontology_loader is not None:
        _t_onto = time.perf_counter()
        try:
            ontology = ontology_loader()
        except Exception as e:
            logger.warning(f"ontology_loader failed: {e}")
            ontology = None
        _mark("ontology_load", _t_onto)

    all_rules: list = []
    if ontology and ontology.get("business_rules"):
        all_rules = [
            r
            for r in ontology["business_rules"]
            if r.rule_type in ("always", "never") and getattr(r, "is_active", True)
        ]

    # ── Per-step coroutines ─────────────────────────────────────────────────

    async def _do_terms():
        await emit({"type": "step", "step": 1, "name": "term_matching",
                    "status": "running", "message": "Matching business terms…"})
        result = []
        if azure_on:
            raw = await asyncio.to_thread(_asc.search_terms, question, workspace_id, 15, q_vector,
                                          data_scope_in=["structured", "both"])
            all_terms = [
                SimpleNamespace(
                    id=t["id"], term=t["term"], synonyms=t["synonyms"],
                    definition=t["definition"], formula=t["formula"],
                    category=t["category"], is_active=t["is_active"],
                    table_mappings=t.get("table_mappings") or [],
                    notes=None,
                    score=float(t.get("@search.score", 1.0)),
                )
                for t in raw
            ]
            result = _score_cutoff(all_terms, TERM_SCORE_FLOOR, TERM_SCORE_RATIO_THRESHOLD, MAX_TERMS)
            logger.info(
                f"[AzureSearch] Step 1: {len(all_terms)} terms fetched, "
                f"{len(result)} kept (floor={TERM_SCORE_FLOOR}, ratio={TERM_SCORE_RATIO_THRESHOLD}, max={MAX_TERMS}). "
                f"Scores: {[round(t.score, 3) for t in all_terms]}"
            )
        elif ontology and ontology.get("terms"):
            ql = question.lower()
            for term in ontology["terms"]:
                if not getattr(term, "is_active", True):
                    continue
                syns = [s.lower() for s in (getattr(term, "synonyms", None) or [])]
                if term.term.lower() in ql or any(s in ql for s in syns):
                    result.append(term)
        await emit({"type": "step", "step": 1, "name": "term_matching", "status": "done",
                    "message": f"{len(result)} business term{'s' if len(result) != 1 else ''} matched",
                    "data": {"count": len(result), "terms": [getattr(t, "term", "") for t in result]}})
        return result

    async def _do_prefilter():
        await emit({"type": "step", "step": 2, "name": "table_prefilter",
                    "status": "running", "message": "Finding relevant tables via vector search…"})
        narrowed = []
        if azure_on:
            narrowed = await asyncio.to_thread(
                _asc.search_tables_full, question, workspace_id, 15, q_vector
            )
            if narrowed:
                logger.info(f"[AzureSearch] Step 2: {len(narrowed)} candidate tables (full schema) via vector search")
        if not narrowed:
            _ensure_context()
            src = (context.get("tables") if context else []) or []
            narrowed = [t for t in src if getattr(t, "is_active", True)]
        await emit({"type": "step", "step": 2, "name": "table_prefilter", "status": "done",
                    "message": f"{len(narrowed)} candidate table{'s' if len(narrowed) != 1 else ''} found",
                    "data": {"count": len(narrowed)}})
        return narrowed

    async def _do_examples():
        await emit({"type": "step", "step": 6, "name": "example_matching",
                    "status": "running", "message": "Finding similar query examples…"})
        result = []
        if azure_on:
            raw = await asyncio.to_thread(_asc.search_examples, question, workspace_id, 8, q_vector)
            all_examples = [
                SimpleNamespace(
                    id=e["id"], natural_language=e["natural_language"], sql=e["sql"],
                    tags=e["tags"], tables_involved=e["tables_involved"], is_active=True,
                    score=float(e.get("@search.score", 1.0)),
                )
                for e in raw
            ]
            result = _score_cutoff(all_examples, EXAMPLE_SCORE_FLOOR, EXAMPLE_SCORE_RATIO_THRESHOLD, MAX_EXAMPLES)
            logger.info(
                f"[AzureSearch] Step 5: {len(all_examples)} examples fetched, "
                f"{len(result)} kept (floor={EXAMPLE_SCORE_FLOOR}, ratio={EXAMPLE_SCORE_RATIO_THRESHOLD}, max={MAX_EXAMPLES}). "
                f"Scores: {[round(e.score, 3) for e in all_examples]}"
            )
        elif ontology and ontology.get("query_examples"):
            try:
                from rapidfuzz import fuzz
                scored = []
                for ex in ontology["query_examples"]:
                    if not getattr(ex, "is_active", True):
                        continue
                    scored.append((fuzz.token_set_ratio(question.lower(), ex.natural_language.lower()), ex))
                scored.sort(key=lambda x: x[0], reverse=True)
                result = [ex for score, ex in scored if score >= 60][:3]
                if not result and scored:
                    result = [ex for _, ex in scored[:2]]
            except ImportError:
                logger.warning("rapidfuzz not installed — skipping example matching")
        await emit({"type": "step", "step": 6, "name": "example_matching", "status": "done",
                    "message": f"{len(result)} similar example{'s' if len(result) != 1 else ''} found",
                    "data": {"count": len(result), "examples": [getattr(e, "natural_language", "") for e in result]}})
        return result

    async def _do_rules(selected_names):
        await emit({"type": "step", "step": 4, "name": "rule_matching",
                    "status": "running", "message": "Matching business rules…"})
        result = []
        if azure_on:
            raw = await asyncio.to_thread(_asc.search_rules, question, workspace_id, 10, q_vector,
                                          data_scope_in=["structured", "both"])
            all_rules_ns = [
                SimpleNamespace(
                    id=r["id"], rule=r["rule"], rule_type=r["rule_type"],
                    applies_to=r["applies_to"], is_active=True,
                    score=float(r.get("@search.score", 1.0)),
                )
                for r in raw
            ]
            result = _score_cutoff(all_rules_ns, RULE_SCORE_FLOOR, RULE_SCORE_RATIO_THRESHOLD, MAX_RULES)
            logger.info(
                f"[AzureSearch] Step 3a: {len(all_rules_ns)} rules fetched, {len(result)} kept "
                f"(floor={RULE_SCORE_FLOOR}, ratio={RULE_SCORE_RATIO_THRESHOLD}, max={MAX_RULES}). "
                f"Scores: {[round(r.score, 3) for r in all_rules_ns]}"
            )
        elif ontology and ontology.get("business_rules"):
            names_lower = set(n.lower() for n in selected_names)
            short = set(n.split(".")[-1].lower() for n in selected_names)
            for rule in ontology["business_rules"]:
                if rule.rule_type not in ("always", "never") or not getattr(rule, "is_active", True):
                    continue
                applies_to = getattr(rule, "applies_to", []) or []
                if not applies_to:
                    result.append(rule)
                    continue
                al = set(t.lower() for t in applies_to)
                ash = set(t.split(".")[-1].lower() for t in applies_to)
                if al & names_lower or ash & short:
                    result.append(rule)
        await emit({"type": "step", "step": 4, "name": "rule_matching", "status": "done",
                    "message": f"{len(result)} rule{'s' if len(result) != 1 else ''} matched",
                    "data": {"count": len(result)}})
        return result

    async def _do_tribal(selected_names):
        await emit({"type": "step", "step": 5, "name": "tribal_knowledge",
                    "status": "running", "message": "Retrieving tribal knowledge…"})
        result = []
        if azure_on:
            raw = await asyncio.to_thread(_asc.search_tribal, question, workspace_id, 5, q_vector,
                                          data_scope_in=["structured", "both"])
            all_tribal_ns = [
                SimpleNamespace(
                    id=t["id"], title=t["title"], content=t["content"], scope=t["scope"],
                    applies_to=t["applies_to"], time_range=t["time_range"], is_active=True,
                    score=float(t.get("@search.score", 1.0)),
                )
                for t in raw
            ]
            # Global-scope entries are institutional knowledge meant to always surface,
            # not question-specific matches — keep them regardless of score.
            always_keep = [t for t in all_tribal_ns if t.scope == "global"]
            scored_pool = [t for t in all_tribal_ns if t.scope != "global"]
            filtered = _score_cutoff(scored_pool, TRIBAL_SCORE_FLOOR, TRIBAL_SCORE_RATIO_THRESHOLD, MAX_TRIBAL)
            seen_ids = {t.id for t in always_keep}
            result = always_keep + [t for t in filtered if t.id not in seen_ids]
            logger.info(
                f"[AzureSearch] Step 3b: {len(all_tribal_ns)} tribal entries fetched, {len(result)} kept "
                f"(floor={TRIBAL_SCORE_FLOOR}, ratio={TRIBAL_SCORE_RATIO_THRESHOLD}, max={MAX_TRIBAL}, "
                f"{len(always_keep)} global always-kept). "
                f"Scores: {[round(t.score, 3) for t in all_tribal_ns]}"
            )
        elif ontology and ontology.get("tribal_knowledge"):
            names_lower = set(n.lower() for n in selected_names)
            short = set(n.split(".")[-1].lower() for n in selected_names)
            for tk in ontology["tribal_knowledge"]:
                if not getattr(tk, "is_active", True):
                    continue
                scope = getattr(tk, "scope", "global")
                applies_to = getattr(tk, "applies_to", []) or []
                if scope == "global" or not applies_to or scope == "time-bound":
                    result.append(tk)
                    continue
                al = set(t.lower() for t in applies_to)
                ash = set(t.split(".")[-1].lower() for t in applies_to)
                if al & names_lower or ash & short:
                    result.append(tk)
        await emit({"type": "step", "step": 5, "name": "tribal_knowledge", "status": "done",
                    "message": f"{len(result)} knowledge entr{'ies' if len(result) != 1 else 'y'} matched",
                    "data": {"count": len(result)}})
        return result

    # ── Orchestration ─────────────────────────────────────────────────────
    _t_orch = time.perf_counter()
    if azure_on:
        term_task    = asyncio.create_task(_do_terms())
        rules_task   = asyncio.create_task(_do_rules(set()))
        tribal_task  = asyncio.create_task(_do_tribal(set()))
        example_task = asyncio.create_task(_do_examples())

        tables = await _do_prefilter()
        matched_terms       = await term_task
        always_never_rules  = await rules_task
        relevant_tribal     = await tribal_task
        _t_llm = _mark("vector_searches", _t_orch)

        await emit({"type": "step", "step": 3, "name": "table_selection",
                    "status": "running", "message": "LLM selecting the most relevant tables…"})
        selected_table_names = await _select_tables(
            question, tables, llm_builder,
            terms=matched_terms, business_rules=always_never_rules, tribal=relevant_tribal,
        )
        _t_gather = _mark("table_selection_llm", _t_llm)
        await emit({"type": "step", "step": 3, "name": "table_selection", "status": "done",
                    "message": f"{len(selected_table_names)} table{'s' if len(selected_table_names) != 1 else ''} selected",
                    "data": {"tables": list(selected_table_names)}})

        matched_examples = await example_task
        _mark("examples_after_llm", _t_gather)
    else:
        term_task    = asyncio.create_task(_do_terms())
        example_task = asyncio.create_task(_do_examples())

        tables = await _do_prefilter()
        _t_llm = _mark("vector_prefilter", _t_orch)
        await emit({"type": "step", "step": 3, "name": "table_selection",
                    "status": "running", "message": "LLM selecting the most relevant tables…"})
        selected_table_names = await _select_tables(
            question, tables, llm_builder,
            terms=ontology.get("terms") if ontology else None,
            business_rules=all_rules,
            tribal=ontology.get("tribal_knowledge") if ontology else None,
        )
        _t_gather = _mark("table_selection_llm", _t_llm)
        await emit({"type": "step", "step": 3, "name": "table_selection", "status": "done",
                    "message": f"{len(selected_table_names)} table{'s' if len(selected_table_names) != 1 else ''} selected",
                    "data": {"tables": list(selected_table_names)}})

        matched_terms, matched_examples = await asyncio.gather(term_task, example_task)
        always_never_rules, relevant_tribal = await asyncio.gather(
            _do_rules(set(selected_table_names)),
            _do_tribal(set(selected_table_names)),
        )
        _mark("other_searches_after_llm", _t_gather)

    logger.info(f"Rules: {len(always_never_rules)} of {len(all_rules)} rules matched selected tables")
    logger.info(f"Tribal knowledge: {len(relevant_tribal)} entries matched")

    _t_assembly = time.perf_counter()

    selected_table_objects = []
    for t in tables:
        full_name = (
            f"{t.schema_name}.{t.table_name}"
            if hasattr(t, "schema_name") and t.schema_name
            else t.table_name
        )
        if full_name in selected_table_names or t.table_name in selected_table_names:
            selected_table_objects.append(t)

    # Mandatory tables from KPI mappings may not have been in the vector prefilter pool.
    # Check if any selected names are still unresolved and load them from the full table list.
    resolved_names: set = set()
    for t in selected_table_objects:
        resolved_names.add(t.table_name)
        if hasattr(t, "schema_name") and t.schema_name:
            resolved_names.add(f"{t.schema_name}.{t.table_name}")

    unresolved = [n for n in selected_table_names if n not in resolved_names
                  and n.split(".")[-1] not in resolved_names]
    if unresolved:
        _ensure_context()
        # is_active=False must stay excluded even in this full-pool fallback lookup
        # (the field's contract, per connection/types.py, is "excluded from ... NL-to-SQL
        # context" — a deactivated table must never be pulled back in here either).
        full_pool = [
            t for t in ((context.get("tables") if context else []) or [])
            if getattr(t, "is_active", True)
        ]
        for t in full_pool:
            full_name = (
                f"{t.schema_name}.{t.table_name}"
                if hasattr(t, "schema_name") and t.schema_name
                else t.table_name
            )
            if (full_name in unresolved or t.table_name in unresolved) and t not in selected_table_objects:
                selected_table_objects.append(t)
                logger.info(f"[TableSelection] Resolved mandatory table from full pool: {full_name}")

    selected_names: set = set()
    for t in selected_table_objects:
        selected_names.add(t.table_name)
        if hasattr(t, "schema_name") and t.schema_name:
            selected_names.add(f"{t.schema_name}.{t.table_name}")

    active_relationships = []
    for table in selected_table_objects:
        all_rels: list = []
        if hasattr(table, "foreign_keys") and table.foreign_keys:
            all_rels.extend(table.foreign_keys)
        if hasattr(table, "inferred_relationships") and table.inferred_relationships:
            all_rels.extend(table.inferred_relationships)
        for rel in all_rels:
            to_table = getattr(rel, "to_table", "")
            to_table_short = to_table.split(".")[-1] if "." in to_table else to_table
            if to_table in selected_names or to_table_short in selected_names:
                active_relationships.append(rel)

    _mark("assembly", _t_assembly)
    _timings["total_build_context"] = int((time.perf_counter() - _t0) * 1000)

    return {
        "selected_tables": selected_table_objects,
        "matched_terms": matched_terms,
        "business_rules": always_never_rules,
        "tribal_knowledge": relevant_tribal,
        "matched_examples": matched_examples,
        "relationships": active_relationships,
        "_timings": _timings,
        "_meta": {
            "tables_count": len(context.get("tables", [])) if context else len(tables),
            "ontology_terms_count": (
                len(ontology.get("terms", []) or []) if ontology else len(matched_terms)
            ),
        },
    }
