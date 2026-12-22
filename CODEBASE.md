# EDI Semantic Layer API — Codebase Guide

This document is the reference for anyone (human or AI agent) working on this repository. It explains what the system does, how it's structured, and the conventions to follow when making changes. Read this before making non-trivial edits.

---

## 1. What this system is

A FastAPI backend that lets users ask natural-language questions over two kinds of data per workspace:

- **Structured data** — a connected SQL database (SQL Server / PostgreSQL / MySQL), answered via an NL-to-SQL pipeline backed by an ontology (KPI terms, business rules, tribal knowledge, query examples).
- **Unstructured data** — uploaded documents (PDF/DOCX/etc.), answered via an NL-to-Doc pipeline (chunk/table retrieval + citation-grounded LLM answers).

A third surface, **MCP** (`app/domain/mcp`), exposes both pipelines to external callers (other backends, AI agents) via token-based auth and a unified "auto-routed" streaming answer endpoint.

A separate, mostly-standalone **anomaly detection** system (`anomaly_detection/` + `app/pipelines/`) runs scheduled statistical anomaly detection over two bespoke Azure SQL data warehouses (CFO financials, CMO customer analytics) and writes results into the main app DB.

---

## 2. Directory map

```
main.py                      # entrypoint: `from app.main import app`
app/
  main.py                    # create_app(), lifespan, router registration
  api/                       # FastAPI routers + shared auth deps (deps.py)
  core/                      # config.py (Settings), security.py, cache.py
  db/                        # SQLAlchemy session, Base, models/
  domain/                    # business logic, one folder per bounded context
  search/                    # Azure AI Search client + index schemas
  extractors/                # DB schema / document extraction & change detection
  llm/                       # orchestrator.py — builds a LangChain chat model per provider
  services/                  # azure_token_validator.py (Azure AD SSO validation)
  pipelines/                 # anomaly-detection "registry wrapper" modules
alembic/                     # DB migrations for the main system DB (MySQL)
anomaly_detection/           # standalone CFO/CMO anomaly pipelines (own Azure SQL DBs)
anomaly_results/             # anomaly pipeline output directory
```

### Domain modules (`app/domain/*`)

Each domain folder generally follows: `schemas.py` (Pydantic models), `crud.py` (raw DB queries), `service.py` (business logic / orchestration / external calls). Pipeline domains add `retrieval.py`, `generator.py`, `engine.py`, `prompts.py`, `narrative.py`.

| Domain         | Responsibility                                                                                                                                                                         |
| -------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `auth`       | User creation/authentication, password hashing                                                                                                                                         |
| `workspace`  | Workspaces and their "sources" (structured/unstructured data sources), and the workspace's **calendar** (`calendar.py`, `GET/PUT/DELETE /api/workspaces/{id}/calendar`): the organisation's rules for time (fiscal-year start, timezone, week start...) that applications use to resolve "this year to date" to dates. This layer stores and serves the rules; it does NOT resolve periods. See `changelogs/workspace-calendar-changelog.md` |
| `connection` | DB connection credentials, schema extraction/storage, schema-drift monitoring,`ConnectionConfig`/`DBType`/`TableInfo` types                                                      |
| `document`   | Uploaded documents, doc profiles (summary/type/topics), chunk/table extraction results                                                                                                 |
| `ontology`   | The 4 ontology entity types:`OntologyTerm`, `BusinessRule`, `TribalKnowledge`, `QueryExample` — each has `data_scope ∈ {structured, unstructured, both}` and `is_active` |
| `why_rules`  | A separate "why" annotation concept (distinct from ontology business rules)                                                                                                            |
| `nl_to_sql`  | Structured-data Q&A pipeline: retrieval → table selection → SQL generation → narrative                                                                                              |
| `nl_to_doc`  | Unstructured-document Q&A pipeline: doc selection → chunk/table retrieval → citation-grounded answer                                                                                 |
| `mcp`        | Token issuance/validation, cross-source context building, LLM-based question routing, SSE streaming answers, for external/service-to-service callers                                   |
| `anomaly`    | Persists anomaly-detection run metadata/results (consumed by`app/pipelines`)                                                                                                         |

