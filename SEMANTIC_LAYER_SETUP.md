# Semantic Layer Setup & Ontology Curation Guide

This document is the operational guide for setting up and curating the Semantic Layer for relational databases (SQL Server, PostgreSQL, MySQL). It covers workspace configuration, database registration, schema extraction, table granularity configuration, KPI & Dimension modeling, and bulk ontology uploading.

---

## 1. End-to-End Setup Lifecycle

```mermaid
flowchart LR
    A[1. Create Workspace & Configure Flags] --> B[2. Connect Database & Extract Schema]
    B --> C[3. Configure Table Grains]
    C --> D[4. Bulk Upload Ontologies]
    D --> E[5. Query via MCP Context Router]
```

---

## 2. Step 1: Workspace Creation & Feature Flags

Workspaces support configuring retrieval behavior per-workspace (overriding global `.env` defaults when set):

* **`deterministic_intent_extraction`** (`boolean`): If `true`, enables catalog-grounded intent extraction and deterministic table resolution via table mappings. If `false`, uses Azure AI Search hybrid retrieval. Defaults to `null` (inherits `.env`).

### Create Workspace with Custom Flags
**Endpoint:** `POST /api/workspaces`

```json
{
  "name": "Cinema Analytics Workspace",
  "description": "Production cinema sales and operations semantic layer",
  "deterministic_intent_extraction": true
}
```

### Update Existing Workspace Flags
**Endpoint:** `PATCH /api/workspaces/{workspace_id}`

```json
{
  "deterministic_intent_extraction": true
}
```

---

## 3. Step 2: Database Connection & Schema Extraction

### 1. Register Database Connection
**Endpoint:** `POST /api/workspaces/{workspace_id}/connections`

```json
{
  "name": "Production Data Warehouse",
  "db_type": "sqlserver",
  "host": "dw-server.database.windows.net",
  "port": "1433",
  "database_name": "Analytics_DW",
  "username": "readonly_user",
  "password": "StrongPassword123!",
  "schema_prefix": "dbo"
}
```
> Supported `db_type` values: `"sqlserver"`, `"postgres"`, `"mysql"`.

---

### 2. Discover & Extract Tables
1. **List all available tables in the database:**  
   `POST /api/workspaces/{workspace_id}/connections/{connection_id}/schema/list-tables`
2. **Trigger schema extraction & LLM metadata enrichment:**  
   `POST /api/workspaces/{workspace_id}/connections/{connection_id}/schema/extract`

```json
{
  "selected_tables": [
    "dbo.Fact_Ticket_Transactions",
    "dbo.Fact_Daily_Cinema_Sales",
    "dbo.Dim_Movie",
    "dbo.Dim_Cinema",
    "dbo.Dim_Screen"
  ]
}
```
*The background extractor reads column data types, primary keys, and foreign keys, and generates AI descriptions, business domains, and inferred relationships.*

---

### 3. Bulk Add Table Relationships (with Deduplication)
If your database has logical joins or inferred foreign keys not explicitly defined at the database constraint level, you can bulk upload them. The API automatically detects duplicates against both existing foreign keys and previously added relationships (including reverse mappings), adding only new relationships and skipping existing ones.

**Endpoint:** `POST /api/workspaces/{workspace_id}/connections/{connection_id}/schema/relationships/bulk`

```json
[
  {
    "table_name": "Fact_Daily_Cinema_Sales",
    "from_column": "movie_id",
    "to_table": "Dim_Movie",
    "to_column": "movie_id",
    "relationship_type": "MANY_TO_ONE",
    "relationship_label": "Movie Details",
    "join_instruction": "dbo.Fact_Daily_Cinema_Sales.movie_id = dbo.Dim_Movie.movie_id"
  },
  {
    "table_name": "Fact_Daily_Cinema_Sales",
    "from_column": "cinema_id",
    "to_table": "Dim_Cinema",
    "to_column": "cinema_id",
    "relationship_type": "MANY_TO_ONE",
    "relationship_label": "Cinema Location"
  }
]
```

