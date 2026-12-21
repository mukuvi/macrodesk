"""Fill missing actuals from TradingView's public economic calendar.

ForexFactory's weekly feed carries the schedule and consensus but no actual
values, and its event pages are frequently blocked (HTTP 403) from CI runners.
TradingView's calendar endpoint is public and returns released prints, so it
is used as a best-effort fallback for past events whose actual is still empty.
Matching is deliberately strict: same currency, same release time (within two
hours) and an explicit title alias for the known naming differences.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import db, parse

ENDPOINT = "https://economic-calendar.tradingview.com/events"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) MacroDesk/0.1"
COUNTRIES = "US,EU,GB,JP,CA,AU,NZ,CH"
COUNTRY_CCY = {
    "US": "USD",
    "EU": "EUR",
    "GB": "GBP",
    "JP": "JPY",
    "CA": "CAD",
    "AU": "AUD",
    "NZ": "NZD",
    "CH": "CHF",
}

# ForexFactory title -> TradingView title when the two sites use different
# wording for the same release. Keys are normalized with _norm().
ALIASES = {
    "non farm employment change": "non farm payrolls",
    "federal funds rate": "interest rate",
    "official bank rate": "interest rate",
    "boj policy rate": "interest rate",
    "main refinancing rate": "ecb interest rate decision",
    "cpi mom": "inflation rate mom",
    "core cpi mom": "core inflation rate mom",
    "cpi yoy": "inflation rate yoy",
    "core cpi yoy": "core inflation rate yoy",
    "core retail sales mom": "retail sales ex autos mom",
    "median cpi yoy": "cpi median yoy",
    "trimmed cpi yoy": "cpi trimmed mean yoy",
    "gdp qoq": "gdp growth rate qoq",
    "gdp mom": "gdp mom",
}


def _norm(title: str) -> str:
    text = html.unescape(title or "").lower()
    text = text.replace("m/m", " mom ").replace("y/y", " yoy ").replace("q/q", " qoq ")
    text = text.replace("non-farm", "non farm").replace("nonfarm", "non farm")
    text = re.sub(r"[^a-z0-9%]+", " ", text)
    tokens = [token for token in text.split() if token not in ("s", "a", "sa", "nsa")]
    return " ".join(tokens)


def _aliases(title: str, event_key: str = "") -> set[str]:
    names = {_norm(title)}
    mapped = ALIASES.get(_norm(title))
    if mapped:
        names.add(mapped)
    # Some feed rows keep a generic title; the key still identifies the family.
    slug = (event_key.split(".", 1)[-1] if "." in event_key else event_key).lower()
    if slug in ("fed_funds", "fomc_rate"):
        names.add("interest rate")
    if slug == "boj_policy_rate":
        names.add("interest rate")
    return {name for name in names if name}


def _moment(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = html.unescape(str(value)).strip()
    if not text or text in ("-", "—"):
        return None
    number, _unit = parse.parse_number(text)
    return number


def fetch_events(start: datetime, end: datetime, timeout: float = 20.0) -> list[dict]:
    query = urllib.parse.urlencode({
        "from": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "to": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "countries": COUNTRIES,
    })
    request = urllib.request.Request(
        f"{ENDPOINT}?{query}",
        headers={
            "User-Agent": USER_AGENT,
            "Origin": "https://www.tradingview.com",
            "Referer": "https://www.tradingview.com/",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8", "replace"))
    result = payload.get("result") if isinstance(payload, dict) else None
    return result if isinstance(result, list) else []


def _tv_actuals(events: list[dict]) -> dict[tuple[str, str], list[tuple[datetime, dict]]]:
    index: dict[tuple[str, str], list[tuple[datetime, dict]]] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        currency = (event.get("currency") or "").upper()
        if not currency:
            currency = COUNTRY_CCY.get((event.get("country") or "").upper(), "")
        if not currency:
            continue
        when = _moment(event.get("date"))
        if when is None or _number(event.get("actual")) is None:
            continue
        title = _norm(event.get("title") or "")
        if not title:
            continue
        index.setdefault((currency, title), []).append((when, event))
    return index


def apply_events(con: sqlite3.Connection, events: list[dict], rows: list[sqlite3.Row] | None = None) -> int:
    """Update missing actuals on stored rows from a list of TradingView events."""
    if rows is None:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = list(con.execute(
            "select * from events where actual is null and scheduled_at < ?"
            " order by scheduled_at",
            (now,),
        ))
    if not rows or not events:
        return 0

    index = _tv_actuals(events)
    now = db.now_iso()
    updated = 0
    for row in rows:
        when = _moment(row["scheduled_at"])
        if when is None:
            continue
        currency = (row["currency"] or "").upper()
        matches: list[tuple[float, dict]] = []
        for name in _aliases(row["title"] or "", row["event_key"] or ""):
            for tv_when, event in index.get((currency, name), ()):
                delta = abs((tv_when - when).total_seconds())
                if delta <= 2 * 60 * 60:
                    matches.append((delta, event))
        if not matches:
            continue
        matches.sort(key=lambda item: item[0])
        event = matches[0][1]
        actual = _number(event.get("actual"))
        if actual is None:
            continue

        unit = row["unit"] or ""
        tv_unit = event.get("unit") or ""
        tv_scale = event.get("scale") or ""
        if not unit:
            unit = tv_unit or tv_scale
        released = event.get("date") or row["scheduled_at"]
        if isinstance(released, str):
            moment = _moment(released)
            released = (
                moment.strftime("%Y-%m-%dT%H:%M:%SZ")
                if moment is not None else row["scheduled_at"]
            )
        else:
            released = row["scheduled_at"]
        actual_raw = parse.format_value(actual, unit) if unit else str(actual)
        con.execute(
            """
            update events set actual = ?, actual_raw = ?, unit = ?,
              released_at = coalesce(released_at, ?), last_seen_at = ?
            where id = ? and actual is null
            """,
            (actual, actual_raw, unit, released, now, row["id"]),
        )
        if con.execute("select changes()").fetchone()[0]:
            updated += 1
    con.commit()
    return updated


def fill_missing(con: sqlite3.Connection, days_back: int = 30,
                 days_ahead: int = 1, timeout: float = 20.0) -> int:
    """Fetch recent TradingView events and fill missing actuals. Best effort."""
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=days_back)
    end = now + timedelta(days=days_ahead)

    rows = list(con.execute(
        "select * from events where actual is null and scheduled_at >= ?"
        " and scheduled_at < ? order by scheduled_at",
        (
            start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
    ))
    if not rows:
        return 0

    try:
        events = fetch_events(start, end, timeout=timeout)
    except Exception:  # noqa: BLE001 - fallback source must never break sync
        return 0
    return apply_events(con, events, rows)
