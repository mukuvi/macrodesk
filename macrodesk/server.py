"""JSON API for the engine (the desktop UI lives in gui.py)."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import analysis, db, enrich, feed

WEB = Path(__file__).resolve().parent / "web" / "mobile.html"


def _month(raw: str) -> tuple[int, int]:
    try:
        year, month = raw.split("-")
        return int(year), int(month)
    except (ValueError, AttributeError):
        now = datetime.now(timezone.utc)
        return now.year, now.month


def _lan_ip() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()

ROUTES = [
    "/api/health",
    "/api/months",
    "/api/month?month=YYYY-MM&scope=past|upcoming|all",
    "/api/big4_month?month=YYYY-MM",
    "/api/events",
    "/api/events/{id}",
    "/api/history?key=...",
    "/api/playbook",
    "/api/big4",
    "/api/sync",
]


def _json_safe(value: object) -> object:
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _range(param) -> tuple[int, int | None, bool]:
    months = param("months", "")
    if months:
        try:
            span = max(1, int(float(months))) * 30
        except ValueError:
            span = 30
        scope = param("scope", "both").lower()
        if scope == "upcoming":
            return span, 0, False
        if scope == "past":
            return 0, span, True
        return span, span, True
    days = int(param("days", "14") or 14)
    include = param("released", "") in ("1", "true", "yes")
    return days, None, include


def _parse_impacts(raw: str) -> set[str] | None:
    text = (raw or "").strip().lower()
    if not text or text == "all":
        return None
    parts = {p.strip() for p in text.split(",") if p.strip()}
    return parts or None


class Handler(BaseHTTPRequestHandler):
    server_version = "MacroDesk/0.1"

    def log_message(self, fmt: str, *args: object) -> None:  # quieter server
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(_json_safe(payload), ensure_ascii=False).encode()
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, message: str, status: int = 400) -> None:
        self._json({"error": message}, status)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        def param(name: str, default: str = "") -> str:
            return (query.get(name) or [default])[0]

        try:
            if path in ("/", "/index.html"):
                if not WEB.exists():
                    return self._error("mobile page not found", 404)
                return self._send(200, WEB.read_bytes(), "text/html; charset=utf-8")

            if path == "/api/months":
                con = db.connect()
                try:
                    keys = analysis.months_available(con)
                finally:
                    con.close()
                months = [
                    {"key": key,
                     "label": datetime.strptime(key, "%Y-%m").strftime("%B %Y")}
                    for key in keys
                ]
                return self._json({"months": months})

            if path == "/api/month":
                year, month = _month(param("month"))
                scope = param("scope", "all").lower()
                if scope not in ("past", "upcoming", "all"):
                    scope = "all"
                impacts = _parse_impacts(param("impact", "all"))
                ccy = param("ccy") or None
                tz = param("tz", "Africa/Nairobi")
                con = db.connect()
                try:
                    cards = analysis.month_playbook(
                        con, year, month, tz, scope, impacts, ccy
                    )
                finally:
                    con.close()
                return self._json({
                    "month": f"{year}-{month:02d}",
                    "scope": scope,
                    "playbook": cards,
                    "count": len(cards),
                })

            if path == "/api/big4_month":
                year, month = _month(param("month"))
                tz = param("tz", "Africa/Nairobi")
                con = db.connect()
                try:
                    cards = analysis.big4_month(con, year, month, tz)
                finally:
                    con.close()
                return self._json({
                    "month": f"{year}-{month:02d}",
                    "big4": cards,
                })

            if path == "/api/health":
                con = db.connect()
                try:
                    events = con.execute("select count(*) c from events").fetchone()["c"]
                    resolved = con.execute(
                        "select count(*) c from events where actual is not null"
                    ).fetchone()["c"]
                    health = analysis.data_health(con)
                finally:
                    con.close()
                return self._json(
                    {
                        "ok": True,
                        "events": events,
                        "resolved": resolved,
                        "last_sync": health["last_sync"],
                        "health": health,
                    }
                )

            if path == "/api/sync":
                return self._sync()

            if path == "/api/events":
                days, lookback, include_released = _range(param)
                impacts = _parse_impacts(param("impact", "all"))
                ccy = param("ccy") or None
                tz = param("tz", "Africa/Nairobi")
                con = db.connect()
                try:
                    rows = analysis.window(con, days, impacts, ccy,
                                           include_released, lookback)
                    payload = [
                        {
                            **analysis._row_dict(row),
                            "scheduled_local": analysis._to_local(row["scheduled_at"], tz),
                        }
                        for row in rows
                    ]
                finally:
                    con.close()
                return self._json({"events": payload, "count": len(payload)})

            if path.startswith("/api/events/"):
                raw_id = path.rsplit("/", 1)[-1]
                if not raw_id.isdigit():
                    return self._error("event id must be a number", 400)
                tz = param("tz", "Africa/Nairobi")
                con = db.connect()
                try:
                    row = con.execute("select * from events where id = ?", (int(raw_id),)).fetchone()
                    if row is None:
                        return self._error("event not found", 404)
                    payload = analysis.playbook(con, row, tz)
                finally:
                    con.close()
                return self._json(payload)

            if path == "/api/history":
                key = param("key")
                if not key:
                    return self._error("key is required", 400)
                con = db.connect()
                try:
                    rows = analysis.resolved_rows(con, key)
                finally:
                    con.close()
                return self._json({"event_key": key, "rows": [analysis._row_dict(r) for r in rows]})

            if path == "/api/playbook":
                days, lookback, include_released = _range(param)
                impacts = _parse_impacts(param("impact", "all"))
                ccy = param("ccy") or None
                tz = param("tz", "Africa/Nairobi")
                con = db.connect()
                try:
                    cards = analysis.playbook_window(con, days, tz, impacts, ccy,
                                                     include_released, lookback)
                finally:
                    con.close()
                return self._json({"playbook": cards, "count": len(cards), "timezone": tz})

            if path == "/api/big4":
                days = int(param("days", "60") or 60)
                tz = param("tz", "Africa/Nairobi")
                con = db.connect()
                try:
                    cards = analysis.big4(con, days, tz)
                finally:
                    con.close()
                return self._json({"big4": cards, "timezone": tz})

            return self._error("not found", 404)
        except Exception as exc:  # noqa: BLE001 - surface the reason in the response
            return self._error(str(exc), 500)

    def _sync(self) -> None:
        con = db.connect()
        try:
            fetched, inserted, updated = feed.sync(con)
            try:
                filled = enrich.fill_missing(con)
            except Exception:  # noqa: BLE001 - calendar sync still succeeded
                filled = 0
            health = analysis.data_health(con)
        finally:
            con.close()
        self._json({
            "ok": True,
            "fetched": fetched,
            "inserted": inserted,
            "updated": updated,
            "filled": filled,
            "health": health,
        })

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/sync":
                return self._sync()
            return self._error("not found", 404)
        except Exception as exc:  # noqa: BLE001
            return self._error(str(exc), 500)


def _sync_loop(interval: int = 300) -> None:
    while True:
        try:
            con = db.connect()
            try:
                feed.sync(con)
                enrich.fill_missing(con)
            finally:
                con.close()
        except Exception:
            pass
        time.sleep(interval)


def serve(host: str = "127.0.0.1", port: int = 8099) -> None:
    # Keep data fresh: sync on start, then every 5 minutes.
    threading.Thread(target=_sync_loop, daemon=True).start()
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"MacroDesk listening on http://{host}:{port}")
    if host in ("0.0.0.0", "", "::"):
        print(f"  phone on the same Wi-Fi: http://{_lan_ip()}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
