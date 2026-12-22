"""
NL-to-SQL narrative generation: converts query results into a business-language summary.
"""
import json
import logging
from typing import Callable

from app.domain.nl_to_sql.prompts import narrative_prompt

logger = logging.getLogger(__name__)


async def generate_narrative(
    question: str,
    sql: str,
    results: list,
    matched_terms: list,
    row_count: int,
    llm_builder: Callable,
) -> str:
    if not results or row_count == 0:
        return "The query returned no results for the given criteria."

    results_preview = results[:10]
    results_text = json.dumps(results_preview, indent=2)

    term_context = ""
    if matched_terms:
        term_names = [t.term for t in matched_terms]
        term_context = f"Business terms involved: {', '.join(term_names)}"

    prompt = narrative_prompt(
        question=question,
        sql=sql,
        results_text=results_text,
        row_count=row_count,
        term_context=term_context,
    )

    try:
        llm = llm_builder()
        response = await llm.ainvoke(prompt)
        return response.content.strip()
    except Exception as e:
        logger.warning(f"Narrative generation failed: {e}")
        return ""
