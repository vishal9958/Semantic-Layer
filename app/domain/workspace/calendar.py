"""
A workspace's calendar: the organisation's rules for time, which the applications that use this semantic layer need to turn
"this year to date" or "last 7 days" into dates.

The semantic layer does NOT resolve time periods. It stores and serves the RULES, as structured settings with a form in the
admin UI, and the application (which has the question, today's date and the answer to re-run) does the date arithmetic with
them. A workspace that has not configured a calendar has none (`configured: false`); the response then carries the
defaults below, and clients fall back to their own settings.

The fields are a contract with the applications: add new ones as OPTIONAL with a default.
"""
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

_WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}


class CalendarSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # IANA name. "Today" is today in THIS zone, whatever the application server's own zone is.
    timezone: str = "UTC"
    # 1 = the fiscal year is the calendar year; 4 = April to March.
    fiscal_year_start_month: int = Field(1, ge=1, le=12)
    # Which year a fiscal year is named for: "end_year" (FY-26 = Apr 2025 to Mar 2026) or "start_year" (Apr 2025 to Mar 2026 = FY-25).
    fiscal_year_naming: Literal["end_year", "start_year"] = "end_year"
    # Tokens: {yy} {yyyy} (the naming year), {yy_start} {yyyy_start}, {yy_end} {yyyy_end}.
    fiscal_year_label: str = "FY-{yy}"
    # Token: {n}.
    quarter_label: str = "Q{n}"
    # 0 = Monday ... 6 = Sunday; the English names are accepted too.
    week_start: int = Field(0, ge=0, le=6)
    # How many days behind today the data is loaded: "to date" ends this many days before today.
    data_lag_days: int = Field(0, ge=0, le=31)
    # What a bare "year", "YTD", "this year" or "Q2" means.
    year_basis: Literal["fiscal", "calendar"] = "fiscal"
    # How a numeric date such as 03/04/2026 is read.
    date_order: Literal["dmy", "mdy"] = "dmy"
    # Guards on what a user can ask for or pick.
    max_span_days: int = Field(3660, ge=1, le=36600)
    max_future_days: int = Field(366, ge=0, le=3660)

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
            raise ValueError(f"unknown timezone {value!r} (use an IANA name such as Asia/Kolkata)") from exc
        return value

    @field_validator("week_start", mode="before")
    @classmethod
    def _week_start_name(cls, value):
        if isinstance(value, str) and value.strip().lower() in _WEEKDAYS:
            return _WEEKDAYS[value.strip().lower()]
        return value

    @field_validator("fiscal_year_label")
    @classmethod
    def _label_tokens(cls, value: str) -> str:
        try:
            value.format(yy="26", yyyy="2026", yy_start="25", yyyy_start="2025", yy_end="26", yyyy_end="2026")
        except (KeyError, IndexError, ValueError) as exc:
            raise ValueError("use only {yy}, {yyyy}, {yy_start}, {yyyy_start}, {yy_end}, {yyyy_end} in the label") from exc
        return value

    @field_validator("quarter_label")
    @classmethod
    def _quarter_tokens(cls, value: str) -> str:
        try:
            value.format(n=1)
        except (KeyError, IndexError, ValueError) as exc:
            raise ValueError("use only {n} in the label") from exc
        return value


class WorkspaceCalendarResponse(BaseModel):
    """What GET /api/workspaces/{id}/calendar returns. `calendar` is always complete (the defaults fill what was not set)."""
    configured: bool
    calendar: CalendarSettings


def effective_calendar(stored: dict | None) -> WorkspaceCalendarResponse:
    """The workspace's calendar for a client. A stored value that no longer validates is treated as not configured."""
    if stored:
        try:
            return WorkspaceCalendarResponse(configured=True, calendar=CalendarSettings.model_validate(stored))
        except ValueError:
            pass
    return WorkspaceCalendarResponse(configured=False, calendar=CalendarSettings())
