# Workspace calendar

**Date:** 2026-10-22
**Type:** Additive. One nullable column, three endpoints, one admin screen. **Run the migration before deploying the code.** Clients that do not know the endpoint are unaffected.
**Files:** new `app/domain/workspace/calendar.py`, `app/api/calendar_router.py`, `alembic/versions/a4d8c2e6b0f3_add_calendar_to_workspaces.py`; edited `app/db/models/workspace.py`, `app/domain/workspace/{schemas,crud,promotion}.py`, `main.py`. Frontend: `src/api/calendar.ts`, `src/lib/calendarPreview.ts`, `src/components/workspaces/WorkspaceCalendarView.tsx`, `WorkspaceSettingsModal.tsx`.

## Why
Applications built on this layer (paramparah first) now resolve time periods ("this year to date", "last 7 days", "FY-26") to exact dates **in code**, per question and again on every refresh of a pinned answer. That needs the organisation's calendar rules: when its fiscal year starts, its timezone, which day a week starts on... These are organisation rules like the KPIs and business rules, so they are configured here, per workspace, from the admin UI, instead of being written into each application.

This layer deliberately does **not** resolve periods: the previous attempt (a `time_period` produced inside the multi-task intent-extraction prompt) was removed on the pvr line because LLM date arithmetic was unreliable. It stores and serves the **rules** only.

## The setting
`workspaces.calendar` (JSON, NULL = not configured), validated by `CalendarSettings`:

| field | default | meaning |
|---|---|---|
| `timezone` | `UTC` | IANA name; "today" is today in this zone |
| `fiscal_year_start_month` | `1` | 1 = fiscal year is the calendar year; 4 = April to March |
| `fiscal_year_naming` | `end_year` | `end_year`: FY-26 = Apr 2025 to Mar 2026; `start_year` |
| `fiscal_year_label` | `FY-{yy}` | tokens `{yy} {yyyy} {yy_start} {yyyy_start} {yy_end} {yyyy_end}` |
| `quarter_label` | `Q{n}` | token `{n}` |
| `week_start` | `0` | 0 = Monday ... 6 = Sunday (English day names are accepted) |
| `data_lag_days` | `0` | "to date" ends this many days before today |
| `year_basis` | `fiscal` | what a bare "year", "YTD", "Q2" means: `fiscal` or `calendar` |
| `date_order` | `dmy` | how `03/04/2026` is read |
| `max_span_days` / `max_future_days` | `3660` / `366` | limits on what a user may pick |

Add new fields as OPTIONAL with a default: applications ignore keys they do not know.

## Endpoints
- `GET /api/workspaces/{workspace_id}/calendar` -> `{configured: bool, calendar: {...every field...}}`. Auth: Bearer, `mcp_token` or email+password (same as `/dimensions/searchable`), viewer or above. `configured: false` = nobody has set one; `calendar` then holds the defaults and a client should use its own fallback.
- `PUT /api/workspaces/{workspace_id}/calendar`: the whole object (a field left out gets its default). Editor or above; refused with 423 while the workspace is locked. 422 for an invalid value (unknown timezone, month 13, a label token that does not exist).
- `DELETE /api/workspaces/{workspace_id}/calendar`: back to "not configured".
- `PATCH /api/workspaces/{id}` also accepts `calendar` (null clears it), and `WorkspaceRead` returns it (`null` = none).
- **Promotion** copies the source workspace's calendar to the target (it is a definition, like the KPIs and rules).

## Admin UI
Workspace Settings -> **Calendar**: time zone (with the zone list), fiscal-year start, week start, labels, data lag, date order, limits, and a live line "Today, with these rules": the date, the fiscal year and quarter, and the day this week began, so a wrong setting is seen before it is saved. Viewers see it read-only; a locked workspace is read-only.

## Deploy
`alembic upgrade head` (adds the nullable `calendar` column; a single head). This change is on the generic line (the one `cogitx-semantic-intelligence-backend` deploys); the pvr line is untouched and needs the same migration if it should offer the setting. Then set each workspace's calendar from the UI. For the Paramparah workspace: time zone `Asia/Kolkata`, fiscal year starts in April, named for the year it ends, label `FY-{yy}`, week starts Monday, fiscal basis.

## Not included
Per-table or per-KPI date-column hints (the applications bind dates with tokens in the SQL, so the LLM already picks the column from the schema), and any resolution of periods inside this layer.