**Response Example:**
```json
{
  "total": 2,
  "created": 1,
  "skipped": 1,
  "errors": 0,
  "created_relationships": [
    {
      "id": "c1a2b3d4-...",
      "from_table": "dbo.Fact_Daily_Cinema_Sales",
      "from_column": "cinema_id",
      "to_table": "Dim_Cinema",
      "to_column": "cinema_id",
      "relationship_type": "MANY_TO_ONE",
      "relationship_label": "Cinema Location",
      "join_instruction": null,
      "is_user_defined": true
    }
  ],
  "skipped_relationships": [
    {
      "index": 0,
      "relationship": { ... },
      "reason": "Relationship between 'dbo.Fact_Daily_Cinema_Sales.movie_id' and 'Dim_Movie.movie_id' already exists"
    }
  ],
  "error_details": []
}
```

---

## 4. Step 3: Configure Table Granularity & Grains

In analytical warehouses, data often exists at multiple levels of aggregation (e.g., raw transactions vs. daily summaries). Setting table grains enables the deterministic resolver to automatically choose the fastest/coarsest table and detect grain mismatches.

### Table Granularity Properties

| Field | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `grain_level` | `integer` | Ordinal ranking of table granularity (**Higher number = Coarser aggregation**). | `0` = Transaction, `1` = Screen-daily, `2` = Cinema-daily, `3` = Regional |
| `no_temporal_grain` | `boolean` | Set `true` for **structural master tables** without time series (e.g. Cinema Master, Screen Master). Skips time-grain mismatch validation. | `true` for dimensions, `false` for fact tables |
| `is_active` | `boolean` | Toggle `false` to exclude legacy/raw staging tables from LLM context. | `true` |

### Patch Table Metadata
**Endpoint:** `PATCH /api/workspaces/{workspace_id}/connections/{connection_id}/schema/tables/{table_name}`

```json
{
  "grain_level": 2,
  "no_temporal_grain": false,
  "business_domain": "Operations",
  "kpi_summary": "Gross Box Office, Occupancy, Admit Count"
}
```

---

## 5. Step 4: Understanding Ontology Entities & Table Mappings

The semantic layer uses 4 ontology entity types to translate natural-language business questions into precise SQL:

```mermaid
classDiagram
    class OntologyTerm {
        +String term
        +String category (KPI | Dimension)
        +String group_name
        +String default_ranking_kpi
        +String module
        +String definition
        +String formula
        +String condition
        +List~String~ synonyms
        +List~TableMapping~ table_mappings
    }
    class TableMapping {
        +String table_name
        +String schema_name
        +String column_name
        +String role
    }
    OntologyTerm *-- TableMapping
```

### Key Ontology Fields Explained

1. **`category`**:
   - `"KPI"`: Metrics to aggregate (e.g., *Gross Revenue*, *Ticket Admits*, *Average Ticket Price*).
   - `"Dimension"`: Attributes to group by or filter on (e.g., *Movie Name*, *Cinema City*, *Format*).
2. **`table_mappings`**:
   - Explicitly points the KPI or Dimension to physical database tables and columns.
   - **Priority Order:** When a KPI exists in multiple tables (e.g., raw transactions vs daily aggregated), list the **preferred/coarser aggregated table first**.
3. **`group_name`**:
   - Comma-separated logical groups (e.g., `"Operations, Executive Dashboard"`). When a user asks *"Show operations KPIs"*, all terms in that group are selected together.
4. **`default_ranking_kpi`** *(For Dimensions)*:
   - When a user asks *"Top 10 Movies"* without specifying a metric, this defines the deterministic fallback metric (e.g., `"Gross Box Office"`).
5. **`module`**:
   - Fixed module scope (`"Operations"` or `"Finance"`). Leave `null` to make the term available globally across all modules.
6. **`formula` & `condition`**:
   - Explicit SQL calculation formulas (e.g., `SUM(gross_amount)`) and mandatory WHERE clauses (e.g., `status = 'CONFIRMED'`).

---

## 6. Step 5: Bulk Uploading Ontologies

You can bulk upload terms, rules, query examples, and tribal knowledge using the dedicated bulk endpoints.

---

### A. Bulk Upload Terms (KPIs & Dimensions)
**Endpoint:** `POST /api/workspaces/{workspace_id}/ontology/terms/bulk`

