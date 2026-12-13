"""SQLite storage for MacroDesk events.

One row per (event_key, scheduled time, source). Parsed numeric values sit next
to the raw strings the calendar published, so nothing is lost when a format
surprises the parser.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "macrodesk.db"

SCHEMA = """
create table if not exists events (
  id            integer primary key autoincrement,
  event_key     text    not null,
  title         text    not null,
  currency      text    not null default '',
  category      text    not null default '',
  impact        text    not null default '',
  scheduled_at  text    not null,
  actual_raw    text    not null default '',
  forecast_raw  text    not null default '',
  previous_raw  text    not null default '',
  actual        real,
  forecast      real,
  previous      real,
  unit          text    not null default '',
  source        text    not null default 'forexfactory',
  source_url    text    not null default '',
  first_seen_at text    not null,
  last_seen_at  text    not null,
  released_at   text,
  unique (event_key, scheduled_at, source)
);

create index if not exists events_when_idx on events (scheduled_at);
create index if not exists events_key_idx  on events (event_key, scheduled_at);

create table if not exists sync_log (
  id       integer primary key autoincrement,
  ran_at   text    not null,
  source   text    not null,
  fetched  integer not null default 0,
  inserted integer not null default 0,
  updated  integer not null default 0,
  error    text    not null default ''
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    target = str(path or os.environ.get("MACRODESK_DB") or DEFAULT_DB)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(target)
    con.row_factory = sqlite3.Row
    con.execute("pragma journal_mode=wal")
    con.executescript(SCHEMA)
    return con
