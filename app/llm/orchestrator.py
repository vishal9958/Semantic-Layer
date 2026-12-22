"""
LLM Orchestration using LangChain
- Table description generation
- KPI/business summary generation
- Inferred relationship detection
- Batch processing for large schemas
"""
from typing import List, Dict, Any, Optional, Callable
from langchain_core.language_models import BaseChatModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel
import json, logging, asyncio, uuid
from tenacity import retry, stop_after_attempt, wait_exponential

from app.domain.connection.types import TableInfo, RelationshipInfo, LLMConfig, ColumnAnnotation
from app.core.config import settings, get_runtime_override

logger = logging.getLogger(__name__)


def build_llm(config: Optional[LLMConfig] = None) -> BaseChatModel:
    """Build LangChain LLM from config or env settings."""
    provider = get_runtime_override("llm_provider") or (config.provider if config else None) or settings.llm_provider

    if provider == "azure_openai":
        from langchain_openai import AzureChatOpenAI
        # The deployed model is a reasoning model (gpt-5.6-luna) — those only
        # support the default temperature (1) and reject any other value
        # ("Unsupported value: 'temperature' does not support 0.2..."); use
        # reasoning_effort instead, the reasoning-model equivalent of a
        # low-temperature/deterministic setting.
        return AzureChatOpenAI(
            azure_endpoint=get_runtime_override("azure_openai_endpoint") or (config.azure_endpoint if config else None) or settings.azure_openai_endpoint,
            azure_deployment=get_runtime_override("azure_openai_deployment_name") or (config.azure_deployment if config else None) or settings.azure_openai_deployment_name,
            api_key=get_runtime_override("azure_openai_api_key") or (config.azure_api_key if config else None) or settings.azure_openai_api_key,
            api_version=get_runtime_override("azure_openai_api_version") or (config.azure_api_version if config else None) or settings.azure_openai_api_version,
            reasoning_effort="low",
        )
    elif provider == "openai":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(
            api_key=get_runtime_override("openai_api_key") or (config.openai_api_key if config else None) or settings.openai_api_key,
            model=get_runtime_override("openai_model") or (config.openai_model if config else None) or settings.openai_model,
            temperature=0.2,
        )
    elif provider == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(
            api_key=get_runtime_override("anthropic_api_key") or (config.anthropic_api_key if config else None) or settings.anthropic_api_key,
            model=get_runtime_override("anthropic_model") or (config.anthropic_model if config else None) or settings.anthropic_model,
            temperature=0.2,
        )
    elif provider == "ollama":
        from langchain_community.chat_models import ChatOllama
        return ChatOllama(
            base_url=get_runtime_override("ollama_base_url") or (config.ollama_base_url if config else None) or "http://localhost:11434",
            model=get_runtime_override("ollama_model") or (config.ollama_model if config else None) or "llama3",
            temperature=0.2,
        )
    else:
        raise ValueError(f"Unknown LLM provider: {provider}")


TABLE_DESCRIPTION_PROMPT = ChatPromptTemplate.from_messages([
    ("system", """You are a senior data analyst and database architect.
Your job is to analyze database table schemas and generate clear, business-friendly descriptions.
You MUST respond ONLY with valid JSON, no markdown, no explanation."""),
    ("human", """Analyze this database table and generate descriptions.

Table: {table_name}
Row Count: {row_count}
Columns:
{columns_text}

Sample Data (per column):
{sample_data}

Respond ONLY with this exact JSON structure:
{{
  "description": "2-3 sentence business description of what this table stores and its purpose",
  "kpi_summary": "bullet points of key metrics/KPIs this table can answer, as a single string with \\n between items",
  "business_domain": "one of: Sales, Finance, HR, Operations, Marketing, Customer, Product, Inventory, Analytics, Other",
  "column_descriptions": {{
    "column_name": "clear business description of this column"
  }}
}}

Be specific about business purpose. If column names are cryptic, infer from context and sample values.""")
])

