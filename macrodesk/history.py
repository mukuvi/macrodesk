"""Backfill release history from ForexFactory event pages.

The weekly XML only carries the current week. Each event page, however, renders
its whole history table server-side (Actual / Forecast / Previous), which is
exactly the data the surprise maths needs. This module parses those tables.
"""

from __future__ import annotations

import html
import re
import sqlite3
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import db, parse

BASE = "https://www.forexfactory.com"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) MacroDesk/0.1"

# (key, title, path, category, impact, release hour, minute) in America/New_York.
SPECS: list[dict] = [
    {"key": "USD.CPI_MOM", "title": "CPI m/m", "currency": "USD",
     "path": "/calendar/78-us-cpi-mm", "category": "CPI", "impact": "high",
     "hour": 8, "minute": 30},
    {"key": "USD.CORE_CPI_MOM", "title": "Core CPI m/m", "currency": "USD",
     "path": "/calendar/79-us-core-cpi-mm", "category": "CPI", "impact": "high",
     "hour": 8, "minute": 30},
    {"key": "USD.PPI_MOM", "title": "PPI m/m", "currency": "USD",
     "path": "/calendar/86-us-ppi-mm", "category": "PPI", "impact": "high",
     "hour": 8, "minute": 30},
    {"key": "USD.CORE_PPI_MOM", "title": "Core PPI m/m", "currency": "USD",
     "path": "/calendar/87-us-core-ppi-mm", "category": "PPI", "impact": "high",
     "hour": 8, "minute": 30},
    {"key": "USD.NFP", "title": "Non-Farm Employment Change", "currency": "USD",
     "path": "/calendar/66-us-non-farm-employment-change", "category": "EMPLOYMENT",
     "impact": "high", "hour": 8, "minute": 30},
    # The statement has no numeric history; the rate decision is the tradeable
    # surprise, so FOMC history is backfilled from the Fed Funds Rate page.
    {"key": "USD.FED_FUNDS", "title": "Federal Funds Rate", "currency": "USD",
     "path": "/calendar/1-us-federal-funds-rate", "category": "RATES", "impact": "high",
     "hour": 14, "minute": 0},
    {"key": "USD.RETAIL_SALES_MOM", "title": "Retail Sales m/m", "currency": "USD",
     "path": "/calendar/102-us-retail-sales-mm", "category": "CONSUMER", "impact": "high",
     "hour": 8, "minute": 30},
    {"key": "USD.CORE_RETAIL_SALES_MOM", "title": "Core Retail Sales m/m", "currency": "USD",
     "path": "/calendar/112-us-core-retail-sales-mm", "category": "CONSUMER", "impact": "high",
     "hour": 8, "minute": 30},
    {"key": "CAD.CPI_MOM", "title": "CPI m/m", "currency": "CAD",
     "path": "/calendar/80-ca-cpi-mm", "category": "CPI", "impact": "high",
     "hour": 8, "minute": 30},
    {"key": "CAD.MEDIAN_CPI_YOY", "title": "Median CPI y/y", "currency": "CAD",
     "path": "/calendar/659-ca-median-cpi-yy", "category": "CPI", "impact": "high",
     "hour": 8, "minute": 30},
    {"key": "CAD.TRIMMED_CPI_YOY", "title": "Trimmed CPI y/y", "currency": "CAD",
     "path": "/calendar/657-ca-trimmed-cpi-yy", "category": "CPI", "impact": "high",
     "hour": 8, "minute": 30},
    {"key": "GBP.UNEMPLOYMENT", "title": "Unemployment Rate", "currency": "GBP",
     "path": "/calendar/58-uk-unemployment-rate", "category": "EMPLOYMENT", "impact": "high",
     "hour": 2, "minute": 0},
    {"key": "GBP.CPI_YOY", "title": "CPI y/y", "currency": "GBP",
     "path": "/calendar/82-uk-cpi-yy", "category": "CPI", "impact": "high",
     "hour": 2, "minute": 0},
    {"key": "GBP.OFFICIAL_BANK_RATE", "title": "Official Bank Rate", "currency": "GBP",
     "path": "/calendar/15-uk-official-bank-rate", "category": "RATES", "impact": "high",
     "hour": 7, "minute": 0},
    {"key": "EUR.MAIN_REFINANCING_RATE", "title": "Main Refinancing Rate", "currency": "EUR",
     "path": "/calendar/12-ez-main-refinancing-rate", "category": "RATES", "impact": "high",
     "hour": 8, "minute": 15},
    {"key": "AUD.EMPLOYMENT_CHANGE", "title": "Employment Change", "currency": "AUD",
     "path": "/calendar/73-au-employment-change", "category": "EMPLOYMENT", "impact": "high",
     "hour": 19, "minute": 30},
    {"key": "AUD.UNEMPLOYMENT", "title": "Unemployment Rate", "currency": "AUD",
     "path": "/calendar/64-au-unemployment-rate", "category": "EMPLOYMENT", "impact": "high",
     "hour": 19, "minute": 30},
    {"key": "NZD.GDP_QOQ", "title": "GDP q/q", "currency": "NZD",
     "path": "/calendar/30-nz-gdp-qq", "category": "GROWTH", "impact": "high",
     "hour": 16, "minute": 45},
    {"key": "JPY.BOJ_POLICY_RATE", "title": "BOJ Policy Rate", "currency": "JPY",
     "path": "/calendar/641-jn-boj-policy-rate", "category": "RATES", "impact": "high",
     "hour": 22, "minute": 30},
]