---

## 3. Database layer

- **ORM**: SQLAlchemy 2.0-style declarative (`app/db/base.py`: `class Base(DeclarativeBase): pass`).
- **Engine**: MySQL via `pymysql`. `app/db/session.py` builds a single `engine` (`pool_size=20, pool_pre_ping=True, pool_recycle=3600`), `SessionLocal` sessionmaker, and the `get_db()` FastAPI dependency (yields a session, rolls back on exception, always closes).
- **Connection string**: `settings.database_url` (`app/core/config.py`) → `mysql+pymysql://{USER}:{PASSWORD}@{HOST}:{PORT}/{NAME}`, with optional SSL via `SYSTEM_DB_SSL_CA`.
- **Models**: `app/db/models/{user,workspace,connection,document,ontology,why_rules,anomaly,graph,token}.py`.
- **Migrations**: Alembic (`alembic.ini` at repo root, `alembic/versions/`). Always generate a migration for model changes — don't rely on `create_all`.

---

## 4. Azure AI Search integration (`app/search/`)

`app/search/indexes.py` defines 8 vector-enabled indexes (HNSW, dims resolved from the embedding model, 1536 or 3072):

- Structured/ontology: `ontology-terms`, `table-descriptions`, `business-rules`, `tribal-knowledge`, `query-examples`
- Unstructured/documents: `doc_chunks` (`DOC_CHUNKS_INDEX`), `doc_tables` (`DOC_TABLES_INDEX`), `doc_profiles` (`DOC_PROFILES_INDEX`)

`app/search/client.py` (`AzureSearchClient`, singleton `azure_search_client`):

- **Fail-soft by design**: `is_configured()` gates every method — if `AZURE_SEARCH_ENDPOINT`/`AZURE_SEARCH_KEY` aren't set, methods return empty/no-op and callers fall back to legacy substring/fuzzy matching.
- **Embeddings**: Azure OpenAI (`_embed`, `_embed_batch`), model = `AZURE_OPENAI_EMBEDDING_DEPLOYMENT`.
- **Scoring — important**: hybrid search (`search_text` + vector) is used only for *recall*. Azure's raw `@search.score` (an RRF fusion of BM25 rank + vector rank) is **not trustworthy as a relevance signal** — shared domain vocabulary in a natural-language question (e.g. "spend", "rate") gives every candidate whose name contains that word a keyword hit, regardless of actual relevance. `_rescore_by_cosine()` re-embeds each candidate's own reconstructed text (batched into one embeddings call) and overwrites `@search.score` with a locally-computed cosine similarity — this is what downstream floor/ratio cutoffs in `nl_to_sql/retrieval.py` actually operate on.
- `_GENERIC_SYNONYM_STOPLIST` filters overly generic single-word synonyms (e.g. "rate", "share") out of the indexed `synonyms_text` field to reduce false keyword hits.
- All queries filter `is_active eq true and workspace_id eq '<id>'`.
- Index lifecycle: `create_indexes()` (idempotent, called at startup, non-fatal on failure), `update_index_schemas()` (non-destructive), `recreate_indexes()` (destructive — drop + recreate, use with care).
- Writes (`upsert_term/rule/tribal/example`, `index_table_descriptions`, `upsert_table`, `bulk_update_active`) and reads (`search_terms`, `search_tables[_full]`, `search_rules`, `search_tribal`, `search_examples`) are each wrapped in try/except, logging errors and degrading to empty results rather than raising.

**When touching search code**: never trust `@search.score` directly for cutoff decisions unless you've confirmed it went through `_rescore_by_cosine`. If you add a new searchable entity type, follow the existing pattern (hybrid retrieval for recall + cosine rescore for ranking), don't reintroduce raw-score-based filtering.

