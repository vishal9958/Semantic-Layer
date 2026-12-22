# Workspace promotion (dev/UAT → production) — 1 new endpoint + 2 new workspace fields

Moving a workspace's semantic layer to a separate environment used to mean manually creating a new workspace and re-uploading everything by hand. There's now a first-class **promote** action: pick (or create) a target workspace, and it replaces the target's content with the source's current state in one call. Connections are never touched — each environment keeps pointing at its own database.

**New fields on the workspace object** (`GET/PATCH /api/workspaces/{workspace_id}`, create/list responses):
```json
{ "environment": "uat", "promoted_from_id": "0f2a...-workspace-id" }
```
- `environment` — a plain label (`"development" | "uat" | "production"`, or `null` for an unlabeled workspace). It's just metadata for the UI — access control is still entirely `my_role`/membership, unrelated to this.
- `promoted_from_id` — set only on a workspace that was created (or explicitly linked) as another workspace's promotion target. `null` for everything else. Use it to show "this is the UAT copy of X" type context.

You can also set `environment` at creation time now: `POST /api/workspaces` accepts an optional `"environment"` field in the body.

## ⚠️ Update: promotion is now asynchronous — the response shape changed

A promotion can take a couple of minutes on a workspace with a lot of content (copying + re-indexing everything into Azure Search). `POST /promote` used to block for that whole time and return the full result. **It no longer does.** If you built against the original version of this doc, the request body is unchanged but the response is not — read this section.

## The endpoint

`POST /api/workspaces/{workspace_id}/promote` — **owner-tier required on both the source workspace (the `{workspace_id}` in the path) and the target.** Returns almost immediately — it only resolves/validates the target and kicks the actual work off in the background.

```json
// request — unchanged
{
  "environment": "uat",
  "target_workspace_id": null,        // omit to auto-create-or-reuse; set to promote into a specific existing workspace
  "target_name": null,                // only used if a new target gets created
  "target_description": null
}
```

```json
// response — NEW shape, returned right away (not the full result)
{
  "source_workspace_id": "...",
  "target_workspace_id": "...",
  "target_created": true,
  "environment": "uat",
  "status": "running"
}
```

**First call for a given `environment`** (no matching target linked yet): creates a new workspace named `target_name` (default: `"<source name> (<environment>)"`), makes the calling user its owner, links it, and starts promoting into it. `target_created: true`.

**Every later call** with the same `environment` and no `target_workspace_id`: finds the already-linked target automatically and re-promotes into it — nothing to remember or look up. `target_created: false`.

