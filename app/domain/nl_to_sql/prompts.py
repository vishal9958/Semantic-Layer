"""
Prompt-builder functions for the NL-to-SQL pipeline.
Each function returns a ready-to-send prompt string.
"""


def table_selection_prompt(
    question: str,
    table_list: str,
    onto_context: str = "",
    rules_context: str = "",
    tribal_context: str = "",
) -> str:
    return f"""You are selecting the minimum database tables needed to answer a question.
Use all available context to make the best selection.

{onto_context}

{rules_context}

{tribal_context}

QUESTION: {question}

AVAILABLE TABLES:
{table_list}

SELECTION RULES:

Select maximum 5 tables — only what is strictly needed
Always prefer semantic views (sem.*) over raw fact/dim tables
when they cover the question — they are pre-joined and pre-aggregated
Follow the BUSINESS TERM MAPPINGS and TABLE SELECTION RULES above strictly
if they apply to the question

Return ONLY a valid JSON array of fully qualified table names.
Example: ["sem.v_ebitda_per_tonne_monthly", "dim.date", "dim.plant"]
No explanation. No markdown. JSON array only."""


def sql_generation_prompt(
    question: str,
    schema_text: str,
    rel_text: str,
    onto_text: str,
    rules_text: str,
    tribal_text: str,
    examples_text: str,
    dialect: str,
    intent_text: str = "",
) -> str:
    intent_block = ""
    intent_rules = ""
    if intent_text:
        intent_block = f"\nEXTRACTED QUERY INTENT (from deterministic catalog-grounded extraction — treat as authoritative):\n{intent_text}\n"
        intent_rules = (
            "\n- If EXTRACTED QUERY INTENT above specifies a grain/breakdown, filters, a time period, or a "
            "ranking (top/bottom N), apply them exactly — do not ignore or reinterpret them"
            "\n- If EXTRACTED QUERY INTENT flags a metric as unavailable at the requested grain, do NOT attempt "
            "to compute or fake that breakdown for it — omit that metric from the query rather than "
            "fabricating a value"
        )
    return f"""You are an expert {dialect} query generator for an analytics database.
Generate a single correct read-only SQL SELECT query to answer the question below.

Use ONLY the schema, business terms, business rules, institutional knowledge, and
query examples provided below to understand this database. Do NOT assume any specific
company, industry, fiscal-year format, or column convention — derive everything from
the provided context (especially the BUSINESS RULES and INSTITUTIONAL KNOWLEDGE).

---
QUESTION: {question}
---
{intent_block}
AVAILABLE TABLES AND SCHEMAS:
{schema_text}

RELATIONSHIPS:
{rel_text}

MATCHED BUSINESS TERMS:
{onto_text}

BUSINESS RULES (MUST FOLLOW):
{rules_text}

INSTITUTIONAL KNOWLEDGE (critical context — apply when relevant):
{tribal_text}

QUERY EXAMPLES (for guidance):
{examples_text}

---
GENERATION RULES:
- Return ONLY the SQL query — no explanation, no markdown fences, no comments
- Use only the tables listed above, with their exact schema-qualified names
- Use {dialect} syntax (e.g. for SQL Server use TOP not LIMIT, GETDATE() not NOW())
- Cap large result sets (e.g. TOP 1000 / LIMIT 1000)
- For the current/latest period when unspecified, derive it from the data (e.g. a MAX() subquery on the relevant period column)
- Add clear English column aliases
- Prefer pre-aggregated / semantic views over raw tables when they cover the question
- Follow the BUSINESS RULES and INSTITUTIONAL KNOWLEDGE above for any
  fiscal-year formats, value columns, units, or filtering conventions{intent_rules}

COLUMN ANNOTATION RULES:
- Use the business alias (alias: "...") as the column alias in SELECT statements
- For columns with allowed_values: only use the listed values in WHERE clauses
- Follow annotation notes (note: "...") for special handling instructions (aggregation, formatting, etc.)

SQL:"""