RELATIONSHIP_INFERENCE_PROMPT = ChatPromptTemplate.from_messages([
    ("system", """You are a database architect expert in identifying relationships between tables.
Your goal is to find MISSING relationships — ones that should be foreign keys but aren't defined as such.
Respond ONLY with valid JSON, no markdown, no explanation."""),
    ("human", """Find relationships between these tables that are NOT already captured as FK constraints.

Tables in this batch (use the EXACT full_name values in your response):
{tables_summary}

Already known FK constraints (DO NOT re-infer these):
{known_relationships}

Rules:
1. Use EXACT full_name values from the table list above for from_table and to_table
2. Only include columns that are NOT already marked as [FK] in the tables above
3. Both from_column and to_column MUST actually exist in their respective tables
4. from_table and to_table must be different tables (no self-references unless there's a clear hierarchy)
5. Confidence > 0.85 required — only include relationships you are highly certain about
6. Do NOT infer a relationship if it would be identical or redundant to an existing FK constraint

Strong signals to look for:
- Column named exactly "<other_table_name>_id" or "<other_table_singular>_id" in a table
- Column named "id" or "code" in a small reference/lookup table that other tables reference
- Matching column names with overlapping sample values across tables
- Naming patterns like product_code → products.code, customer_num → customers.customer_number

Respond ONLY with this JSON:
{{
  "inferred_relationships": [
    {{
      "from_table": "exact_full_name_from_list",
      "from_column": "exact_column_name",
      "to_table": "exact_full_name_from_list",
      "to_column": "exact_column_name",
      "relationship_type": "MANY_TO_ONE",
      "confidence": 0.90,
      "reasoning": "orders.customer_id matches customers.id — column naming convention and sample values align"
    }}
  ]
}}

relationship_type choices: MANY_TO_ONE (most common), ONE_TO_ONE, ONE_TO_MANY, MANY_TO_MANY
Return an empty array if no high-confidence relationships are found.""")
])

COLUMN_ANNOTATION_PROMPT = ChatPromptTemplate.from_messages([
    ("system", """You are annotating database columns for an NL-to-SQL system.
You MUST respond ONLY with valid JSON, no markdown, no explanation."""),
    ("human", """Annotate each column in this database table for an NL-to-SQL query engine.

TABLE: {table_name}
SCHEMA: {schema_name}
TABLE DESCRIPTION: {table_description}

COLUMNS:
{column_info}

For each column, provide:

1. **business_alias**: Human-friendly name for business users
   - Convert snake_case to Title Case
   - Add units in parentheses where relevant: (INR), (INR/T), (%), (kWh/T), (days)
   - Examples:
     * total_cost_inr → "Total Cost (INR)"
     * ebitda_per_tonne → "EBITDA per Tonne (INR/T)"
     * otif_pct → "OTIF (%)"
     * is_vap → "Is Value-Added Product"
     * date_key → "Date Key"

2. **allowed_values**: List of valid values for categorical columns
   - Only populate for columns with limited distinct values (status, type, category, flag, etc.)
   - Use the sample_values provided from the database
   - Leave empty [] for numeric, date, ID, or free-text columns

3. **annotation_note**: Optional instruction for the LLM query generator
   - Examples:
     * "Sum this metric for totals"
     * "Average this ratio, never sum"
     * "Use CASE WHEN 1 THEN 'Yes' ELSE 'No' for readability"
     * "Always filter by fiscal year, not calendar year"
   - Leave null if no special instruction needed

Return a JSON object with this exact structure:
{{
  "annotations": [
    {{
      "column_name": "exact_column_name",
      "business_alias": "Human Friendly Name (unit)",
      "allowed_values": [],
      "annotation_note": "instruction or null"
    }}
  ]
}}

Return ONLY valid JSON. No explanation. No markdown fences.
Every column must have an entry in the same order as input.""")
])


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
async def _call_llm_json(chain, inputs: dict) -> dict:
    result = await chain.ainvoke(inputs)
    # Handle both string and parsed output
    if isinstance(result, str):
        clean = result.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
        return json.loads(clean)
    if isinstance(result, dict):
        return result
    # AIMessage
    content = result.content if hasattr(result, "content") else str(result)
    clean = content.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
    return json.loads(clean)


async def enrich_table_with_llm(
    table: TableInfo,
    llm: BaseChatModel,
    sample_rows: int = 5
) -> TableInfo:
    """Use LLM to generate descriptions for a single table."""
    columns_text = "\n".join([
        f"  - {col.name} ({col.data_type})"
        f"{' PK' if col.is_primary_key else ''}"
        f"{' FK' if col.is_foreign_key else ''}"
        f"{' NOT NULL' if not col.is_nullable else ''}"
        f"{f' [existing desc: {col.description}]' if col.description else ''}"
        for col in table.columns
    ])

    sample_data = "\n".join([
        f"  - {col.name}: {col.sample_values[:sample_rows]}"
        for col in table.columns if col.sample_values
    ])

    chain = TABLE_DESCRIPTION_PROMPT | llm
    try:
        raw = await _call_llm_json(chain, {
            "table_name": table.full_name,
            "row_count": table.row_count or "unknown",
            "columns_text": columns_text,
            "sample_data": sample_data or "No sample data available"
        })

        table.description = raw.get("description", table.description)
        table.kpi_summary = raw.get("kpi_summary", table.kpi_summary)
        table.business_domain = raw.get("business_domain", table.business_domain)
        col_descs = raw.get("column_descriptions", {})

        for col in table.columns:
            if col.name in col_descs and not col.description:
                col.description = col_descs[col.name]

        table.llm_processed = True
    except Exception as e:
        logger.error(f"LLM enrichment failed for {table.full_name}: {e}")

    return table


