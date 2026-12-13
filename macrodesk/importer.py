"""CSV import, used to seed history the weekly feed cannot provide."""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from . import db, parse


def _raw(value: object) -> str:
    return "" if value is None else str(value).strip()


def import_csv(con: sqlite3.Connection, path: str | Path) -> tuple[int, int]:
    """Upsert rows from a CSV keyed by (event_key, scheduled_at, source)."""
    source_path = Path(path)
    now = db.now_iso()
    inserted = updated = 0

    with source_path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            key = _raw(row.get("event_key"))
            scheduled = _raw(row.get("scheduled_at"))
            if not key or not scheduled:
                continue

            actual_raw = _raw(row.get("actual"))
            forecast_raw = _raw(row.get("forecast"))
            previous_raw = _raw(row.get("previous"))
            actual, unit_actual = parse.parse_number(actual_raw)
            forecast, unit_forecast = parse.parse_number(forecast_raw)
            previous, unit_previous = parse.parse_number(previous_raw)
            unit = _raw(row.get("unit")) or unit_actual or unit_forecast or unit_previous
            source = _raw(row.get("source")).lower() or "csv"
            title = _raw(row.get("title"))
            currency = _raw(row.get("currency")).upper()
            category = _raw(row.get("category"))
            impact = _raw(row.get("impact")).lower()
            source_url = _raw(row.get("source_url"))
            released = scheduled if actual is not None else None

            existing = con.execute(
                "select id from events where event_key = ? and scheduled_at = ? and source = ?",
                (key, scheduled, source),
            ).fetchone()

            if existing is None:
                con.execute(
                    """
                    insert into events (
                      event_key, title, currency, category, impact, scheduled_at,
                      actual_raw, forecast_raw, previous_raw, actual, forecast,
                      previous, unit, source, source_url, first_seen_at,
                      last_seen_at, released_at
                    ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        key, title, currency, category, impact, scheduled,
                        actual_raw, forecast_raw, previous_raw, actual, forecast,
                        previous, unit, source, source_url, now, now, released,
                    ),
                )
                inserted += 1
            else:
                con.execute(
                    """
                    update events set title = ?, currency = ?, category = ?,
                      impact = ?, actual_raw = ?, forecast_raw = ?, previous_raw = ?,
                      actual = ?, forecast = ?, previous = ?, unit = ?,
                      source_url = ?, last_seen_at = ?,
                      released_at = coalesce(?, released_at)
                    where id = ?
                    """,
                    (
                        title, currency, category, impact, actual_raw, forecast_raw,
                        previous_raw, actual, forecast, previous, unit, source_url,
                        now, released, existing["id"],
                    ),
                )
                updated += 1

    con.commit()
    return inserted, updated