---

## 5. NL-to-SQL pipeline (`app/domain/nl_to_sql/`)

- `engine.py` — `NLToSQLEngine`. Fully dependency-injected (no module-level singletons): constructed with `llm_builder`, `tables_loader`, `ontology_loader`, `connection_resolver`, `default_db_config`, `progress_callback`. `.run(question)` orchestrates the whole pipeline.
- `retrieval.py` — `build_query_context()` runs the retrieval steps: term matching (`search_terms`), table pre-filter (`search_tables`), LLM table selection (`prompts.table_selection_prompt`), rule/tribal/example matching, relationship assembly. Implements `_score_cutoff()`: absolute floor + ratio-of-top with a `max_keep` cap, falling back to the single best item if nothing clears the floor — applied separately to terms/examples/rules/tribal, each with their own floor/ratio constants tuned by category (see the long comments in this file before changing any threshold).
- `generator.py` — `generate_sql_with_retry()`: SQL generation with a correction retry loop, guarded by a `_DANGEROUS_KEYWORDS` blocklist (DDL/DML safety — this pipeline is read-only by design). `sql_dialect()` maps `db_type` → dialect string ("SQL Server (T-SQL)" / "PostgreSQL" / "MySQL").
- `narrative.py` — `generate_narrative()`: human-readable summary of the SQL result.
- `service.py` — thin composition layer: `run_nl_to_sql()`, `build_query_context_only()` (context-only mode for MCP, no SQL execution).

### NL-to-Doc pipeline (`app/domain/nl_to_doc/`)

- `retrieval.py` — embeds the question, scores candidate documents by topic overlap (`_topic_overlap_score` against a `STOPWORDS` list) plus vector search over `doc_profiles`/`doc_chunks`/`doc_tables`. `select_documents()` → `retrieve_chunks_and_tables()` → `build_doc_context()`.
- `generator.py` — `generate_answer()` / `generate_answer_stream()`: Azure OpenAI chat completions with a strict `SYSTEM_PROMPT` requiring inline citations (`[C1]`, `[C3]`, ...) and an explicit refusal string when context is insufficient.
- `service.py` — `build_doc_context_for_question()`, `_fetch_unstructured_semantic_context()` (pulls workspace ontology terms/rules/tribal filtered by `data_scope in (unstructured, both)`), `_build_llm_context_string()`.

**Both pipelines expose a public context response shape of `documents` / `chunks` / `tables` lists**, each item carrying its own `citation_id` + `navigation` — there is no separate top-level `citations` dict or baked `context` string in the API response. The `context` string is built internally, purely to prompt the LLM, and discarded before the response is returned.

---

## 6. MCP module (`app/domain/mcp/` + `app/api/mcp_router.py`, prefix `/api/mcp`)

Purpose: expose both pipelines to external callers (other backends, AI agents, MCP clients) with flexible auth and a unified streaming answer endpoint.

