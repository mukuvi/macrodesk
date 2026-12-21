"""Command line entry point."""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

from . import analysis, db, enrich, feed, history, importer, parse, server


def _json(payload: object) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def cmd_sync(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        fetched, inserted, updated = feed.sync(con, args.url)
        filled = enrich.fill_missing(con)
    finally:
        con.close()
    print(f"fetched {fetched} events · inserted {inserted} · updated {updated}"
          f" · filled {filled} actuals")
    return 0


def cmd_enrich(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        filled = enrich.fill_missing(con, days_back=args.days)
    finally:
        con.close()
    print(f"filled {filled} missing actuals")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        inserted, updated = importer.import_csv(con, args.path)
    finally:
        con.close()
    print(f"imported {args.path} · inserted {inserted} · updated {updated}")
    return 0


def _table(rows: list[dict], tz: str) -> None:
    if not rows:
        print("no events in this window")
        return
    headers = ("WHEN", "CCY", "EVENT", "IMP", "CONSENSUS", "PREVIOUS", "KEY")
    widths = (26, 5, 34, 6, 11, 11, 28)
    line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(line)
    print("-" * len(line))
    for row in rows:
        cells = (
            analysis._to_local(row["scheduled_at"], tz),
            row["currency"] or "-",
            row["title"][:34],
            (row["impact"] or "-")[:6],
            parse.format_value(row["forecast"], row["unit"]),
            parse.format_value(row["previous"], row["unit"]),
            row["event_key"],
        )
        print("  ".join(str(c).ljust(w) for c, w in zip(cells, widths)))


def cmd_list(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        rows = analysis.window(
            con,
            args.days,
            {args.impact} if args.impact != "all" else None,
            args.ccy or None,
            args.released,
        )
        payload = [
            {**analysis._row_dict(row), "scheduled_local": analysis._to_local(row["scheduled_at"], args.tz)}
            for row in rows
        ]
    finally:
        con.close()
    if args.json:
        _json(payload)
    else:
        _table(payload, args.tz)
    return 0


def _print_card(card: dict) -> None:
    impact = (card["impact"] or "?").upper()
    state = "RELEASED" if card["state"] == "released" else "upcoming"
    print(f"{card['scheduled_local']}  [{impact:6}]  {card['title']}  ({card['event_key']})")
    print(f"  consensus {parse.format_value(card['forecast'], card['unit'])}"
          f" · previous {parse.format_value(card['previous'], card['unit'])}"
          f" · {state}")
    news = card.get("news") or {}
    if news.get("headline"):
        print(f"  news: {news['headline']}")
    for line in card["lines"]:
        print(f"  · {line}")
    if card["history"]:
        trail = "  ".join(
            f"{parse.format_value(h['actual'], card['unit'])}"
            f"({h['surprise']:+.1f})"
            for h in card["history"][-5:]
        )
        print(f"  history (actual/surprise): {trail}")
    if card["z"] is not None:
        print(f"  z-score {card['z']:+.2f} over {card['samples']} resolved surprises")
    proj = card.get("projection") or {}
    if proj.get("ready"):
        print(
            f"  projection {parse.format_value(proj['projected'], card['unit'])}"
            f" · median surprise {proj['median_surprise']:+.2f}"
            f" · soft {proj['p_soft']:.0%} / in-line {proj['p_inline']:.0%}"
            f" / hot {proj['p_hot']:.0%}"
        )
        print(f"  lean {proj['lean_text']} ({proj['confidence']} confidence, n={proj['samples']})")
        print(f"  call {proj.get('call', 'WAIT')}"
              f" (edge {proj.get('call_edge', 0):+.2f} · {proj.get('instrument', '')})")
    else:
        print(f"  projection {proj.get('note', '-')} · call {proj.get('call', 'WAIT')}")
    if news.get("summary"):
        print(f"  summary: {news['summary']}")
    print()


def cmd_event(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        if args.key.isdigit():
            row = con.execute("select * from events where id = ?", (int(args.key),)).fetchone()
        else:
            row = con.execute(
                "select * from events where event_key = ? order by scheduled_at desc limit 1",
                (args.key,),
            ).fetchone()
        if row is None:
            print(f"no event matching {args.key!r}", file=sys.stderr)
            return 1
        card = analysis.playbook(con, row, args.tz)
    finally:
        con.close()
    if args.json:
        _json(card)
    else:
        _print_card(card)
    return 0


def cmd_playbook(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        cards = analysis.playbook_window(
            con,
            args.days,
            args.tz,
            {args.impact} if args.impact != "all" else None,
            args.ccy or None,
        )
    finally:
        con.close()
    if args.json:
        _json(cards)
    else:
        for card in cards:
            _print_card(card)
    return 0


def cmd_news(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        cards = analysis.playbook_window(
            con,
            args.days,
            args.tz,
            {args.impact} if args.impact != "all" else None,
            args.ccy or None,
            include_released=True,
            lookback_days=args.days,
        )
    finally:
        con.close()
    cards = list(reversed(cards))  # newest first
    if args.limit:
        cards = cards[: args.limit]
    if args.json:
        payload = []
        for card in cards:
            payload.append({
                "event_key": card.get("event_key"),
                "title": card.get("title"),
                "scheduled_local": card.get("scheduled_local"),
                "state": card.get("state"),
                "news": card.get("news"),
            })
        _json(payload)
    else:
        if not cards:
            print("no news in this window")
            return 0
        for card in cards:
            news = card.get("news") or {}
            state = "RELEASED" if card.get("state") == "released" else "UPCOMING"
            print(f"[{state}] {news.get('headline', card.get('title', 'event'))}")
            if news.get("summary"):
                print(f"  {news['summary']}")
            if card.get("source_url"):
                print(f"  source: {card['source_url']}")
            print()
    return 0


def _csv_number(value: object, unit: str) -> str:
    return "" if value is None else parse.format_value(float(value), unit)


def cmd_export_csv(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        sql = (
            "select event_key, title, currency, category, impact, scheduled_at,"
            " actual, forecast, previous, unit, source, source_url"
            " from events"
        )
        if args.resolved:
            sql += " where actual is not null"
        sql += " order by scheduled_at"
        rows = list(con.execute(sql))
    finally:
        con.close()
    target = Path(args.path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "event_key", "title", "currency", "category", "impact",
            "scheduled_at", "actual", "forecast", "previous", "unit",
            "source", "source_url",
        ])
        for row in rows:
            writer.writerow([
                row["event_key"], row["title"], row["currency"], row["category"],
                row["impact"], row["scheduled_at"],
                _csv_number(row["actual"], row["unit"]),
                _csv_number(row["forecast"], row["unit"]),
                _csv_number(row["previous"], row["unit"]),
                row["unit"], row["source"], row["source_url"],
            ])
    print(f"wrote {len(rows)} rows to {target}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        keys = analysis.months_available(con)
        months = [
            {"key": key,
             "label": datetime.strptime(key, "%Y-%m").strftime("%B %Y")}
            for key in keys
        ]
        health = analysis.data_health(con)
        desk: dict[str, list] = {}
        events: dict[str, list] = {}
        for key in keys:
            year, month = (int(part) for part in key.split("-"))
            desk[key] = analysis.big4_month(con, year, month, args.tz)
            events[key] = analysis.month_playbook(
                con, year, month, args.tz, "all", None, None
            )
    finally:
        con.close()

    payload = {
        "generated_at": db.now_iso(),
        "timezone": args.tz,
        "health": health,
        "months": months,
        "desk": desk,
        "events": events,
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "data.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    shutil.copyfile(
        Path(__file__).resolve().parent / "web" / "mobile.html",
        out / "index.html",
    )
    headers = (
        "/data.json\n"
        "  Cache-Control: no-store\n"
        "\n"
        "/*\n"
        "  X-Content-Type-Options: nosniff\n"
        "  Referrer-Policy: strict-origin-when-cross-origin\n"
        "  X-Frame-Options: DENY\n"
        "  Permissions-Policy: geolocation=(), microphone=(), camera=()\n"
        "  Content-Security-Policy: default-src 'self'; style-src 'self' "
        "'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' "
        "data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
        "form-action 'none'\n"
    )
    (out / "_headers").write_text(headers, encoding="utf-8")
    (out / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    print(f"exported {len(keys)} months to {out}")
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    con = db.connect()
    try:
        health = analysis.data_health(con, args.stale)
    finally:
        con.close()
    if args.json:
        _json(health)
    else:
        print(f"{health['status']}: {health['detail']}")
        print(f"  last sync: {health['last_sync'] or 'never'}")
        print(f"  last print: {health['last_actual'] or 'never'} ({health['last_actual_event'] or '-'})")
        if health["sync_error"]:
            print(f"  error: {health['sync_error']}")
    return 0 if health["ok"] else 1


def cmd_serve(args: argparse.Namespace) -> int:
    server.serve(args.host, args.port)
    return 0


def cmd_backfill(args: argparse.Namespace) -> int:
    aliases = {
        "CPI": {"USD.CPI_MOM", "USD.CORE_CPI_MOM"},
        "PPI": {"USD.PPI_MOM", "USD.CORE_PPI_MOM"},
        "NFP": {"USD.NFP"},
        "FOMC": {"USD.FED_FUNDS"},
    }
    only = None
    if args.only:
        only = set()
        for part in args.only.split(","):
            token = part.strip().upper()
            if not token:
                continue
            only |= aliases.get(token, {token})
    con = db.connect()
    try:
        summary = history.backfill(con, only)
    finally:
        con.close()
    for item in summary:
        if item["error"]:
            print(f"{item['key']}: ERROR {item['error']}")
        else:
            upcoming = " · next release stored" if item.get("upcoming") else ""
            print(f"{item['key']}: {item['rows']} rows · {item['inserted']} new"
                  f" · {item['updated']} updated{upcoming}")
    return 0


def cmd_app(args: argparse.Namespace) -> int:
    from . import gui  # imported lazily so the CLI works without a display

    gui.run(args.tz)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="macrodesk", description="Macro event playbook")
    sub = parser.add_subparsers(dest="command", required=True)

    sync = sub.add_parser("sync", help="fetch the calendar and store it")
    sync.add_argument("--url", default=feed.DEFAULT_URL)
    sync.set_defaults(func=cmd_sync)

    imp = sub.add_parser("import-csv", help="import event rows from a CSV")
    imp.add_argument("path")
    imp.set_defaults(func=cmd_import)

    listing = sub.add_parser("list", help="list events in a window")
    listing.add_argument("--days", type=int, default=14)
    listing.add_argument("--impact", default="all", choices=("all", "high", "medium", "low"))
    listing.add_argument("--ccy", default="")
    listing.add_argument("--tz", default="Africa/Nairobi")
    listing.add_argument("--released", action="store_true")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(func=cmd_list)

    event = sub.add_parser("event", help="show one event, its history and rule")
    event.add_argument("key", help="event key (USD.CORE_PPI_MOM) or numeric id")
    event.add_argument("--tz", default="Africa/Nairobi")
    event.add_argument("--json", action="store_true")
    event.set_defaults(func=cmd_event)

    play = sub.add_parser("playbook", help="print the playbook for upcoming events")
    play.add_argument("--days", type=int, default=14)
    play.add_argument("--impact", default="all", choices=("all", "high", "medium", "low"))
    play.add_argument("--ccy", default="")
    play.add_argument("--tz", default="Africa/Nairobi")
    play.add_argument("--json", action="store_true")
    play.set_defaults(func=cmd_playbook)

    news = sub.add_parser("news", help="generate news briefs for recent/upcoming events")
    news.add_argument("--days", type=int, default=7)
    news.add_argument("--impact", default="high", choices=("all", "high", "medium", "low"))
    news.add_argument("--ccy", default="")
    news.add_argument("--tz", default="Africa/Nairobi")
    news.add_argument("--limit", type=int, default=10)
    news.add_argument("--json", action="store_true")
    news.set_defaults(func=cmd_news)

    health = sub.add_parser("health", help="check sync/data freshness")
    health.add_argument("--stale", type=int, default=180,
                        help="minutes after which a missing sync is stale")
    health.add_argument("--json", action="store_true")
    health.set_defaults(func=cmd_health)

    enrich_cmd = sub.add_parser("enrich", help="fill missing actuals from TradingView")
    enrich_cmd.add_argument("--days", type=int, default=30)
    enrich_cmd.set_defaults(func=cmd_enrich)

    srv = sub.add_parser("serve", help="run the JSON API (no UI)")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8099)
    srv.set_defaults(func=cmd_serve)

    exporter = sub.add_parser("export", help="build the static site")
    exporter.add_argument("--out", default="site")
    exporter.add_argument("--tz", default="Africa/Nairobi")
    exporter.set_defaults(func=cmd_export)

    export_csv = sub.add_parser("export-csv", help="dump events to CSV")
    export_csv.add_argument("path")
    export_csv.add_argument("--resolved", action="store_true",
                            help="only rows that already released")
    export_csv.set_defaults(func=cmd_export_csv)

    backfill = sub.add_parser("backfill", help="backfill history from event pages")
    backfill.add_argument("--only", default="", help="keys or families, e.g. CPI,PPI")
    backfill.set_defaults(func=cmd_backfill)

    desktop = sub.add_parser("app", help="open the Tkinter desktop app")
    desktop.add_argument("--tz", default="Africa/Nairobi")
    desktop.set_defaults(func=cmd_app)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