```json
[
  {
    "term": "Gross Box Office Collection",
    "category": "KPI",
    "group_name": "Operations KPI, Financials",
    "module": "Operations",
    "definition": "Total ticket revenue before entertainment tax deductions and discounts.",
    "formula": "SUM(gross_ticket_amt)",
    "condition": "booking_status = 'BOOKED'",
    "synonyms": ["GBOC", "Gross Revenue", "Box Office Revenue", "Ticket Collections"],
    "data_scope": "structured",
    "table_mappings": [
      {
        "table_name": "Fact_Daily_Cinema_Sales",
        "schema_name": "dbo",
        "column_name": "gross_ticket_amt",
        "role": "metric"
      },
      {
        "table_name": "Fact_Ticket_Transactions",
        "schema_name": "dbo",
        "column_name": "gross_ticket_amt",
        "role": "metric"
      }
    ],
    "notes": "Prefer Fact_Daily_Cinema_Sales unless individual transaction time is required."
  },
  {
    "term": "Total Admits",
    "category": "KPI",
    "group_name": "Operations KPI",
    "module": "Operations",
    "definition": "Total count of patrons/tickets admitted to movie screenings.",
    "formula": "SUM(seat_count)",
    "condition": "booking_status = 'BOOKED'",
    "synonyms": ["Footfall", "Tickets Sold", "Attendance", "Admit Count"],
    "data_scope": "structured",
    "table_mappings": [
      {
        "table_name": "Fact_Daily_Cinema_Sales",
        "schema_name": "dbo",
        "column_name": "total_admits",
        "role": "metric"
      },
      {
        "table_name": "Fact_Ticket_Transactions",
        "schema_name": "dbo",
        "column_name": "seat_count",
        "role": "metric"
      }
    ]
  },
  {
    "term": "Movie Title",
    "category": "Dimension",
    "module": "Operations",
    "definition": "The official commercial name of the movie released.",
    "default_ranking_kpi": "Gross Box Office Collection",
    "synonyms": ["Film", "Title", "Movie Name"],
    "data_scope": "structured",
    "table_mappings": [
      {
        "table_name": "Dim_Movie",
        "schema_name": "dbo",
        "column_name": "movie_name",
        "role": "dimension"
      }
    ]
  },
  {
    "term": "Cinema City",
    "category": "Dimension",
    "module": "Operations",
    "definition": "City where the cinema theater property is located.",
    "synonyms": ["Location", "Market", "City"],
    "data_scope": "structured",
    "table_mappings": [
      {
        "table_name": "Dim_Cinema",
        "schema_name": "dbo",
        "column_name": "city_name",
        "role": "dimension"
      }
    ]
  }
]
```

---

### B. Bulk Upload Business Rules
**Endpoint:** `POST /api/workspaces/{workspace_id}/ontology/rules/bulk`

```json
[
  {
    "rule": "Always exclude cancelled or refunded transactions using `booking_status != 'CANCELLED'`",
    "rule_type": "always",
    "applies_to": ["dbo.Fact_Ticket_Transactions", "dbo.Fact_Daily_Cinema_Sales"],
    "data_scope": "structured"
  },
  {
    "rule": "For corporate bookings, filter `is_corporate_booking = 1`",
    "rule_type": "prefer",
    "applies_to": ["dbo.Fact_Ticket_Transactions"],
    "data_scope": "structured"
  }
]
```
> `rule_type` options: `"always"`, `"never"`, `"prefer"`, `"warn"`.

---

### C. Bulk Upload Query Examples (Few-Shot NL $\leftrightarrow$ SQL)
**Endpoint:** `POST /api/workspaces/{workspace_id}/ontology/examples/bulk`

```json
[
  {
    "natural_language": "Show top 5 movies by gross box office in FY25",
    "sql": "SELECT TOP 5 m.movie_name, SUM(f.gross_ticket_amt) AS total_gboc FROM dbo.Fact_Daily_Cinema_Sales f JOIN dbo.Dim_Movie m ON f.movie_id = m.movie_id WHERE f.financial_year = 'FY25' GROUP BY m.movie_name ORDER BY total_gboc DESC",
    "description": "Standard top N movie ranking query on aggregated sales",
    "tags": ["ranking", "movies", "gboc"],
    "tables_involved": ["dbo.Fact_Daily_Cinema_Sales", "dbo.Dim_Movie"]
  }
]
```

---

### D. Bulk Upload Tribal Knowledge
**Endpoint:** `POST /api/workspaces/{workspace_id}/ontology/tribal/bulk`