def sql_correction_prompt(
    question: str,
    last_sql: str,
    error: str,
    schema_text: str,
) -> str:
    return f"""A SQL Server query failed. Fix it and return ONLY the corrected SQL.

Original question: {question}

Failed SQL:
{last_sql}

Error message:
{error}

Table schemas for reference:
{schema_text}

Rules:
- Return ONLY the corrected SQL query
- No markdown fences, no explanation
- Must be valid T-SQL / SQL Server syntax
- Must be a read-only SELECT statement only
- Use schema prefixes: fact.sales not just sales

Corrected SQL:"""


def intent_extraction_prompt(
    question: str,
    catalog_text: str,
    current_date: str,
) -> str:
    return f"""You are extracting structured intent from a business question, using ONLY the
catalog of KPIs and Dimensions provided below. This is CATALOG-GROUNDED selection, not free
extraction — you must pick exact `term` values from the catalog, never invent or paraphrase one.

CATALOG (KPI and Dimension terms available in this workspace — name, group, definition, synonyms):
{catalog_text}

QUESTION: {question}
TODAY'S DATE: {current_date}

INSTRUCTIONS:
1. "kpis" — every INDIVIDUAL KPI term from the catalog that the question names or clearly implies.
   Use the EXACT `term` string from the catalog. Match via definition/synonyms too, not just the
   literal name.
2. "dimensions" — every Dimension term from the catalog the question wants to slice/group/filter by.
   Same exact-term-from-catalog rule as "kpis".
3. "filters" — any filter VALUES mentioned for a dimension, e.g. a specific region name, screen
   format, or category. Each filter is {{"dimension": "<catalog term>", "value": "<free text as stated>"}}.
4. "grain" — the requested level of breakdown as free text, if the question implies one. Null if not applicable.
5. "time_period" — the requested time window as free text (e.g. "last month", "FY2025", "this week"),
   resolved relative to TODAY'S DATE where the question uses a relative term. Null if not specified.
6. "ranking" — if the question asks to LIMIT or ORDER results by rank (e.g. asking for a top/bottom
   subset, or the highest/lowest/best/worst by some measure), capture it as
   {{"direction": "top" or "bottom", "n": <integer count, or null if unspecified>, "by": "<the catalog
   KPI term being ranked on, if it's one of the "kpis" above, else null>"}}. Null (not an object) if
   the question doesn't ask for a ranked subset at all. This is a query-shape instruction, NOT a
   catalog term — never put ranking phrases in "unmatched".
7. "unmatched" — CRITICAL: if the question references a metric or attribute that does NOT
   genuinely match any catalog term (by meaning, not just spelling), list the phrase AS ASKED in
   "unmatched". Do NOT force-fit it to a DIFFERENT catalog term just because it sounds similar — a
   wrong match is worse than admitting no match. BUT before giving up: check it carefully against
   every listed synonym (not just the term's own name) — near-identical variants (typos,
   abbreviations, different casing, missing/extra characters) still count as a match. Only fall back
   to "unmatched" when nothing in the catalog — neither a term's name nor its synonyms — genuinely
   corresponds to the phrase. Ranking/ordering/limit phrases (see "ranking" above) are NEVER catalog
   terms — never put them here.

Return ONLY valid JSON, this exact shape:
{{"kpis": ["..."], "dimensions": ["..."],
  "filters": [{{"dimension": "...", "value": "..."}}],
  "grain": "..." or null, "time_period": "..." or null,
  "ranking": {{"direction": "...", "n": ..., "by": "..."}} or null,
  "unmatched": ["..."]}}
No explanation. No markdown fences. JSON only."""


def narrative_prompt(
    question: str,
    sql: str,
    results_text: str,
    row_count: int,
    term_context: str = "",
) -> str:
    return f"""You are a business analyst interpreting data results.

Question asked: {question}

SQL executed:
{sql}

Query results ({row_count} rows returned, showing up to 10):
{results_text}

{term_context}

Write a concise 2-3 sentence business narrative that:
- Directly answers the question in business language
- Highlights the most important insight or finding
- Uses the appropriate units and currency for the values shown in the results
- Mentions specific numbers from the results
- Is written for a business executive audience
- Does NOT mention SQL, tables, databases, or technical details
- Do NOT assume a specific company, industry, or domain — base everything only
  on the question and the actual results above

Write only the narrative. No headers, no bullet points, no preamble."""
