# Schema change detection — redesign: table selection, real accept behavior, folded suggestions

The whole flow changed shape. The old single "check for changes" button unconditionally scanned every table in the connection and, on accept, silently no-op'd for several change types. All of that's fixed — this needs frontend rework, not just new fields to display.

## 1. New step: pick which tables to check

`GET /api/workspaces/{workspace_id}/connections/{connection_id}/monitor/checkable-tables`

```json
{
  "tables": [
    { "full_name": "dbo.orders", "table_name": "orders", "schema_name": "dbo", "object_type": "table", "is_cataloged": true },
    { "full_name": "dbo.new_table", "table_name": "new_table", "schema_name": "dbo", "object_type": "table", "is_cataloged": false }
  ]
}
```

One merged list — tables already in your semantic layer (`is_cataloged: true`, check these for drift) alongside live tables/views that exist in the database but were never cataloged (`is_cataloged: false`, selecting these brings them in as new). This is the only way left to discover a genuinely new table — the check itself no longer scans blindly.

`POST .../monitor/changes/check` now **requires** a body:
```json
{ "selected_tables": ["dbo.orders", "dbo.new_table"] }
```
`400` if empty. Only these tables get re-extracted and diffed — not the whole connection. Same async shape as before: `202`-style ack (`{"success": true, "message": "Schema check started", "selected_count": 2}`), poll `GET .../monitor/status` for `check_in_progress`, then `GET .../monitor/changes` or `GET .../monitor` for results. `409` if a check is already running.

**Required UI change**: the "check for changes" button becomes a two-step flow — open the picker (backed by `checkable-tables`), select tables, then trigger the check with that selection. There's no more "just click and see everything."

## 2. Accept now actually works for every change type

Previously, accepting `new_column`, `constraint_changed`, `new_relationship`, or `dropped_relationship` marked the change "accepted" and moved it to history **without changing anything** — `new_column` is probably the single most common real-world change, so this was a real gap, not an edge case. All 11 `change_type`s now genuinely update the stored table on accept, the same "touch only the one changed thing, leave the rest of the table's curation alone" way the other 7 already did — description/kpi_summary/business_domain and every other column's description/annotation are untouched by accepting an unrelated change.

**Also changed**: a `dropped_column`/`dropped_table`/`dropped_view` accept now sets `is_active: false` on top of the existing `"[DEPRECATED] ..."` description prefix. Before, a dropped column stayed fully active in NL-to-SQL context even though it no longer existed physically — queries could reference it and fail at execution. If your UI filters/greys out inactive columns anywhere, a dropped-and-accepted column will now correctly show as inactive rather than looking like a normal, live column with a weird description.

`PUT .../monitor/changes/{change_id}/accept` and `.../dismiss` are otherwise unchanged in shape — same `{"success": true, "snapshot": {...}}`, just `accept`'s `snapshot` now reflects a real update. `accept` gained one more field — see below.

## 3. Suggestions: folded into accept, not a separate queue to manage

Two things used to exist independently: accepting a **change** (the raw schema diff) and approving a **suggestion** (a proposed content update). They could both write the same description field, in either order, with no coordination — fixed by folding the safe part directly into accept and keeping only the part that genuinely needs a human's judgment as a separate step.

- **Column/table description updates** (renamed, dropped, type-changed, constraint-changed) now apply automatically as part of accepting the change itself — no separate approval action, no more "table-layer suggestions" to review at all.
- **Ontology-layer impacts** — a business rule, tribal knowledge entry, term mapping, or query example that references what changed — are computed right after accept and returned inline:
  ```json
  {
    "success": true,
    "snapshot": { ... },
    "ontology_suggestions": [
      {
        "suggestion_id": "...", "change_id": "...", "layer": "ontology",
        "entity_type": "rule_applies", "entity_id": "...", "entity_name": "Rule: Always filter...",
        "description": "Business rule applies to 'dbo.orders' which was affected by this change",
        "current_value": "dbo.orders",
        "suggested_value": "[REVIEW] Table 'dbo.orders' changed — verify rule still applies: ...",
        "status": "pending", "created_at": "..."
      }
    ]
  }
  ```
  **These still need an explicit approve/reject** — `PUT .../monitor/suggestions/{id}/approve` (body `{"reviewed_value": "..."}`) / `.../reject`, same as before. The reason: several `suggested_value`s are literally `"[REVIEW] ..."` placeholders flagging something for a human to look at, not a proposed final value — auto-writing that over a real business rule's text would destroy it, not help. Edit `reviewed_value` before approving if the suggested text isn't what you actually want written.
- **Removed**: the `blocked`/`blocked_by_name` fields that used to appear on pending suggestions in `GET .../monitor` (there was a dependency order — approve the table-layer suggestion before its related ontology-layer ones). That entire mechanism is gone: every suggestion you see now is immediately approvable, nothing to unblock first. `GET .../monitor`'s `summary` also dropped `blocked`/`actionable` counts (still has `total_pending`, `table_layer`, `ontology_layer` — `table_layer` will just always be `0` going forward, kept for response-shape stability).

**Required UI change**: drop any "blocked, approve the parent first" UI for suggestions — it no longer applies. Show `ontology_suggestions` from the accept response as a "N related items may need review" callout right after accepting, not buried in a separate suggestions tab someone has to remember to check.

## Error handling, unchanged from before

- `423` if the connection's workspace is locked.
- `403` on any action below your role (editor required for check/accept/dismiss/approve/reject).
- `404` on an unknown `change_id`/`suggestion_id`, or before any check has ever run.