async def infer_relationships_with_llm(
    tables: List[TableInfo],
    llm: BaseChatModel,
    batch_size: int = 15
) -> List[RelationshipInfo]:
    """
    Infer cross-table relationships in batches.

    Improvements over naive approach:
    - Provides full_name explicitly so LLM uses the right identifier
    - Marks FK columns as [FK] so LLM skips already-constrained columns
    - Builds FK constraint lookup for dedup validation
    - Validates LLM output: tables and columns must actually exist in the batch
    - Deduplicates against existing FK constraints, not just prior inferred rels
    """
    all_inferred = []
    chain = RELATIONSHIP_INFERENCE_PROMPT | llm

    # Build a global name-normalization map: both full_name and short table_name → full_name
    # This lets us accept LLM responses that use either form.
    name_to_full: dict = {}
    for t in tables:
        name_to_full[t.full_name] = t.full_name
        name_to_full[t.table_name] = t.full_name
        name_to_full[t.full_name.lower()] = t.full_name
        name_to_full[t.table_name.lower()] = t.full_name

    # Build a global FK fingerprint using normalized full names so we don't
    # accidentally block valid inferred rels due to name-format mismatches.
    fk_fingerprints: set = set()
    for t in tables:
        for fk in t.foreign_keys:
            to_full = name_to_full.get(fk.to_table, name_to_full.get(fk.to_table.lower(), fk.to_table))
            fk_fingerprints.add((t.full_name, fk.from_column, to_full, fk.to_column))

    for i in range(0, len(tables), batch_size):
        batch = tables[i:i + batch_size]

        # Build column lookup for validation using both full and short names
        col_lookup: dict = {}
        for t in batch:
            cols = {c.name for c in t.columns}
            col_lookup[t.full_name] = cols
            col_lookup[t.table_name] = cols

        full_name_set = {t.full_name for t in batch}

        tables_summary = "\n\n".join([
            f"full_name: {t.full_name}\n"
            f"  PKs: {', '.join(t.primary_keys) or 'none'}\n"
            f"  Columns: {_format_columns_for_inference(t)}\n"
            f"  Sample ID values: {_get_id_samples(t)}"
            for t in batch
        ])

        known_rels = []
        for t in batch:
            for fk in t.foreign_keys:
                known_rels.append(
                    f"  {t.full_name}.{fk.from_column} → {fk.to_table}.{fk.to_column}"
                )

        try:
            raw = await _call_llm_json(chain, {
                "tables_summary": tables_summary,
                "known_relationships": "\n".join(known_rels) if known_rels else "  None",
            })

            for rel in raw.get("inferred_relationships", []):
                from_table = rel.get("from_table", "").strip()
                from_column = rel.get("from_column", "").strip()
                to_table   = rel.get("to_table", "").strip()
                to_column  = rel.get("to_column", "").strip()
                confidence = float(rel.get("confidence", 0.8))

                # Normalize table names — accept short names or full names from LLM
                from_table = name_to_full.get(from_table, name_to_full.get(from_table.lower(), from_table))
                to_table   = name_to_full.get(to_table,   name_to_full.get(to_table.lower(),   to_table))

                # ── Validation gates ──────────────────────────────────────────
                # 1. Both tables must be in this batch
                if from_table not in full_name_set or to_table not in full_name_set:
                    logger.debug(f"Skipping inferred rel — table not in batch: {from_table} → {to_table}")
                    continue

                # 2. No self-references
                if from_table == to_table:
                    continue

                # 3. Columns must actually exist in their tables
                if from_column not in col_lookup.get(from_table, set()):
                    logger.debug(f"Skipping — column {from_column} not in {from_table}")
                    continue
                if to_column not in col_lookup.get(to_table, set()):
                    logger.debug(f"Skipping — column {to_column} not in {to_table}")
                    continue

                # 4. Must not duplicate an existing FK constraint
                fp = (from_table, from_column, to_table, to_column)
                fp_rev = (to_table, to_column, from_table, from_column)
                if fp in fk_fingerprints or fp_rev in fk_fingerprints:
                    logger.debug(f"Skipping — duplicates FK constraint: {fp}")
                    continue

                # 5. Confidence threshold
                if confidence < 0.65:
                    continue

                all_inferred.append(RelationshipInfo(
                    id=str(uuid.uuid4()),
                    from_table=from_table,
                    from_column=from_column,
                    to_table=to_table,
                    to_column=to_column,
                    relationship_type=rel.get("relationship_type", "MANY_TO_ONE"),
                    is_inferred=True,
                    confidence=confidence,
                    reasoning=rel.get("reasoning", ""),
                ))
                fk_fingerprints.add(fp)

        except Exception as e:
            logger.error(f"Relationship inference failed for batch starting at {i}: {e}")

    return all_inferred


