"""ForexFactory calendar ingestion."""

from __future__ import annotations

import sqlite3
import urllib.request
import xml.etree.ElementTree as ET

from . import catalog, db, parse

DEFAULT_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"
USER_AGENT = "MacroDesk/0.1 (local research prototype)"


def fetch(url: str = DEFAULT_URL, timeout: float = 20.0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _text(event: ET.Element, tag: str) -> str:
    node = event.find(tag)
    if node is None or node.text is None:
        return ""
    return node.text.strip()


def parse_xml(raw: bytes) -> list[dict[str, str]]:
    """Parse the weekly XML into plain dictionaries (encoding per the header)."""
    root = ET.fromstring(raw)
    rows: list[dict[str, str]] = []
    for event in root.findall("event"):
        rows.append(
            {
                "title": _text(event, "title"),
                "country": _text(event, "country"),
                "date": _text(event, "date"),
                "time": _text(event, "time"),
                "impact": _text(event, "impact"),
                "forecast": _text(event, "forecast"),
                "previous": _text(event, "previous"),
                "actual": _text(event, "actual"),
                "url": _text(event, "url"),
            }
        )
    return rows


def _upsert(con: sqlite3.Connection, row: dict, now: str) -> bool:
    """Insert or update one parsed row. Returns True when a new row was added."""
    when = parse.parse_ff_time(row["date"], row["time"])
    if when is None:
        return False

    key, category = catalog.event_key(row["country"], row["title"])
    actual, unit_actual = parse.parse_number(row["actual"])
    forecast, unit_forecast = parse.parse_number(row["forecast"])
    previous, unit_previous = parse.parse_number(row["previous"])
    unit = unit_actual or unit_forecast or unit_previous

    scheduled = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    released = scheduled if actual is not None else None

    existing = con.execute(
        "select id, actual_raw, released_at from events"
        " where event_key = ? and scheduled_at = ? and source in ('forexfactory', 'ff-upcoming')",
        (key, scheduled),
    ).fetchone()

    if existing is None:
        con.execute(
            """
            insert into events (
              event_key, title, currency, category, impact, scheduled_at,
              actual_raw, forecast_raw, previous_raw, actual, forecast, previous,
              unit, source, source_url, first_seen_at, last_seen_at, released_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'forexfactory', ?, ?, ?, ?)
            """,
            (
                key,
                row["title"],
                (row["country"] or "").upper(),
                category,
                (row["impact"] or "").lower(),
                scheduled,
                row["actual"],
                row["forecast"],
                row["previous"],
                actual,
                forecast,
                previous,
                unit,
                row["url"],
                now,
                now,
                released,
            ),
        )
        return True

    # Keep a previously seen actual if this fetch predates the release.
    actual_raw = row["actual"] or existing["actual_raw"]
    if not row["actual"] and existing["actual_raw"]:
        actual, unit_actual = parse.parse_number(existing["actual_raw"])
        unit = unit_actual or unit

    con.execute(
        """
        update events set
          title = ?, impact = ?, forecast_raw = ?, previous_raw = ?,
          actual_raw = ?, actual = ?, forecast = ?, previous = ?,
          unit = ?, source_url = ?, last_seen_at = ?,
          released_at = coalesce(?, released_at)
        where id = ?
        """,
        (
            row["title"],
            (row["impact"] or "").lower(),
            row["forecast"],
            row["previous"],
            actual_raw,
            actual,
            forecast,
            previous,
            unit,
            row["url"],
            now,
            released,
            existing["id"],
        ),
    )
    return False


def sync(con: sqlite3.Connection, url: str = DEFAULT_URL) -> tuple[int, int, int]:
    """Fetch the calendar and store it. Returns (fetched, inserted, updated)."""
    now = db.now_iso()
    try:
        rows = parse_xml(fetch(url))
    except Exception as exc:  # noqa: BLE001 - log and re-raise after recording
        con.execute(
            "insert into sync_log (ran_at, source, error) values (?, 'forexfactory', ?)",
            (now, str(exc)),
        )
        con.commit()
        raise

    inserted = updated = 0
    for row in rows:
        if _upsert(con, row, now):
            inserted += 1
        else:
            updated += 1
    con.execute(
        "insert into sync_log (ran_at, source, fetched, inserted, updated)"
        " values (?, 'forexfactory', ?, ?, ?)",
        (now, len(rows), inserted, updated),
    )
    con.commit()
    return len(rows), inserted, updated
