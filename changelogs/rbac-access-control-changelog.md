# Role Management & Access Control — frontend handover

Big one. Workspaces used to be open to any logged-in user who knew the UUID; that's gone. Every workspace now has real membership + roles, self-signup is open again but a fresh account can't do anything until an admin grants it access, and there's a new credential type for service integrations. This note covers everything the frontend needs to adopt.

## 1. The core change: workspace roles

Three roles per workspace, ranked `viewer < editor < owner`:
- **viewer** — read everything (catalog, schema, connections, documents), ask questions. Cannot change anything.
- **editor** — viewer + create/update/delete catalog & config (ontology, tables, connections, dimensions, rules, documents, anomaly pipelines/schedules).
- **owner** — editor + delete the workspace, manage members/roles, lock/unlock it.

A global admin (a separate, platform-wide role — see §3) bypasses membership entirely and can touch any workspace at any role level, without being added as a member.

**Every workspace-scoped GET now requires at least `viewer`.** This is the breaking part — previously any authenticated user could read (and write) any workspace by UUID. Now a user who isn't a member gets `403` on **reads too**, not just writes.

### New field: `my_role`

`GET /api/workspaces/{id}`, `GET /api/workspaces/` (list), and every response from the lock endpoints now include:
```json
{ "my_role": "owner" }
```
This is the calling user's own resolved role for that workspace (`"owner"` for an admin's bypass access). Use it to drive what edit/delete/manage-members affordances to show — don't infer permissions from anything else client-side, always trust `my_role` (or a `403` from the server) as the source of truth.

## 2. New endpoints — membership management

All under `/api/workspaces/{workspace_id}`:

| Method | Path | Min role | Notes |
|---|---|---|---|
| GET | `/members` | viewer | List members: `{id, workspace_id, user_id, email, role, created_at}[]` |
| POST | `/members` | owner | Body `{email, role}`. **404** if no account exists for that email yet — they need to sign up first (§3), then be added. |
| PATCH | `/members/{member_id}` | owner | Body `{role}`. **409** if this would leave the workspace with zero owners. |
| DELETE | `/members/{member_id}` | owner | Same 409 last-owner protection. |

**Suggested UI:** a "Members" tab/panel on the workspace settings page — list with role dropdown per row (owner-only edit), an "Add member" input (email + role picker), and disable the remove/demote control on the sole remaining owner (or just let the 409 surface — either works, disabling proactively is nicer).

## 3. Signup is open — but a fresh account starts with zero standing capability

`POST /api/auth/signup` is unauthenticated and open again, same as before this feature — build/keep the self-service signup UI. What changed is what a fresh account can *do*:

- It always lands as a bare global **`viewer`**, logged straight in (`TokenResponse`), regardless of what the request body asks for.
- A bare viewer has **no workspace memberships**, so every workspace endpoint `403`s it — it can't see or touch any existing workspace.
- A bare viewer also **cannot create a workspace** — `POST /api/workspaces` now requires the global role `admin` or `modeler` (see below). It gets a `403` there too.

So signing up is safe to leave fully open — an account is inert until an admin does one of:
- **Add it to an existing workspace** (§2's `POST /members`) — gives it that workspace's role, nothing more.
- **Promote its global role to `modeler`** (via `PATCH /api/auth/users/{id}`, below) — lets it create and own its own workspaces from then on. `admin` can also create workspaces (and bypasses everything else, per §1).

```json
// self-signup — same request as always
{ "email": "person@company.com", "password": "..." }
// 201, logged in — always role: "viewer", regardless of request body
{ "access_token": "..." }
```

**New admin endpoints for account management:**

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/api/auth/users` | — | List all accounts |
| PATCH | `/api/auth/users/{user_id}` | `{role?, is_active?}` | Promote/demote (`role`: `"admin" \| "modeler" \| "viewer"`), or deactivate (takes effect on that user's *very next request* — no waiting for token expiry) |

**Suggested UI:** an admin-only "Users" settings page — list, role dropdown (`admin`/`modeler`/`viewer`, with a hint that `modeler`+ is what's needed to create workspaces), active/inactive toggle. This plus §2's members panel are together "how you grant a signed-up user actual access."

One exception: an **admin-authenticated** call to `/signup` may set `role`/`is_service_account` on the body directly (e.g. to pre-elevate someone, or create a password-less service account — see §4) — that variant returns the plain created record instead of tokens, since the admin shouldn't get logged in as the account they just made for someone else.

**Azure SSO note:** `/api/auth/login/azure` no longer auto-creates an account on first login — the email must already have an account (via self-signup, or admin-created) or it's a `403`. If there's SSO login UI, its error handling should account for this.

## 4. Service accounts + API keys (for system integrations, not end users)

For a backend-to-backend integration (not a person using the UI): a **service account** is a special user (`is_service_account: true`) with no password, authenticated via a long-lived, revocable API key instead. Probably not something most frontend surfaces need, unless there's an admin/ops panel for managing integrations — flagging in case there is.

```
POST   /api/auth/users/{user_id}/api-keys   {label, expires_at?}  -> {api_key: "sk_..."} — shown ONCE
GET    /api/auth/users/{user_id}/api-keys   -> list (never the raw key)
DELETE /api/auth/users/{user_id}/api-keys/{key_id}   -> revoke, effective immediately
```
Create the service account via an **admin-authenticated** `POST /api/auth/signup` with `is_service_account: true` and no `password` (the one exception noted in §3 — an admin caller can set this directly), add it to whichever workspace(s) it needs via §2's members endpoint, then mint a key. All admin-only.

## 5. What to handle everywhere, generically

- **`403` on a GET is now a real, expected case** — "you're not a member of this workspace," not a bug. Show a clean "you don't have access" state rather than treating it as an error.
- **`404` on `POST /members`** means the email has no account yet — show something like "no account found for that email — ask them to sign up (it's open), then add them."
- **`403` on `POST /api/workspaces`** means the user's global role is a bare `viewer` — show something like "you don't have permission to create workspaces yet — ask an admin to grant you access, or to add you to an existing one."
- **`409` on member role-change/removal** means "workspace needs at least one owner" — show that message rather than a generic failure.
- Two endpoints that were previously open to any/no auth now require it: `GET /api/mcp/context/sources` and the plain `POST` NL-to-SQL query endpoint. Only relevant if anything calls these without a token today.