def _format_columns_for_inference(table: TableInfo) -> str:
    """
    Format columns for the inference prompt, explicitly tagging FK and PK columns.
    Prioritizes PK/FK/ID columns so they're never truncated by the cap.
    """
    # Separate key columns from the rest so they appear first and survive the cap
    key_cols = [c for c in table.columns if c.is_primary_key or c.is_foreign_key
                or any(x in c.name.lower() for x in ("_id", "_key", "_code", "_num", "_no"))]
    other_cols = [c for c in table.columns if c not in key_cols]
    ordered = key_cols + other_cols

    parts = []
    for c in ordered[:40]:  # raised cap; key cols always come first
        flags = []
        if c.is_primary_key:
            flags.append("PK")
        if c.is_foreign_key:
            flags.append("FK")
        flag_str = f" [{','.join(flags)}]" if flags else ""
        parts.append(f"{c.name} ({c.data_type}){flag_str}")
    return ", ".join(parts)


def _get_id_samples(table: TableInfo) -> str:
    """Sample values from ID/key columns — helps LLM detect value-level overlaps."""
    id_cols = [
        c for c in table.columns
        if any(x in c.name.lower() for x in ("_id", "_key", "_code", "_num", "_no"))
        and not c.is_foreign_key  # skip already-constrained FK cols
    ]
    if not id_cols:
        # Fallback to PKs
        pk_cols = [c for c in table.columns if c.is_primary_key]
        id_cols = pk_cols[:2]
    if not id_cols:
        return "none"
    return ", ".join(
        f"{c.name}: {c.sample_values[:3]}"
        for c in id_cols[:3]
        if c.sample_values
    ) or "none"


async def process_tables_in_batches(
    tables: List[TableInfo],
    llm: BaseChatModel,
    batch_size: int = 10,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> List[TableInfo]:
    """Process all tables through LLM in batches."""
    enriched = []
    total = len(tables)

    for i, table in enumerate(tables):
        enriched_table = await enrich_table_with_llm(table, llm)

        # After table description is generated, add column annotations
        try:
            annotations = await annotate_table_columns(llm, enriched_table)
            if annotations:
                enriched_table = apply_annotations_to_table(enriched_table, annotations)
                logger.info(f"Annotated {len(annotations)} columns for {enriched_table.table_name}")
        except Exception as e:
            logger.warning(f"Column annotation skipped for {enriched_table.table_name}: {e}")
            # Non-fatal — enrichment continues without annotations

        enriched.append(enriched_table)
        if progress_callback:
            progress_callback(i + 1, total)
        # Small delay to respect rate limits
        await asyncio.sleep(0.3)

    return enriched


async def annotate_table_columns(llm: BaseChatModel, table: TableInfo) -> List[dict]:
    """
    Generate semantic annotations for all columns in a table.
    Called once per table during enrichment pipeline.
    """
    # Build column info for prompt
    column_info = []
    for col in table.columns:
        col_info = {
            "name": col.name,
            "data_type": col.data_type,
            "is_primary_key": col.is_primary_key,
            "is_foreign_key": col.is_foreign_key,
            "is_nullable": col.is_nullable,
            "description": col.description or "",
            "sample_values": col.sample_values or []
        }
        column_info.append(col_info)

    chain = COLUMN_ANNOTATION_PROMPT | llm
    try:
        raw = await _call_llm_json(chain, {
            "table_name": table.table_name,
            "schema_name": table.schema_name or "",
            "table_description": table.description or "",
            "column_info": json.dumps(column_info, indent=2)
        })
        annotations = raw.get("annotations", [])
        return annotations
    except Exception as e:
        logger.error(f"Column annotation failed for {table.table_name}: {e}")
        return []


def apply_annotations_to_table(table: TableInfo, annotations: list) -> TableInfo:
    """Apply LLM-generated annotations to table column objects."""
    from datetime import datetime

    annotation_map = {a["column_name"]: a for a in annotations}

    for col in table.columns:
        ann_data = annotation_map.get(col.name)
        if ann_data:
            col.annotation = ColumnAnnotation(
                business_alias=ann_data.get("business_alias"),
                allowed_values=ann_data.get("allowed_values") or [],
                annotation_note=ann_data.get("annotation_note"),
                is_auto_generated=True,
                annotated_at=datetime.utcnow().isoformat()
            )

    return table