- `make_mcp_token(user_id)` — issues a 30-day HS256 JWT with a `type: "mcp"` claim (distinguishes it from normal session JWTs so one can't be replayed as the other).
- `validate_mcp_token(token)` — decodes, checks `type == "mcp"`, returns `user_id` or raises 401.
- `authenticate()` — email+password or Azure SSO access_token (auto-creates Azure users on first login).
- `resolve_auth()` — tries `mcp_token` first, then email+password.
- Endpoints:
  - `POST /api/mcp/token` — issue a token (already-logged-in Bearer / email+password / Azure SSO).
  - `POST /api/mcp/context/{structured,unstructured,auto}` — context only, no answer generation. `auto` uses `route_question_to_source()`, an LLM classifier (available KPIs vs. document summaries/topics → JSON verdict), confidence threshold `AUTO_CONTEXT_CONFIDENCE_THRESHOLD = 0.6`; below threshold, defaults to structured (no ambiguous/both-context fallback).
  - `GET /api/mcp/context/sources` — which source types are active in a workspace.
  - `POST /api/mcp/documents/search` — filename search; supports an exact-filename bypass (`document_name`) that skips the document selector entirely.
  - `POST /api/mcp/answer/auto` — full SSE streaming endpoint (`StreamingResponse`, `text/event-stream`). Uses an `asyncio.Queue` + background task pattern: events (`routing`, `step`, `token`, `result`, `error`) are pushed onto the queue, a `None` sentinel signals stream completion. Accepts an optional `document_name` to force the unstructured path onto one specific document, bypassing the LLM router entirely.

---

## 7. Anomaly detection (registry wrapper pattern)

Two layers:

1. **`anomaly_detection/`** (repo root, outside `app/`) — standalone, bespoke Python pipelines (`cfo_pipeline.py`, `cmo_pipeline.py`) that connect directly to **Azure SQL Server** (via `pyodbc`) data warehouses, completely separate from the app's MySQL system DB.

   - `anomaly_detection/shared/db.py`: uses `threading.local()` (`_thread_local`) so `set_credentials(server, username, password)` / `clear_credentials()` let one request thread inject workspace-specific Azure SQL credentials without affecting other concurrent pipeline runs. Falls back to env vars when no thread-local override is set. `get_connection()` retries on Azure SQL serverless auto-pause wake-ups (error `40613`/`HYT00`/timeout, up to 5x).
   - **When importing `shared.db` from a wrapper module, import it via the exact same module path the pipeline itself uses (`shared.db`, not `anomaly_detection.shared.db`)** — these are different keys in `sys.modules` and therefore different module objects with independent `_thread_local` state. Getting this wrong means `set_credentials()` silently writes to a different object than `get_connection()` reads from. Safest: after importing the pipeline module (which triggers its own `from shared.db import ...`), grab the already-registered module via `sys.modules["shared.db"]` rather than re-importing.
2. **`app/pipelines/`** — thin "registry wrapper" modules (`cfo_anomaly.py`, `cmo_anomaly.py`) that bridge the standalone pipelines into the app:

   - `app/pipelines/registry.py` auto-discovers any module in `app/pipelines/` exposing `metadata() -> dict` and `run(session_id, selected_kpis, selected_dimensions, params) -> dict` (via `pkgutil.iter_modules`), registers it by `pipeline_key`. Singleton `pipeline_registry`.
   - Each wrapper: bootstraps `sys.path` to import the standalone package, loads `anomaly_detection/.env`, `_get_session_creds()` looks up the workspace's saved structured connection (via `app.domain.workspace.crud.list_sources` + `app.domain.connection.crud.get_connection_by_workspace_source`) from the main MySQL DB and injects those credentials into the pipeline's DB layer, runs the pipeline steps (`load_data → aggregate → run_detection → assign_actions → llm_enrich → save_results`), and always `clear_credentials()` in a `finally` block.

---

## 8. Auth patterns (`app/api/deps.py`)

| Dependency                    | Behavior                                                                                                                                                                                                                                                                                                                             |
| ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `get_current_user`          | Requires a valid Bearer JWT (session token). Raises 401 if missing/invalid/inactive. Default for most internal endpoints.                                                                                                                                                                                                            |
| `get_optional_user`         | Same decode logic, returns`None` instead of raising. Used where a frontend session is optional.                                                                                                                                                                                                                                    |
| `require_admin`             | Depends on`get_current_user`, additionally requires `role == "admin"` (403 otherwise).                                                                                                                                                                                                                                           |
| `require_user_or_mcp_token` | Three-way fallback for endpoints reachable by both the frontend and external/service callers: (1) Bearer JWT, (2)`mcp_token` query param (validated via `mcp.service.validate_mcp_token`), (3) `email`+`password` query params (via `mcp.service.authenticate`). Returns the resolved `user_id`, or 401 if none resolve. |

**Router-level vs. per-route auth**: some routers apply a blanket `dependencies=[Depends(get_current_user)]` at the router level (e.g. `ontology_router`'s primary `router`). Since that's strict (no override per-route), any endpoint that also needs to support `mcp_token`/email+password auth must live on a **separate router with the same path prefix but no blanket dependency** — see `ontology_router.public_router`, registered separately in `app/main.py`. Follow this pattern rather than trying to override a router-level dependency per-route (FastAPI doesn't support that cleanly).

---

## 9. Config (`app/core/config.py`)

`Settings(BaseSettings)` (pydantic-settings, reads `.env`, `extra="ignore"`), singleton `settings = Settings()`. Grouped by banner comments:

- **LLM**: `LLM_PROVIDER` (default `"openai"`) + per-provider settings for Azure OpenAI, OpenAI, Anthropic, Ollama, plus lowercase `@property` aliases consumed by `app/llm/orchestrator.py`'s `build_llm()`.
- **Database**: `SYSTEM_DB_*` → `database_url`/`database_connect_args` properties (MySQL).
- **Auth**: `SECRET_KEY`, `ACCESS_TOKEN_EXPIRE_MINUTES` (30), `REFRESH_TOKEN_EXPIRE_DAYS` (7), `CREATION_KEY`.
- **Azure AD**: `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` (SSO validation).
- **Azure AI Search**: endpoint/key + structured/document index name settings.
- **Azure Document Intelligence**: `AZURE_DI_ENDPOINT/KEY`.
- **Azure Blob Storage**: `AZURE_BLOB_CONNECTION_STRING/CONTAINER`.
- **Redis**: backs `app/core/cache.py`'s `context_cache`.
- **Anomaly Detection**: `ANOMALY_RESULTS_DIR` (default `"anomaly_results"`).
- `get_runtime_override(key)` + `_runtime_overrides` — per-request runtime overrides for workspace-level LLM config.

---

## 10. Coding practices — follow these when making edits

**Layering**

- Keep routers thin. A router function parses/validates the request (Pydantic schema), resolves auth (`Depends(...)`), calls into `crud.py` (pure DB ops) or `service.py` (business logic/orchestration/external calls), and handles only HTTP concerns (status codes, `HTTPException`, `response_model`). Don't put business logic directly in a router function.
- `crud.py` = direct SQLAlchemy queries only. `service.py` = business logic, cross-domain orchestration, external API calls (LLM, Azure Search). Pipeline domains additionally split into `retrieval.py` / `generator.py` / `engine.py` / `prompts.py` / `narrative.py` by pipeline stage.

**External sync failures are non-fatal**

- Any Azure Search sync after a DB write follows: DB write first (source of truth), then `try: azure_search_client.upsert_x(...); except Exception as e: logger.warning(f"Azure Search sync failed: {e}")`. Never let a search-index failure roll back or fail the primary DB operation. Apply the same pattern to any other best-effort external sync you add.
- `app/search/client.py` methods themselves catch and log errors internally, returning safe defaults (`[]`, `None`, no-op) rather than raising — callers should be able to assume these calls never explode.

**Logging**

- Every module gets `logger = logging.getLogger(__name__)` right after imports.
- Prefer f-string interpolation: `logger.info(f"[ComponentName] did X: {detail}")`. A `[BracketedComponentName]` prefix is a common convention for tracing which pipeline stage produced a log line — keep using it in pipeline code (`retrieval.py`, `mcp/service.py`, etc.).

**Comments**

- File/module-level docstrings should explain *purpose and non-obvious rationale*, not restate what the code does. Look at the header comments in `search/client.py` (why raw `@search.score` isn't trusted) and `nl_to_sql/retrieval.py` (why score-cutoff constants are shaped the way they are) as the standard to match — write these when you introduce a similarly non-obvious constraint or workaround, not for routine code.
- Section-banner comments (`# ── Label ─────...`) are used to break up long files into logical blocks. Follow this in files that already use it rather than introducing a different style.
- Default to no inline comments otherwise — well-named functions/variables should carry the "what"; comments are reserved for the "why" when it's genuinely non-obvious.

**Imports**

- Deferred/local imports inside function bodies are used deliberately and pervasively to avoid circular imports across domains (very common in `service.py` files that reach into other domains, e.g. `mcp/service.py` importing `nl_to_sql.service`, `workspace.crud`, `document.crud` inside function bodies). This is intentional, not a mistake — keep doing it for new cross-domain calls rather than hoisting them to the top and fighting circular-import errors.

**Async/sync**

- FastAPI endpoints and orchestration functions are `async def` when they await other awaitables (LLM calls, engine runs). DB/CRUD calls stay synchronous SQLAlchemy `Session` calls even inside `async def` functions — that's fine as long as they're fast; wrap genuinely blocking work (e.g. the sync Azure OpenAI client) in `asyncio.to_thread(...)` when it needs to run inside an async streaming path (see `mcp/service.py`'s `_run_unstructured`).

**Dependency injection vs. singletons**

- Prefer constructor-injected dependencies (see `NLToSQLEngine`) over module-level singletons for anything that varies per-request or needs test substitution.
- Module-level singletons (`azure_search_client`, `pipeline_registry`, `settings`) are appropriate specifically because they wrap a stateless external service client or a static registry — not a pattern to reach for by default.

**Score/threshold changes (search & retrieval)**

- Before changing any floor/ratio/gap constant in `nl_to_sql/retrieval.py` or scoring logic in `search/client.py`, check what scale the input score actually is on (cosine 0–1 vs. RRF-fusion unbounded) — mixing these up is the single most common bug class in this part of the codebase. If in doubt, log the raw scores for the failing query before tuning thresholds blind.

**SQL safety**

- The NL-to-SQL pipeline is read-only by design. Never remove or weaken the `_DANGEROUS_KEYWORDS` blocklist in `generator.py` without an explicit, deliberate decision to allow write operations — that blocklist is the only thing standing between an LLM-generated query and destructive SQL.

**Migrations**

- Any change to a model in `app/db/models/` needs a corresponding Alembic migration in `alembic/versions/`. Don't rely on implicit schema sync.

**Auth for new endpoints**

- Decide upfront: internal-frontend-only (`get_current_user`), optional-session (`get_optional_user`), admin-only (`require_admin`), or reachable-by-external-service-callers-too (`require_user_or_mcp_token`). If the router already has a blanket router-level auth dependency and you need a different auth strategy for one endpoint, split it into a parallel router with the same prefix rather than trying to bypass the blanket dependency (see §8).

---

## 11. Where to look first for common tasks

| Task                                                           | Start here                                                                                                                                                             |
| -------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Add a new ontology entity type                                 | `app/domain/ontology/{schemas,crud}.py`, then `app/search/indexes.py` + `client.py` if it needs to be searchable                                                 |
| Change NL-to-SQL table selection logic                         | `app/domain/nl_to_sql/retrieval.py` (`_select_tables`, `build_query_context`)                                                                                    |
| Change how documents are chunked/retrieved                     | `app/domain/nl_to_doc/retrieval.py`                                                                                                                                  |
| Add a new MCP-exposed endpoint                                 | `app/api/mcp_router.py` + `app/domain/mcp/service.py`, decide auth per §8                                                                                         |
| Add a new anomaly detection stream/pipeline                    | `anomaly_detection/` (bespoke logic) + a new thin wrapper in `app/pipelines/` implementing `metadata()`/`run()`                                                |
| Add a DB model                                                 | `app/db/models/`, then `alembic revision --autogenerate`                                                                                                           |
| Debug a "why is nothing relevant getting matched" search issue | Check whether the score being filtered is raw`@search.score` (untrustworthy) or has gone through `_rescore_by_cosine` — log raw scores before touching thresholds |
