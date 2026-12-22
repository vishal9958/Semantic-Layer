"""
NL-to-SQL generation: SQL generation with retry loop and SQL execution.
"""
import asyncio
import logging
from typing import Callable, List, Optional, Tuple

from app.domain.nl_to_sql.prompts import sql_correction_prompt, sql_generation_prompt
from app.domain.nl_to_sql.retrieval import _build_schema_text

logger = logging.getLogger(__name__)

_DANGEROUS_KEYWORDS = [
    "DROP ", "DELETE ", "UPDATE ", "INSERT ",
    "ALTER ", "TRUNCATE ", "EXEC ", "EXECUTE ",
    "XP_", "SP_", "CREATE ", "MERGE ", "GRANT ",
    "REVOKE ", "DENY ",
]


def sql_dialect(db_config) -> str:
    """Human-readable SQL dialect derived from the connection's db_type."""
    db_type = ""
    if db_config is not None:
        db_type = (
            getattr(db_config, "db_type", None)
            or (db_config.get("db_type") if isinstance(db_config, dict) else "")
            or ""
        )
        if hasattr(db_type, "value"):
            db_type = db_type.value
        db_type = str(db_type).lower()
    if ("sql" in db_type and "server" in db_type) or db_type in ("mssql", "sqlserver"):
        return "SQL Server (T-SQL)"
    if "postgre" in db_type:
        return "PostgreSQL"
    if "mysql" in db_type:
        return "MySQL"
    return "SQL"


async def execute_sql(sql: str, db_config) -> Tuple[list, int, Optional[str]]:
    """Returns (results, row_count, error_message). error_message is None on success."""
    try:
        from app.extractors.db_extractor import get_extractor

        def _run_query():
            extractor = get_extractor(db_config)
            engine = extractor.engine

            from sqlalchemy import text

            with engine.connect() as conn:
                result = conn.execute(text(sql))
                columns = list(result.keys())
                rows = result.fetchmany(500)
                results = []
                for row in rows:
                    row_dict = {}
                    for col, val in zip(columns, row):
                        if val is None:
                            row_dict[col] = None
                        elif hasattr(val, "isoformat"):
                            row_dict[col] = val.isoformat()
                        elif isinstance(val, float):
                            row_dict[col] = round(val, 2)
                        elif type(val).__name__ == "Decimal":
                            row_dict[col] = round(float(val), 2)
                        else:
                            row_dict[col] = val
                    results.append(row_dict)
                return results, len(rows)

        results, row_count = await asyncio.to_thread(_run_query)
        return results, row_count, None

    except Exception as e:
        error_msg = str(e)
        if "\n" in error_msg:
            error_msg = error_msg.split("\n")[0]
        if len(error_msg) > 300:
            error_msg = error_msg[:300] + "..."
        return [], 0, error_msg


