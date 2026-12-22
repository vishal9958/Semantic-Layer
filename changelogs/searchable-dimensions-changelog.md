# Searchable Dimensions — new feature, needs a new frontend page

## What this is

A new config feature: per workspace, an admin can mark specific `(table, column)` pairs from the connected warehouse as **"searchable dimensions"** — e.g. `dbo.DimCampaign.CampaignName` labeled "Campaign", `dbo.DimProduct.ProductName` labeled "Product". This powers a search/autocomplete picker elsewhere in the product (type "Camp" → get matching campaign names).

**Important:** this backend only stores and serves the *config* (which columns are searchable, with what label/key). It does **not** execute the actual warehouse search itself — that happens elsewhere, using the `table_name`/`column_name` this API returns. This page's job is purely: let the admin pick and toggle which columns get this treatment.

All endpoints are under `/api/workspaces/{workspace_id}/dimensions`.

---

## New page needed: "Searchable Dimensions" config

Suggested flow for the admin:

1. **Load candidates** — `GET /candidates` returns every `(table_name, column_name, data_type)` pair already known from the workspace's extracted schema (no new extraction, just reads what schema sync already stored). Use this to populate a picker/dropdown instead of free-text table/column entry.
2. **Load current config** — `GET ""` (no `/searchable` suffix) returns **all** configured entries for this workspace, active and inactive, so the page can show current state (including toggled-off ones) rather than only the "live" set.
3. **Add a new entry** — `POST ""` with `{"label": "...", "table_name": "...", "column_name": "..."}`. `key` is optional — if omitted, it's auto-slugified from `label` (e.g. "Campaign Name" → `campaign_name`); you can also pass `key` explicitly if you want a specific stable identifier. Returns `409` if the resulting key already exists in the workspace — surface that as a validation error, don't silently retry.
4. **Toggle on/off** — `PATCH /{dimension_id}` with `{"is_active": true|false}` — this is the actual on/off switch the picker page needs. Same endpoint also supports editing `label`/`table_name`/`column_name`/`key` if you want an inline-edit UX (also 409s on key collision).
5. **Remove an entry** — `DELETE /{dimension_id}`.

## Endpoint reference

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/workspaces/{workspace_id}/dimensions/candidates` | Bearer | List available (table, column) pairs to choose from |
| `GET` | `/api/workspaces/{workspace_id}/dimensions` | Bearer | List all configured entries (active + inactive) — for this admin page |
| `POST` | `/api/workspaces/{workspace_id}/dimensions` | Bearer | Create a new searchable dimension entry |
| `PATCH` | `/api/workspaces/{workspace_id}/dimensions/{dimension_id}` | Bearer | Edit fields and/or toggle `is_active` |
| `DELETE` | `/api/workspaces/{workspace_id}/dimensions/{dimension_id}` | Bearer | Remove an entry |
| `GET` | `/api/workspaces/{workspace_id}/dimensions/searchable` | Bearer, or `mcp_token`, or `email`+`password` query params | **Not for this admin page** — this is the public read contract other services use to fetch the *active* set only. Listed here for completeness. |

All "Bearer" endpoints use the same session auth as every other admin page in the product — nothing new there.

## Response shapes

**`GET /candidates`**
```json
{
  "candidates": [
    {"table_name": "dbo.DimCampaign", "column_name": "CampaignName", "data_type": "nvarchar"},
    {"table_name": "dbo.DimProduct", "column_name": "ProductName", "data_type": "nvarchar"}
  ]
}
```

**`GET ""` (admin list) and `POST`/`PATCH` responses** — full row shape:
```json
{
  "id": "uuid",
  "workspace_id": "uuid",
  "key": "campaign",
  "label": "Campaign",
  "table_name": "dbo.DimCampaign",
  "column_name": "CampaignName",
  "is_active": true,
  "created_at": "2026-07-31T12:00:00",
  "updated_at": "2026-07-31T12:00:00"
}
```
`GET ""` (list) returns a bare array of the above shape, not wrapped in an envelope key.

**`GET /searchable`** (public contract — only active entries, trimmed fields):
```json
{
  "dimensions": [
    {"key": "campaign", "label": "Campaign", "table_name": "dbo.DimCampaign", "column_name": "CampaignName"}
  ]
}
```

## Error handling to build for

- `409 Conflict` on `POST`/`PATCH` when the `key` (explicit or auto-slugified) already exists in the workspace — show this as a form validation error ("this key is already in use") with the message from `detail`.
- `404 Not Found` on `PATCH`/`DELETE` with an unknown `dimension_id`.
- Deleting a workspace cascades — all its searchable dimension entries are removed automatically, no separate cleanup needed on your side.