```json
[
  {
    "title": "FY24 Cinema Renovations",
    "content": "Cinemas in South Region underwent renovation during Q2 FY24, leading to zero box office revenue for 6 weeks.",
    "scope": "global",
    "applies_to": ["dbo.Dim_Cinema", "dbo.Fact_Daily_Cinema_Sales"],
    "time_range": "Q2 FY24",
    "data_scope": "both"
  }
]
```

---

## 7. Step 6: Testing Context Retrieval via MCP

Once connections and ontologies are loaded, external agents query the **MCP Context Router**:

### 1. Generate an MCP Token
**Endpoint:** `POST /api/mcp/token`  
*Pass Bearer token or local email/password in body:*
```json
{
  "email": "agent_service@company.com",
  "password": "service_password"
}
```

### 2. Request Structured Context
**Endpoint:** `POST /api/mcp/context/auto`  
**Headers:** `Authorization: Bearer <mcp_token>`

```json
{
  "workspace_id": "YOUR_WORKSPACE_ID",
  "question": "What were the top 3 movies by gross revenue in Mumbai during FY26?",
  "modules": ["Operations"]
}
```

### Sample MCP Context Response Returned to the Agent

```json
{
  "source_used": "structured",
  "routing_confidence": 0.95,
  "structured_context": {
    "kpis": [
      {
        "term": "Gross Box Office Collection",
        "definition": "Total ticket revenue before tax deductions...",
        "formula": "SUM(gross_ticket_amt)",
        "module": "Operations"
      }
    ],
    "dimensions": [
      { "term": "Movie Title", "definition": "The official commercial name..." },
      { "term": "Cinema City", "definition": "City where cinema is located..." }
    ],
    "filters": [
      { "dimension": "Cinema City", "value": "Mumbai" }
    ],
    "ranking": {
      "direction": "top",
      "n": 3,
      "by": "Gross Box Office Collection"
    },
    "selected_tables": [
      {
        "full_name": "dbo.Fact_Daily_Cinema_Sales",
        "columns": [
          { "name": "gross_ticket_amt", "data_type": "decimal(18,2)" },
          { "name": "movie_id", "data_type": "int", "is_foreign_key": true },
          { "name": "cinema_id", "data_type": "int", "is_foreign_key": true }
        ]
      },
      {
        "full_name": "dbo.Dim_Movie",
        "columns": [
          { "name": "movie_id", "data_type": "int", "is_primary_key": true },
          { "name": "movie_name", "data_type": "nvarchar(255)" }
        ]
      }
    ],
    "relationships": [
      {
        "from_table": "dbo.Fact_Daily_Cinema_Sales",
        "from_column": "movie_id",
        "to_table": "dbo.Dim_Movie",
        "to_column": "movie_id",
        "join_instruction": "dbo.Fact_Daily_Cinema_Sales.movie_id -> dbo.Dim_Movie.movie_id"
      }
    ],
    "business_rules": [
      {
        "rule": "Always exclude cancelled or refunded transactions using `booking_status != 'CANCELLED'`",
        "rule_type": "always"
      }
    ],
    "matched_examples": [
      {
        "natural_language": "Show top 5 movies by gross box office in FY25",
        "sql": "SELECT TOP 5 m.movie_name, SUM(f.gross_ticket_amt) AS total_gboc..."
      }
    ]
  }
}
```

---

## 8. Best Practices & Curation Checklist

1. **Configure Workspace Flags**: Explicitly set `deterministic_intent_extraction: true` on your structured workspaces.
2. **Curate `table_mappings` Priority**: Always map fact tables in order of coarsest $\to$ finest grain (`Daily_Summary` before `Raw_Transactions`).
3. **Assign `grain_level` on All Fact Tables**: Ensures queries on aggregate metrics never join 100M-row transaction tables when a 50K-row daily table exists.
4. **Always Add Synonyms**: Populate `synonyms` with acronyms, abbreviations, and informal business jargon (e.g., `"GBOC"`, `"ATP"`, `"Occupancy %"`).
5. **Define `default_ranking_kpi` for Core Dimensions**: Guarantees that requests like *"Show top 5 products"* or *"Worst performing stores"* resolve to the right revenue metric without guessing.
6. **Keep Business Rules Scoped**: Use `applies_to` with exact table names so rules only inject when their related tables are part of the query.