async def generate_sql_with_retry(
    question: str,
    selected_tables: list,
    relationships: list,
    matched_terms: list,
    business_rules: list,
    query_examples: list,
    tribal_knowledge: list,
    db_config,
    llm_builder: Callable,
    grain: Optional[str] = None,
    time_period: Optional[str] = None,
    ranking: Optional[dict] = None,
    unavailable_at_requested_grain: Optional[list] = None,
) -> Tuple[str, list, int, int, Optional[str]]:
    """
    Returns (sql, results, row_count, attempts, last_error).
    last_error is None on success.
    """
    schema_text = _build_schema_text(selected_tables)
    dialect = sql_dialect(db_config)

    # Build relationship text
    rel_lines = []
    for rel in relationships:
        from_col = getattr(rel, "from_column", "")
        to_table = getattr(rel, "to_table", "")
        to_col = getattr(rel, "to_column", "")
        from_table = getattr(rel, "from_table", "")
        line = f"- {from_table}.{from_col} → {to_table}.{to_col}"
        join_instr = getattr(rel, "join_instruction", None)
        if join_instr:
            line += f"\n  Instruction: {join_instr}"
        rel_lines.append(line)
    rel_text = "\n".join(rel_lines) if rel_lines else "None defined"

    # Ontology terms text
    onto_lines = []
    for term in matched_terms:
        line = f"### {term.term} [{term.category}]"
        line += f"\nDefinition: {term.definition}"
        if getattr(term, "formula", None):
            line += f"\nFormula: {term.formula}"
        synonyms = getattr(term, "synonyms", [])
        if synonyms:
            line += f"\nSynonyms: {', '.join(synonyms)}"
        for m in (getattr(term, "table_mappings", []) or []):
            line += f"\nMaps to: {m.table_name}" if hasattr(m, "table_name") else f"\nMaps to: {m.get('table_name', '')}"
            if getattr(m, "column_name", None):
                line += f" → {m.column_name}"
            if getattr(m, "role", None):
                line += f" (role: {m.role})"
        if getattr(term, "notes", None):
            line += f"\nNote: {term.notes}"
        onto_lines.append(line)
    onto_text = "\n\n".join(onto_lines) if onto_lines else "None matched"

    # Rules text
    rule_lines = [f"[{r.rule_type.upper()}] {r.rule}" for r in business_rules]
    rules_text = "\n".join(rule_lines) if rule_lines else "None defined"

    # Tribal knowledge text
    tribal_lines: List[str] = []
    for tk in (tribal_knowledge or []):
        header = f"### {tk.title}"
        if getattr(tk, "scope", "") == "time-bound" and getattr(tk, "time_range", None):
            header += f" [{tk.time_range}]"
        tribal_lines.append(header)
        tribal_lines.append(tk.content)
        applies = getattr(tk, "applies_to", [])
        if applies:
            tribal_lines.append(f"Applies to: {', '.join(applies)}")
        tribal_lines.append("")
    tribal_text = "\n".join(tribal_lines) if tribal_lines else "None defined"

    # Query examples text
    ex_lines = [
        f"Example {i}:\nQuestion: {ex.natural_language}\nSQL:\n{ex.sql}"
        for i, ex in enumerate(query_examples, 1)
    ]
    examples_text = "\n\n".join(ex_lines) if ex_lines else "None available"

    # Extracted intent text — only present when the deterministic intent-extraction
    # path (settings.DETERMINISTIC_INTENT_EXTRACTION) supplied it; empty otherwise,
    # which keeps sql_generation_prompt's intent block omitted entirely (no change
    # in behavior for deployments still on the embedding-based pipeline).
    intent_lines = []
    if grain:
        intent_lines.append(f"Requested grain/breakdown: {grain}")
    if time_period:
        intent_lines.append(f"Requested time period: {time_period}")
    if ranking:
        direction = ranking.get("direction")
        n = ranking.get("n")
        by = ranking.get("by")
        parts = [f"{direction} {n if n is not None else 'N'}"]
        if by:
            parts.append(f"ranked by {by}")
        intent_lines.append(f"Ranking/limit: {' '.join(parts)}")
    if unavailable_at_requested_grain:
        for u in unavailable_at_requested_grain:
            intent_lines.append(
                f"UNAVAILABLE: '{u.get('kpi')}' cannot be broken down by "
                f"'{u.get('requested_dimension')}' (only available down to grain "
                f"{u.get('max_grain')}) — omit this metric from the query"
            )
    intent_text = "\n".join(intent_lines)

    last_sql = ""
    last_error: Optional[str] = None

    for attempt in range(3):
        if attempt == 0:
            prompt = sql_generation_prompt(
                question=question,
                schema_text=schema_text,
                rel_text=rel_text,
                onto_text=onto_text,
                rules_text=rules_text,
                tribal_text=tribal_text,
                examples_text=examples_text,
                dialect=dialect,
                intent_text=intent_text,
            )
        else:
            prompt = sql_correction_prompt(
                question=question,
                last_sql=last_sql,
                error=last_error or "",
                schema_text=schema_text,
            )

        try:
            llm = llm_builder()
            response = await llm.ainvoke(prompt)
            sql = response.content.strip().replace("```sql", "").replace("```", "").strip()

            sql_upper = sql.upper()
            for keyword in _DANGEROUS_KEYWORDS:
                if keyword in sql_upper:
                    blocked = f"-- BLOCKED: SQL contained non-SELECT statement: {keyword.strip()}"
                    return blocked, [], 0, attempt + 1, f"Non-SELECT statement blocked: {keyword.strip()}"

            results, row_count, error = await execute_sql(sql, db_config)
            if error is None:
                return sql, results, row_count, attempt + 1, None

            last_sql = sql
            last_error = error
            logger.warning(f"SQL attempt {attempt + 1} failed: {error}")

        except Exception as e:
            logger.error(f"LLM call failed on attempt {attempt + 1}: {e}")
            last_sql = last_sql or "-- SQL generation failed"
            last_error = str(e)

    return last_sql, [], 0, 3, last_error