**Explicit `target_workspace_id`**: promotes into that specific workspace instead. If it isn't linked to any source yet, it gets adopted as this source's target for the given `environment` (useful for formalizing a UAT workspace you'd already created by hand before this feature existed). `409` if it's already linked as the target of a *different* source workspace, if it's the same workspace as the source, **or if a promotion into that target is already running** (call `/promote` again on the same target before the previous one finished).

**Every promotion is a full replace, not a merge** — the target's existing content for everything in scope below is wiped and rebuilt from the source's current state. Re-running it is the normal way to push a new round of edits through; don't expect partial/incremental behavior.

## Tracking progress — `GET /api/workspaces/{target_workspace_id}/promote/status`

Poll this on the **target's** id — the one you got back as `target_workspace_id` above, not the source you posted to. Viewer-tier is enough to read it.

```json
// while running
{
  "status": "running",
  "progress": 4,
  "total": 11,
  "current_stage": "Copying query examples",
  "error": null,
  "result": null
}
```

```json
// once finished
{
  "status": "succeeded",
  "progress": 11,
  "total": 11,
  "current_stage": "Done",
  "error": null,
  "result": { /* the full result object — see below, same shape as the old synchronous response */ }
}
```

`status: "failed"` means the whole run aborted (an unhandled error, not a per-item skip) — `error` carries the exception message, and `result` stays `null`; the target's content may be left partially rewritten from whatever stage it reached. A `"failed"` or `"succeeded"` run's target is unlocked for a fresh attempt — `POST /promote` again to retry.

**Suggested polling cadence:** every 2–3 seconds while `status === "running"`, stop once it's `"succeeded"` or `"failed"`. `workspace.promotion_status` is also echoed on `GET /api/workspaces/{id}` itself (just the status string, not progress/stage) if you want a lightweight "promotion in progress" indicator elsewhere in the app without a second poll loop.

## What's in scope, and what isn't

| Promoted | Not promoted |
|---|---|
| Ontology terms, query examples, business rules, tribal knowledge, why-rules | **Connections** — each environment keeps its own DB host/credentials, always |
| Anomaly pipeline attachments + schedules (execution history/results are not) | **Documents** (uploaded files under unstructured sources) — stays a manual per-environment step |
| Table-level curation: description, KPI summary, business domain, column annotations | Raw physical schema facts (row counts, sample values, data types) — the target's own extraction owns those |
| Manually-added relationships (the ones you add via the relationships UI) | Auto-detected relationships — the target re-detects its own during schema extraction |
| Searchable dimensions | — |

**The schema-dependent row (table curation / relationships / dimensions) only works once the target already has its own connection configured and schema extracted.** Promoting before that just skips those parts with a warning — it doesn't block the rest. Run the promotion again anytime after the target's schema exists and that content will populate on the next call.

**A locked target blocks promotion** — same as any other edit: `423` if the target workspace is locked, unlock it first (or ask its owner to).

## Result shape — same as before, just arrives via `result` on the status poll now

```json
{
  "source_workspace_id": "...",
  "target_workspace_id": "...",
  "target_created": false,
  "environment": "uat",
  "promoted_at": "2026-09-09T12:00:00Z",
  "ontology_terms": { "attempted": true, "created": 12, "skipped": 0, "errors": [] },
  "query_examples": { "attempted": true, "created": 8, "skipped": 0, "errors": [] },
  "business_rules": { "attempted": true, "created": 4, "skipped": 0, "errors": [] },
  "tribal_knowledge": { "attempted": true, "created": 2, "skipped": 0, "errors": [] },
  "why_rules": { "attempted": true, "created": 3, "skipped": 0, "errors": [] },
  "anomaly_pipelines": { "attempted": true, "created": 1, "skipped": 0, "errors": [] },
  "anomaly_schedules": { "attempted": true, "created": 1, "skipped": 0, "errors": [] },
  "table_curation": { "attempted": true, "created": 9, "skipped": 1, "errors": [] },
  "relationships": { "attempted": true, "created": 5, "skipped": 1, "errors": [] },
  "searchable_dimensions": { "attempted": false, "created": 0, "skipped": 0, "errors": [] },
  "warnings": [
    {
      "stage": "table_curation",
      "code": "table_not_found",
      "message": "Table 'dbo.legacy_orders' not found on the target — curation skipped for it.",
      "source_ref": "dbo.legacy_orders",
      "target_ref": null
    }
  ]
}
```

Each stage's `attempted: false` means it was structurally skipped (e.g. a feature flag is off, or — for `table_curation`/`relationships`/`searchable_dimensions` — the target has no schema yet), not that it failed. `errors` on a stage is for genuine per-item failures during that stage; `warnings` (flat, stage-tagged) is specifically for **drift** — something in the source that couldn't be matched onto the target (a missing table/column/relationship target). Neither kind blocks the rest of the promotion; a table not matching doesn't stop the ontology terms from copying.

## Suggested UI

- On a workspace's settings/overview, show `environment` as a badge and, if `promoted_from_id` is set, a link back to the source workspace.
- A "Promote" action (owner-only, matching how lock/unlock and member management are already gated) — a simple form: environment picker, optional target name (only shown/relevant the first time). After the first promotion for an environment, subsequent clicks don't need any input at all — just confirm and go.
- **On submit**, don't block the button on the `POST /promote` response — it returns fast. Immediately start polling `GET /{target_workspace_id}/promote/status` and show a progress UI (a bar or spinner driven by `progress`/`total`, with `current_stage` as the label — e.g. "4 of 11 — Copying query examples"). This is the actual fix for the multi-minute wait: the user sees *something happening* stage-by-stage instead of a frozen screen for 2–3 minutes.
- The user should be free to navigate away and back — re-opening the target workspace and polling `/promote/status` again picks up wherever the run is. `workspace.promotion_status` on the plain `GET /api/workspaces/{id}` response is enough to show a lightweight "promotion in progress" badge elsewhere without a dedicated poll loop.
- Once `status` is `"succeeded"`, render `result` as a per-stage summary (counts), with `result.warnings[]` underneath as an expandable "N items skipped — details" section grouped by `stage`. Treat it like a diff/deploy-log view, not a pass/fail result — a promotion with warnings still succeeded.
- `status: "failed"`: show `error` directly and offer a retry (`POST /promote` again into the same target — it's safe to re-run).
- `409` on `POST /promote`: three possible reasons, all fine to surface via the raw `detail` message — "already linked to a different source," "can't promote a workspace into itself," or "a promotion into this workspace is already running" (e.g. a double-click, or someone else on the team also hit promote).
- `423` on `POST /promote`: same treatment as everywhere else locking shows up — "target workspace is locked" message, point at unlocking it.