MONTHS = {name: index for index, name in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), start=1)}

_ROW = re.compile(r"<tr>(.*?)</tr>", re.S)
_UPCOMING = re.compile(
    r'<a[^>]*calendar-event__release--upcoming[^>]*>(.*?)</a>', re.S
)
_UPCOMING_DATE = re.compile(
    r"([A-Z][a-z]{2}) (\d{1,2}) (\d{4})\s*,\s*(\d{1,2}):(\d{2})(am|pm)"
)
_UPCOMING_FORECAST = re.compile(
    r"Forecast\s+([-+]?\d+(?:\.\d+)?\s*[KMBT%]?)", re.I
)
_DATE = re.compile(
    r"calendarhistory__row--history.*?<a[^>]*>\s*([A-Z][a-z]{2} \d{1,2}, \d{4})\s*</a>",
    re.S,
)
_TAG = re.compile(r"<[^>]+>")


def fetch(path: str, timeout: float = 20.0) -> str:
    # Pin the page timezone to New York so the history table dates line up
    # with the spec hours in SPECS (ForexFactory otherwise uses the caller's
    # IP timezone, which shifts Asia/Pacific releases by a day).
    request = urllib.request.Request(
        BASE + path,
        headers={
            "User-Agent": USER_AGENT,
            "Cookie": "fftimezone=America/New_York",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    page = raw.decode("windows-1252", "replace")
    if "<title>Just a moment" in page or page.lstrip().startswith("<html><head><title>Just"):
        raise RuntimeError("ForexFactory returned a browser challenge; retry later")
    return page


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", _TAG.sub(" ", html.unescape(fragment))).strip()


def _cell(row: str, name: str) -> str:
    match = re.search(
        rf"calendarhistory__row--{name}[^>]*>(.*?)</td>", row, re.S
    )
    return _text(match.group(1)) if match else ""


def _parse_date(text: str) -> tuple[int, int, int] | None:
    parts = text.replace(",", "").split()
    if len(parts) != 3 or parts[0] not in MONTHS:
        return None
    try:
        return int(parts[2]), MONTHS[parts[0]], int(parts[1])
    except ValueError:
        return None


def parse_history(html: str) -> list[dict[str, str]]:
    """Return [{date, actual, forecast, previous}] newest first."""
    rows: list[dict[str, str]] = []
    for chunk in _ROW.findall(html):
        date_match = _DATE.search(chunk)
        if not date_match:
            continue
        actual = _cell(chunk, "actual")
        if not actual:
            continue
        rows.append(
            {
                "date": date_match.group(1),
                "actual": actual,
                "forecast": _cell(chunk, "forecast"),
                "previous": _cell(chunk, "previous"),
            }
        )
    return rows


def parse_upcoming(html: str) -> dict[str, str] | None:
    """The next scheduled occurrence and its consensus, when the page shows it."""
    block = _UPCOMING.search(html)
    if not block:
        return None
    text = _text(block.group(1))
    date_match = _UPCOMING_DATE.search(text)
    if not date_match:
        return None
    forecast_match = _UPCOMING_FORECAST.search(text)
    return {
        "month": date_match.group(1),
        "day": date_match.group(2),
        "year": date_match.group(3),
        "hour": date_match.group(4),
        "minute": date_match.group(5),
        "ampm": date_match.group(6),
        "forecast": forecast_match.group(1).strip() if forecast_match else "",
    }


def _upcoming_when(spec: dict, upcoming: dict[str, str]) -> str | None:
    hour = int(upcoming["hour"]) % 12
    if upcoming["ampm"].lower() == "pm":
        hour += 12
    try:
        local = datetime(
            int(upcoming["year"]), MONTHS[upcoming["month"]], int(upcoming["day"]),
            hour, int(upcoming["minute"]), tzinfo=ZoneInfo("America/New_York"),
        )
    except KeyError:
        return None
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _upsert_upcoming(con: sqlite3.Connection, spec: dict, upcoming: dict[str, str],
                     url: str, now: str) -> bool:
    scheduled = _upcoming_when(spec, upcoming)
    if scheduled is None:
        return False

    forecast_raw = upcoming.get("forecast", "")
    forecast, unit = parse.parse_number(forecast_raw) if forecast_raw else (None, "")
    existing = con.execute(
        "select id from events where event_key = ? and substr(scheduled_at, 1, 10) = ?"
        " limit 1",
        (spec["key"], scheduled[:10]),
    ).fetchone()
    if existing is not None:
        con.execute(
            "update events set forecast_raw = coalesce(nullif(?, ''), forecast_raw),"
            " forecast = coalesce(?, forecast), unit = coalesce(nullif(?, ''), unit),"
            " last_seen_at = ? where id = ?",
            (forecast_raw, forecast, unit, now, existing["id"]),
        )
        return False

    con.execute(
        """
        insert into events (
          event_key, title, currency, category, impact, scheduled_at,
          forecast_raw, forecast, unit, source, source_url,
          first_seen_at, last_seen_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ff-upcoming', ?, ?, ?)
        """,
        (
            spec["key"], spec["title"], spec.get("currency", "USD"), spec["category"], spec["impact"], scheduled,
            forecast_raw, forecast, unit, url, now, now,
        ),
    )
    return True


def _when(spec: dict, date_text: str) -> str | None:
    parsed = _parse_date(date_text)
    if parsed is None:
        return None
    year, month, day = parsed
    local = datetime(
        year, month, day, spec["hour"], spec["minute"],
        tzinfo=ZoneInfo("America/New_York"),
    )
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _upsert(con: sqlite3.Connection, spec: dict, row: dict, url: str, now: str) -> bool:
    scheduled = _when(spec, row["date"])
    if scheduled is None:
        return False

    actual, unit_actual = parse.parse_number(row["actual"])
    forecast, unit_forecast = parse.parse_number(row["forecast"])
    previous, unit_previous = parse.parse_number(row["previous"])
    if actual is None:
        return False
    unit = unit_actual or unit_forecast or unit_previous

    existing = con.execute(
        "select id from events where event_key = ? and substr(scheduled_at, 1, 10) = ?"
        " limit 1",
        (spec["key"], scheduled[:10]),
    ).fetchone()

    if existing is not None:
        con.execute(
            """
            update events set title = ?, category = ?, impact = ?,
              actual_raw = ?, forecast_raw = ?, previous_raw = ?,
              actual = ?, forecast = ?, previous = ?, unit = ?,
              source_url = ?, last_seen_at = ?, released_at = ?
            where id = ?
            """,
            (
                spec["title"], spec["category"], spec["impact"],
                row["actual"], row["forecast"], row["previous"],
                actual, forecast, previous, unit,
                url, now, scheduled, existing["id"],
            ),
        )
        return False

    con.execute(
        """
        insert into events (
          event_key, title, currency, category, impact, scheduled_at,
          actual_raw, forecast_raw, previous_raw, actual, forecast, previous,
          unit, source, source_url, first_seen_at, last_seen_at, released_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ff-history', ?, ?, ?, ?)
        """,
        (
            spec["key"], spec["title"], spec.get("currency", "USD"), spec["category"], spec["impact"], scheduled,
            row["actual"], row["forecast"], row["previous"], actual, forecast,
            previous, unit, url, now, now, scheduled,
        ),
    )
    return True


def backfill(con: sqlite3.Connection, only: set[str] | None = None) -> list[dict]:
    """Fetch and store history for the configured releases."""
    now = db.now_iso()
    summary: list[dict] = []
    for spec in SPECS:
        if only and spec["key"] not in only:
            continue
        url = BASE + spec["path"]
        try:
            html = fetch(spec["path"])
            rows = parse_history(html)
        except Exception as exc:  # noqa: BLE001 - one page must not stop the rest
            summary.append({"key": spec["key"], "rows": 0, "inserted": 0,
                            "updated": 0, "upcoming": 0, "error": str(exc)})
            continue

        inserted = updated = 0
        for row in rows:
            if _upsert(con, spec, row, url, now):
                inserted += 1
            else:
                updated += 1
        upcoming = parse_upcoming(html)
        added_upcoming = False
        if upcoming:
            added_upcoming = _upsert_upcoming(con, spec, upcoming, url, now)
        con.commit()
        summary.append({"key": spec["key"], "rows": len(rows),
                        "inserted": inserted, "updated": updated,
                        "upcoming": 1 if added_upcoming else 0, "error": ""})

    con.execute(
        "insert into sync_log (ran_at, source, fetched, inserted, updated)"
        " values (?, 'ff-history', ?, ?, ?)",
        (now, sum(item["rows"] for item in summary),
         sum(item["inserted"] for item in summary),
         sum(item["updated"] for item in summary)),
    )
    con.commit()
    # TradingView fills prints when ForexFactory blocks the history pages.
    try:
        from . import enrich

        enrich.fill_missing(con)
    except Exception:  # noqa: BLE001 - fallback must not break the backfill
        pass
    return summary
