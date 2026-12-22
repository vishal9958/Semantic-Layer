# Two new optional fields — Table "Grain Level" and KPI "Group"

Two small additions to existing edit screens. No new pages, no new endpoints — both ride on APIs you already call.

---

## 1. Table "Grain Level"

**What it is:** a number on each table describing how detailed/granular its rows are, so the backend can tell which table to use when the same KPI could be computed from more than one table at different levels of detail (e.g. a daily cinema-level summary vs. a per-show table).

**Where it goes:** wherever you already edit a table's `description` / `business_domain` (the table detail/edit screen). Add one more field there.

**Endpoint:** `PATCH /api/workspaces/{workspace_id}/schema/tables/{table_name}?connection_id=...`
(same endpoint you already call for `description`/`business_domain`/`is_active`)

**New field:**
```json
{ "grain_level": 3 }
```
- Type: integer.
- Meaning: **lower = more detailed, higher = more summarized**. You (or the admin) define the scale once and apply it consistently to every table — e.g. `0 = transaction level, 1 = show/screen level, 2 = daily cinema-level summary, 3 = cinema level, 4 = region level, 5 = state level`. Adjust the actual scale/labels to match your data, the important part is that every table is ranked on the *same* scale so they're comparable to each other.
- Optional/nullable — tables without it just don't participate in grain-aware table selection (falls back to a less precise default). No validation needed beyond "it's an integer" — any consistent scale works.

**Suggested UI:** a plain number input (or a labeled dropdown, e.g. "Transaction / Show / Daily / Cinema / Region / State" mapped to 0–5) next to the existing description/business domain fields on the table edit screen.

**Read it back via:** `GET /api/workspaces/{workspace_id}/schema/tables/{table_name}?connection_id=...` (already returns full table JSON) — `grain_level` will be present there once set.

---

## 2. KPI "Group"

**What it is:** a free-text tag on a KPI term, letting several KPIs be grouped under a named bucket (e.g. "Operations", "Financial", "Movie Performance") so a question like *"show operations KPI for FY26"* can pull in every KPI tagged `Operations` at once, instead of the user having to name each metric individually.

**Where it goes:** wherever you already edit a KPI term's `category` ("KPI" vs "Dimension") — the ontology term create/edit screen.

**Endpoints:** the existing ontology term endpoints (same shape as `category`):
- `POST /api/workspaces/{workspace_id}/ontology/terms` (create)
- `PATCH /api/workspaces/{workspace_id}/ontology/terms/{term_id}` (edit)

**New field:**
```json
{ "group_name": "Operations" }
```
- Type: string, optional/nullable.
- **Only meaningful for KPI terms** (leave it blank for Dimension terms — grouping only applies to "give me a whole bucket of KPIs" questions).
- No fixed list enforced by the backend — whatever string you type becomes a valid group. To make grouping actually useful, be consistent: reuse the exact same string across every KPI meant to belong to the same bucket (e.g. always `"Operations"`, not sometimes `"Ops"`) — matching is exact, not fuzzy.

**Suggested UI:** a text input or a searchable/creatable dropdown (so the user can either pick an existing group name already used by other KPIs, or type a new one) next to the existing `category` selector on the KPI term editor. A creatable-select is the safer choice — it avoids someone accidentally typing a near-duplicate group name (`"Operations"` vs `"Operation"`) that the backend would treat as two different groups.

**Read it back via:** `GET /api/workspaces/{workspace_id}/ontology/terms` — `group_name` is present on every term object once set.

---

## Why these matter (context, not action needed)

Both feed the backend's table/KPI resolution for SQL-generation context (`/context/structured` and related endpoints) — `grain_level` fixes cases where the same KPI exists in multiple tables at different detail levels, and `group_name` handles "give me a category of KPIs" questions instead of one-metric-at-a-time. Neither field is required for existing functionality to keep working — they're additive, and only unlock better results once populated.
