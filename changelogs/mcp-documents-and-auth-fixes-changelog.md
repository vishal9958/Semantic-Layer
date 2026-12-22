# MCP document access, multi-file upload & auth fixes

Four changes, aimed mostly at external MCP integrations (service accounts) plus one internal bug fix. One of these is a **breaking change** to the upload endpoint — see §2.

## 1. Sources & documents endpoints now accept `mcp_token`

Previously, `GET /api/workspaces/{workspace_id}/sources` and everything under `/api/workspaces/{workspace_id}/documents/*` only accepted a Bearer session token — a service account (API key) couldn't use them at all. They now accept **Bearer token or an `mcp_token`/`sk_...` API key**, passed as a query param on these routes (`?mcp_token=sk_...`) — deliberately **not** email+password, same policy as the rest of the `/api/mcp/*` surface (a service-to-service caller should never hold a real human's password). `GET /api/mcp/context/sources` was quietly still accepting email+password from before this policy was applied there — closed now too.

Role requirement is unchanged in spirit, just now enforced for both credential types: reads need `viewer`, writes (`upload`, `delete`, `reprocess`, update summary) need `editor`. To let a service account upload/edit documents, add it as an `editor` member of the workspace, same as a human:
```json
POST /api/workspaces/{workspace_id}/members
{ "email": "<service-account-email>", "role": "editor" }
```

No changes for the frontend here — a logged-in user's Bearer token still works exactly as before on every one of these endpoints.

## 2. Upload now takes multiple files — ⚠️ breaking change

`POST /api/workspaces/{workspace_id}/documents/{source_id}/upload` accepts **one or more files per call** now instead of exactly one.

**Before:** a single multipart field named `file`.
**Now:** a multipart field named `files`, repeated once per file (standard multi-file-upload form shape).

The response changed from a single object to a **list**, one entry per file, in the order they were sent:
```json
[
  { "filename": "a.pdf", "status": "queued", "document_id": "...", "source_id": "...", "version": 1 },
  { "filename": "b.pdf", "status": "already_indexed", "document_id": "...", "version": 2 }
]
```
`status` is `"queued"` (processing started in the background) or `"already_indexed"` (identical file already exists at that filename — no-op, not an error). One bad file in the batch doesn't block the others; check each entry independently.

**Action needed:** any existing caller (frontend or the external MCP integration) sending a single `file` field needs to switch to `files` and expect a list back, even for a single-file upload.

## 3. `source_id` — scope context retrieval to one source

`POST /api/mcp/context/unstructured` and `POST /api/mcp/context/auto` accept a new optional field:
```json
{
  "workspace_id": "...",
  "question": "...",
  "mcp_token": "sk_...",
  "source_id": "..."
}
```
When set, retrieval is restricted to that one source's documents instead of searching the whole workspace — useful when the caller already knows which document collection is relevant and wants to skip the semantic document selector guessing across all of them. Get `source_id` from `GET /api/workspaces/{workspace_id}/sources` (§1).

Validation: a `source_id` that doesn't exist, belongs to a different workspace, or isn't an unstructured (document) source returns `404` before any retrieval work happens. Omitting it keeps the existing whole-workspace behavior — fully backward compatible. `document_name` still works the same as before and combines with `source_id` if both are given. Has no effect on `/context/structured` (not accepted there — no notion of a document source in a SQL context) or on `/answer/auto` (out of scope for this change).

## 4. Bug fix: refresh tokens were never cleaned up (no API change)

Internal-only fix, nothing for the frontend to change. `POST /api/auth/refresh` and login previously *revoked* a user's old refresh token but never deleted the row, so the `refresh_tokens` table grew forever (one real account had accumulated 117 dead rows). Login/refresh/logout now delete the old row outright, and the table has a DB-level constraint enforcing exactly one row per user. No behavior change from the frontend's point of view — cookies, expiry, and rotation all work exactly as before.
