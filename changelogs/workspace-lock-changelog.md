# Workspace lock (production freeze) — 3 new endpoints + 1 new status code to handle

A workspace can now be locked with a secret key to block all catalog/config edits — meant for production, so nobody accidentally changes ontology/schema/connections/etc. after go-live.

**New fields on the workspace object** (`GET/PATCH /api/workspaces/{workspace_id}`, and the create/list responses):
```json
{ "is_locked": true, "locked_at": "2026-09-03T10:00:00", "locked_by_user_id": "..." }
```
`is_locked` is what the UI should key off of. `lock_secret_hash` is never returned — there's no way to read the key back, only verify it.

**New endpoints, all under `/api/workspaces/{workspace_id}`:**
- `POST /lock` — body `{"secret_key": "<key>"}`. Sets the key and engages the lock. Fails with `409` if already locked (must unlock first to rotate the key).
- `POST /unlock` — body `{"secret_key": "<key>"}`. `403` on wrong key, `400` if not locked, `200` + updated workspace on success.
- `POST /force-unlock` — no body. **Admin role only** (`403` for non-admins) — a break-glass override for a lost/forgotten key, bypasses the secret entirely.

**The behavior change to handle everywhere:** while `is_locked` is true, every catalog/config write returns **HTTP 423 (Locked)** with a `detail` message, instead of the usual success/error. This applies to ontology terms/rules/tribal-knowledge/examples, table & schema metadata, connections, dimensions, why-rules, and documents — anywhere the app currently does a POST/PUT/PATCH/DELETE against a workspace's configuration. Reads (GET) are unaffected. Asking questions (NL-to-SQL / chat) is also unaffected — locking only blocks editing, not querying.

**Suggested UI:**
- A lock/unlock control somewhere workspace-level (settings page or a header badge), showing `is_locked` state and a "locked since / by" hint from `locked_at`/`locked_by_user_id` if you resolve that to a name.
- Locking and unlocking both just need a key input — same modal shape for both actions.
- Globally, treat a `423` response the same way you'd treat a `403` on any edit action: show its `detail` message instead of a generic error, and optionally disable edit affordances outright when `is_locked` is true so users don't hit the 423 in the first place.
- No special UI needed for `/force-unlock` beyond gating it behind whatever "admin-only" check the app already does elsewhere — treat it as a recovery action, not a normal control.
