"""Tkinter desktop app: month desk, signals and history.

Run with `python3 -m macrodesk app`. The engine (SQLite + analysis) is shared
with the CLI, the JSON API and the mobile web view; this module is presentation.
"""

from __future__ import annotations

import threading
import time
import tkinter as tk
from datetime import datetime, timedelta, timezone
from tkinter import messagebox, ttk

from . import analysis, db, feed, history, parse

BG = "#0b0f14"
PANEL = "#111823"
SOFT_PANEL = "#0f1622"
LINE = "#1e2937"
TEXT = "#dbe4ef"
MUTED = "#7d8b9e"
GREEN = "#4ade80"
GRAY = "#94a3b8"
RED = "#f87171"
ACCENT = "#38bdf8"

SCOPES = [("past", "Past"), ("upcoming", "Upcoming"), ("all", "All")]
IMPACTS = {"High": {"high"}, "High + medium": {"high", "medium"}, "All": None}
CURRENCIES = ["All", "USD", "EUR", "GBP", "JPY", "CAD", "AUD", "NZD", "CHF"]

DIRECTION_COLOUR = {"dovish": GREEN, "hawkish": RED, "flat": GRAY}
CLASS_COLOUR = {"soft": GREEN, "hot": RED, "in-line": GRAY}

MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

SYNC_EVERY_MINUTES = 360
BACKFILL_EVERY_HOURS = 12
REFRESH_MS = 60_000


def _fmt(value: object, unit: str) -> str:
    return parse.format_value(None if value is None else float(value), unit)


def month_label(key: str) -> str:
    year, month = key.split("-")
    return f"{MONTH_NAMES[int(month) - 1]} {year}"


class App(tk.Tk):
    def __init__(self, tz: str = "Africa/Nairobi") -> None:
        super().__init__()
        self.tz = tz
        self.con = db.connect()
        self.cards: list[dict] = []
        self._cards_by_id: dict[int, dict] = {}
        self._big4_cards: dict[str, dict] = {}
        self._busy = False
        self._ticks = 0
        self._flash = ""
        self._flash_at = 0.0

        keys = analysis.months_available(self.con) or ["2026-12"]
        self._month_keys = keys
        self._years = sorted({key[:4] for key in keys})
        self._month_map: dict[str, dict[str, str]] = {}
        for key in keys:
            year, month = key.split("-")
            self._month_map.setdefault(year, {})[
                MONTH_NAMES[int(month) - 1]
            ] = key
        current = datetime.now(timezone.utc).strftime("%Y-%m")
        default_key = current if current in keys else keys[-1]
        default_year, default_month = default_key.split("-")

        self.title("MacroDesk - event playbook")
        self.geometry("1200x680+70+30")
        self.minsize(1000, 640)
        self.configure(bg=BG)
        self._set_icon()
        self.option_add("*TCombobox*Listbox.background", PANEL)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", "#1b2a3d")
        self.option_add("*TCombobox*Listbox.selectForeground", TEXT)

        self.year = tk.StringVar(value=default_year)
        self.month = tk.StringVar(value=MONTH_NAMES[int(default_month) - 1])
        self.scope = tk.StringVar(value="all")
        self.impact = tk.StringVar(value="High")
        self.ccy = tk.StringVar(value="All")

        self._styles()
        self._build()
        self.bind("<F5>", lambda _e: self.refresh())
        self.bind("<Control-s>", lambda _e: self.update())
        self.bind("<Control-q>", lambda _e: self.destroy())
        self.bind("<Control-Key-1>", self._show_calendar)
        self.bind("<Control-Key-2>", self._show_big4)
        self.refresh()
        self.tree.focus_set()
        self._startup_sync()
        self.after(REFRESH_MS, self._tick)

    def _set_icon(self) -> None:
        size = 64
        icon = tk.PhotoImage(width=size, height=size)
        icon.put(BG, to=(0, 0, size, size))

        def candle(cx: int, top: int, bottom: int,
                   body_top: int, body_bottom: int, colour: str) -> None:
            icon.put(colour, to=(cx - 1, top, cx + 2, bottom))
            icon.put(colour, to=(cx - 6, body_top, cx + 7, body_bottom))

        candle(20, 10, 50, 18, 40, GREEN)
        candle(43, 16, 58, 26, 48, RED)
        self.iconphoto(True, icon)
        self._icon = icon

    # ------------------------------------------------------------------ theme
    def _styles(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("Header.TLabel", background=BG, foreground=TEXT,
                        font=("DejaVu Sans", 18, "bold"))
        style.configure("Sub.TLabel", background=BG, foreground=MUTED,
                        font=("DejaVu Sans", 9))
        style.configure("Muted.TLabel", background=PANEL, foreground=MUTED,
                        font=("DejaVu Sans", 9))
        style.configure("Title.TLabel", background=PANEL, foreground=TEXT,
                        font=("DejaVu Sans", 14, "bold"))
        style.configure("Status.TLabel", background=PANEL, foreground=MUTED,
                        font=("DejaVu Sans", 9))
        style.configure("TButton", background=PANEL, foreground=TEXT,
                        bordercolor=LINE, focuscolor=PANEL, padding=(9, 5))
        style.map("TButton",
                  background=[("active", "#1b2a3d")],
                  foreground=[("disabled", MUTED)])
        style.configure("TCombobox", fieldbackground=PANEL, background=PANEL,
                        foreground=TEXT, arrowcolor=TEXT, bordercolor=LINE,
                        padding=(8, 4))
        style.map("TCombobox",
                  fieldbackground=[("readonly", PANEL)],
                  foreground=[("readonly", TEXT)],
                  selectbackground=[("readonly", PANEL)],
                  selectforeground=[("readonly", TEXT)])
        style.layout("Segment.TRadiobutton", [
            ("Radiobutton.padding", {
                "sticky": "nswe",
                "children": [("Radiobutton.label", {"sticky": "nswe"})],
            }),
        ])
        style.configure("Segment.TRadiobutton", background=BG, foreground=MUTED,
                        padding=(12, 5), font=("DejaVu Sans", 9, "bold"))
        style.map("Segment.TRadiobutton",
                  background=[("selected", PANEL)],
                  foreground=[("selected", TEXT)])
        style.configure("TNotebook", background=BG, borderwidth=0,
                        lightcolor=BG, darkcolor=BG, bordercolor=LINE,
                        tabmargins=(0, 4, 0, 0))
        style.configure("TNotebook.Tab", background=BG, foreground=MUTED,
                        lightcolor=BG, darkcolor=BG, bordercolor=LINE,
                        padding=(16, 7), font=("DejaVu Sans", 9, "bold"))
        style.map("TNotebook.Tab",
                  background=[("selected", PANEL)],
                  foreground=[("selected", TEXT)],
                  lightcolor=[("selected", PANEL)],
                  darkcolor=[("selected", PANEL)],
                  bordercolor=[("selected", LINE)])
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=TEXT, rowheight=27, borderwidth=0,
                        font=("DejaVu Sans", 10))
        style.configure("Treeview.Heading", background=BG, foreground=MUTED,
                        font=("DejaVu Sans", 9, "bold"), relief="flat")
        style.map("Treeview", background=[("selected", "#1b2a3d")],
                  foreground=[("selected", TEXT)])
        style.configure("Vertical.TScrollbar", background=PANEL, troughcolor=BG,
                        bordercolor=BG, arrowcolor=MUTED)

    # ------------------------------------------------------------------ layout
    def _show_calendar(self, _event: object = None) -> None:
        self.notebook.select(0)
        self.tree.focus_set()

    def _show_big4(self, _event: object = None) -> None:
        self.notebook.select(1)
        self.big4_tree.focus_set()

    def _set_scope(self, value: str) -> None:
        self.scope.set(value)
        self.notebook.select(0)
        self.refresh()

    def _build(self) -> None:
        self.grid_rowconfigure(2, weight=1)
        self.grid_columnconfigure(0, weight=1)

        header = ttk.Frame(self)
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 4))
        titles = ttk.Frame(header)
        titles.pack(side="left")
        ttk.Label(titles, text="MacroDesk", style="Header.TLabel").pack(anchor="w")
        ttk.Label(
            titles,
            text="CPI · PPI · NFP · FOMC by month: consensus, actual, call.",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(2, 0))

        actions = ttk.Frame(header)
        actions.pack(side="right")
        self.update_btn = ttk.Button(actions, text="Update", command=self.update)
        self.update_btn.pack(side="left", padx=3)

        filters = ttk.Frame(self)
        filters.grid(row=1, column=0, sticky="ew", padx=18, pady=(4, 2))
        ttk.Label(filters, text="Year", style="Sub.TLabel").pack(side="left", padx=(0, 4))
        self.year_box = ttk.Combobox(
            filters, textvariable=self.year, values=self._years,
            width=6, state="readonly",
        )
        self.year_box.pack(side="left", padx=(0, 10))
        self.year_box.bind("<<ComboboxSelected>>", lambda _e: self._on_year_change())

        ttk.Label(filters, text="Month", style="Sub.TLabel").pack(side="left", padx=(0, 6))
        self.month_box = ttk.Combobox(
            filters, textvariable=self.month,
            values=list(self._month_map.get(self.year.get(), {})),
            width=12, state="readonly",
        )
        self.month_box.pack(side="left", padx=(0, 14))
        self.month_box.bind("<<ComboboxSelected>>", lambda _e: self.refresh())

        for value, label in SCOPES:
            ttk.Radiobutton(
                filters, text=label, value=value, variable=self.scope,
                style="Segment.TRadiobutton",
                command=lambda v=value: self._set_scope(v),
            ).pack(side="left", padx=(0, 4))

        ttk.Combobox(filters, textvariable=self.impact, values=list(IMPACTS),
                     width=13, state="readonly").pack(side="left", padx=(14, 4))
        ttk.Combobox(filters, textvariable=self.ccy, values=CURRENCIES,
                     width=9, state="readonly").pack(side="left", padx=4)
        self.impact.trace_add("write", lambda *_: self.refresh())
        self.ccy.trace_add("write", lambda *_: self.refresh())

        status = ttk.Frame(self)
        status.grid(row=3, column=0, sticky="ew")
        self.status = ttk.Label(status, text="", style="Status.TLabel")
        self.status.pack(side="left", padx=18, pady=(0, 8))

        self.notebook = ttk.Notebook(self)
        self.notebook.grid(row=2, column=0, sticky="nsew", padx=18, pady=(4, 0))

        calendar = ttk.Frame(self.notebook)
        self.notebook.add(calendar, text="Calendar")
        self._build_calendar(calendar)

        big4 = ttk.Frame(self.notebook)
        self.notebook.add(big4, text="Big 4: CPI · PPI · NFP · FOMC")
        self._build_big4(big4)
        self.notebook.select(calendar)

    def _build_calendar(self, parent: ttk.Frame) -> None:
        body = ttk.Frame(parent)
        body.pack(fill="both", expand=True, pady=(6, 0))

        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=True)

        columns = ("when", "ccy", "event", "impact", "consensus", "actual", "call")
        self.tree = ttk.Treeview(left, columns=columns, show="headings",
                                 selectmode="browse")
        headings = {
            "when": ("When", 135, "w"),
            "ccy": ("CCY", 50, "w"),
            "event": ("Event", 250, "w"),
            "impact": ("Impact", 65, "w"),
            "consensus": ("Consensus", 85, "e"),
            "actual": ("Actual", 80, "e"),
            "call": ("Call", 95, "center"),
        }
        for name, (label, width, anchor) in headings.items():
            self.tree.heading(name, text=label)
            self.tree.column(name, width=width, anchor=anchor,
                             stretch=name == "event")
        self.tree.tag_configure("released", foreground=MUTED)
        self.tree.tag_configure("buy", foreground=GREEN)
        self.tree.tag_configure("sell", foreground=RED)
        self.tree.pack(side="left", fill="both", expand=True)

        scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        scroll.pack(side="left", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        self.detail = ttk.Frame(body, style="Panel.TFrame", width=390)
        self.detail.pack(side="right", fill="y", padx=(14, 0))
        self.detail.pack_propagate(False)

    def _build_big4(self, parent: ttk.Frame) -> None:
        self.big4_note = ttk.Label(
            parent,
            text=("Each month shows all four desks. Released prints show the "
                  "actual. Upcoming prints show the expected number when a "
                  "forecast exists, and the call from past releases. If the dollar "
                  "keeps missing forecasts, gold is a buy; if it keeps beating "
                  "them, gold is a sell; if it is a coin flip, no trade."),
            style="Sub.TLabel",
            wraplength=1080,
            justify="left",
        )
        self.big4_note.pack(side="bottom", anchor="w", fill="x", pady=(8, 6))

        body = ttk.Frame(parent)
        body.pack(fill="both", expand=True, pady=(6, 0))

        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=True)

        columns = ("family", "event", "when", "consensus", "actual", "call")
        self.big4_tree = ttk.Treeview(left, columns=columns, show="headings",
                                      selectmode="browse")
        headings = {
            "family": ("Desk", 55, "w"),
            "event": ("Release", 210, "w"),
            "when": ("When", 135, "w"),
            "consensus": ("Consensus", 85, "e"),
            "actual": ("Actual / Proj", 95, "e"),
            "call": ("Call", 100, "center"),
        }
        for name, (label, width, anchor) in headings.items():
            self.big4_tree.heading(name, text=label)
            self.big4_tree.column(name, width=width, anchor=anchor,
                                  stretch=name == "event")
        self.big4_tree.tag_configure("missing", foreground=MUTED)
        self.big4_tree.tag_configure("buy", foreground=GREEN)
        self.big4_tree.tag_configure("sell", foreground=RED)
        self.big4_tree.tag_configure("flat", foreground=MUTED)
        self.big4_tree.pack(side="left", fill="both", expand=True)

        scroll = ttk.Scrollbar(left, orient="vertical", command=self.big4_tree.yview)
        scroll.pack(side="left", fill="y")
        self.big4_tree.configure(yscrollcommand=scroll.set)
        self.big4_tree.bind("<<TreeviewSelect>>", self._on_big4_select)

        self.big4_detail = ttk.Frame(body, style="Panel.TFrame", width=380)
        self.big4_detail.pack(side="right", fill="y", padx=(14, 0))
        self.big4_detail.pack_propagate(False)

    # ------------------------------------------------------------------ data
    def _selected_month(self) -> tuple[int, int]:
        key = self._month_map.get(self.year.get(), {}).get(self.month.get())
        if not key:
            key = self._month_keys[-1]
        year, month = key.split("-")
        return int(year), int(month)

    def _on_year_change(self) -> None:
        year = self.year.get()
        months = self._month_map.get(year, {})
        self.month_box.configure(values=list(months))
        if months:
            self.month.set(list(months)[-1])
        self.refresh()

    def refresh(self) -> None:
        year, month = self._selected_month()
        impacts = IMPACTS.get(self.impact.get())
        currency = None if self.ccy.get() == "All" else self.ccy.get()
        try:
            self.cards = analysis.month_playbook(
                self.con, year, month, self.tz, self.scope.get(),
                impacts, currency,
            )
            big4 = analysis.big4_month(self.con, year, month, self.tz)
        except Exception as exc:  # noqa: BLE001 - keep the UI alive
            messagebox.showerror("MacroDesk", f"Could not load events:\n{exc}")
            return

        selected = self.tree.selection()
        scroll = self.tree.yview()[0] if self.tree.get_children() else 0.0

        self._cards_by_id = {card["id"]: card for card in self.cards}
        self.tree.delete(*self.tree.get_children())
        for card in self.cards:
            call = "" if card["state"] == "released" else (
                card.get("projection") or {}
            ).get("call", "")
            if call.startswith("BUY"):
                tag = "buy"
            elif call.startswith("SELL"):
                tag = "sell"
            elif card["state"] == "released":
                tag = "released"
            else:
                tag = ""
            self.tree.insert(
                "", "end", iid=str(card["id"]),
                values=(
                    self._when(card),
                    card["currency"] or "-",
                    card["title"],
                    (card["impact"] or "-").upper(),
                    _fmt(card["forecast"], card["unit"]),
                    _fmt(card["actual"], card["unit"]),
                    call,
                ),
                tags=(tag,) if tag else (),
            )

        if not self.cards:
            label = {"past": "past", "upcoming": "upcoming", "all": ""}[self.scope.get()]
            message = (f"No {label + ' ' if label else ''}events in "
                       f"{self.month.get()}.")
            self.tree.insert("", "end", iid="__empty__",
                             values=("", "", message, "", "", "", ""),
                             tags=("released",))

        self._render_big4(big4)

        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])
            self.tree.yview_moveto(scroll)
            card = self._cards_by_id.get(int(selected[0]))
            if card:
                self._render_detail(card)
        else:
            self._clear_detail()

        last = self.con.execute(
            "select ran_at from sync_log order by id desc limit 1"
        ).fetchone()
        synced = f"last sync {last['ran_at']}" if last else "never synced"
        default = (f"{len(self.cards)} events · {self.month.get()} · "
                   f"{self.month.get()} {self.year.get()} · "
                 f"{dict(SCOPES)[self.scope.get()]} · {self.tz} · {synced}"
                   f" · auto-refresh 60s")
        if self._flash and (time.monotonic() - self._flash_at) < 60:
            self.status.configure(text=self._flash)
        else:
            self.status.configure(text=default)

    def _when(self, card: dict) -> str:
        when = card.get("scheduled_local", card["scheduled_at"])
        zone = self.tz.split("/")[-1]
        if when.endswith(" " + zone):
            when = when[: -(len(zone) + 1)]
        return when

    # ------------------------------------------------------------------ update
    def _tick(self) -> None:
        self._ticks += 1
        self.refresh()
        if self._ticks % 15 == 0:
            self._startup_sync()
        self.after(REFRESH_MS, self._tick)

    def _startup_sync(self) -> None:
        if self._busy:
            return
        self._busy = True
        threading.Thread(target=self._auto_worker, daemon=True).start()

    def _auto_worker(self) -> None:
        try:
            con = db.connect()
            try:
                now = datetime.now(timezone.utc)

                def stale(source: str, minutes: int) -> bool:
                    row = con.execute(
                        "select ran_at from sync_log where source = ?"
                        " order by id desc limit 1", (source,)
                    ).fetchone()
                    if not row:
                        return True
                    try:
                        last = datetime.strptime(
                            row["ran_at"], "%Y-%m-%dT%H:%M:%SZ"
                        ).replace(tzinfo=timezone.utc)
                    except ValueError:
                        return True
                    return (now - last) > timedelta(minutes=minutes)

                if stale("forexfactory", SYNC_EVERY_MINUTES):
                    try:
                        feed.sync(con)
                    except Exception:
                        pass
                if stale("ff-history", BACKFILL_EVERY_HOURS * 60):
                    try:
                        history.backfill(con)
                    except Exception:
                        pass
            finally:
                con.close()
        except Exception:
            pass
        finally:
            self.after(0, self._auto_done)

    def _auto_done(self) -> None:
        self._busy = False
        self.refresh()

    def _set_flash(self, message: str) -> None:
        self._flash = message
        self._flash_at = time.monotonic()
        self.status.configure(text=message)

    def update(self) -> None:
        if self._busy:
            self._set_flash("already updating, wait a moment")
            return
        self._busy = True
        self.update_btn.configure(state="disabled", text="Updating…")
        threading.Thread(target=self._update_worker, daemon=True).start()

    @staticmethod
    def _short_error(exc: Exception) -> str:
        text = str(exc)
        if "429" in text:
            return "rate limit"
        if "403" in text:
            return "blocked"
        if "timed out" in text.lower():
            return "timeout"
        return text[:60]

    def _update_worker(self) -> None:
        notes: list[str] = []
        con = db.connect()
        try:
            try:
                _, inserted, updated = feed.sync(con)
                notes.append(f"calendar {inserted} new")
            except Exception as exc:  # noqa: BLE001 - one source must not stop the other
                notes.append(f"calendar skipped ({self._short_error(exc)})")
            try:
                summary = history.backfill(con)
                new = sum(item["inserted"] for item in summary)
                blocked = sum(1 for item in summary if item["error"])
                if summary and blocked == len(summary):
                    notes.append("history skipped (blocked)")
                else:
                    notes.append(f"history {new} new")
            except Exception as exc:  # noqa: BLE001
                notes.append(f"history skipped ({self._short_error(exc)})")
        finally:
            con.close()
        self.after(0, lambda: self._updated(" · ".join(notes)))

    def _updated(self, message: str) -> None:
        self._busy = False
        self.update_btn.configure(state="normal", text="Update")
        self._set_flash(message)
        self.refresh()

    # ------------------------------------------------------------------ detail
    def _on_select(self, _event: object) -> None:
        selection = self.tree.selection()
        if not selection or selection[0] == "__empty__":
            return
        card = self._cards_by_id.get(int(selection[0]))
        if card:
            self._render_detail(card)

    def _clear_detail(self) -> None:
        for child in self.detail.winfo_children():
            child.destroy()
        ttk.Label(
            self.detail,
            text="Select an event to see its playbook.",
            style="Muted.TLabel",
        ).pack(anchor="w", padx=16, pady=16)

    def _render_detail(self, card: dict) -> None:
        self._clear_detail()
        pad = {"padx": 16}

        ttk.Label(self.detail, text=card["scheduled_local"], style="Muted.TLabel").pack(
            anchor="w", pady=(16, 0), **pad
        )
        ttk.Label(self.detail, text=card["title"], style="Title.TLabel").pack(
            anchor="w", pady=(2, 0), **pad
        )
        meta = (
            f"{card['currency']} · {card['event_key']}\n"
            f"consensus {_fmt(card['forecast'], card['unit'])} · "
            f"previous {_fmt(card['previous'], card['unit'])}"
        )
        if card["state"] == "released":
            meta += (f"\nactual {_fmt(card['actual'], card['unit'])} · "
                     f"{card['classification']} surprise")
        ttk.Label(self.detail, text=meta, style="Muted.TLabel", justify="left").pack(
            anchor="w", pady=(4, 10), **pad
        )

        directions = (
            [card.get("direction")]
            if card["state"] == "released"
            else [card.get("direction_below"), "flat", card.get("direction_above")]
        )
        for index, line in enumerate(card["lines"]):
            direction = (directions[index] if index < len(directions) else None) or "flat"
            row = tk.Frame(self.detail, bg=SOFT_PANEL, highlightthickness=1,
                           highlightbackground=LINE)
            row.pack(fill="x", pady=2, **pad)
            tk.Label(
                row, text=line, bg=SOFT_PANEL,
                fg=DIRECTION_COLOUR.get(direction, GRAY),
                font=("DejaVu Sans Mono", 9), anchor="w", justify="left",
                wraplength=330, padx=8, pady=6,
            ).pack(fill="x")

        if card["state"] != "released":
            self._render_projection(card, pad)
        else:
            z = card.get("z")
            text = (
                f"z-score {z:+.2f} over {card['samples']} resolved surprises"
                if z is not None
                else f"z withheld ({card['samples']} resolved surprises; needs 5)"
            )
            ttk.Label(self.detail, text=text, style="Muted.TLabel",
                      wraplength=350, justify="left").pack(
                anchor="w", pady=(10, 0), **pad
            )

    def _render_projection(self, card: dict, pad: dict) -> None:
        proj = card.get("projection") or {}
        ttk.Label(self.detail, text="projection", style="Muted.TLabel").pack(
            anchor="w", pady=(12, 2), **pad
        )
        call = proj.get("call", "NO TRADE")
        if call.startswith("BUY"):
            call_colour = GREEN
        elif call.startswith("SELL"):
            call_colour = RED
        else:
            call_colour = GRAY
        tk.Label(
            self.detail, text=call, bg=PANEL, fg=call_colour,
            font=("DejaVu Sans", 15, "bold"), anchor="w",
        ).pack(anchor="w", **pad)

        if proj.get("ready"):
            printed = ("expected print " + _fmt(proj["projected"], card["unit"])
                       if proj.get("projected") is not None else "no forecast yet")
            tk.Label(
                self.detail,
                text=printed,
                bg=PANEL, fg=TEXT, font=("DejaVu Sans", 10, "bold"),
                anchor="w", justify="left",
            ).pack(anchor="w", **pad)
            tk.Label(
                self.detail,
                text=proj.get("call_reason", ""), bg=PANEL, fg=MUTED,
                font=("DejaVu Sans", 9), wraplength=350, justify="left",
                anchor="w",
            ).pack(anchor="w", pady=(4, 0), **pad)
            tk.Label(
                self.detail,
                text=f"Based on {proj['samples']} past releases.",
                bg=PANEL, fg=MUTED, font=("DejaVu Sans", 8), anchor="w",
            ).pack(anchor="w", pady=(4, 0), **pad)
        else:
            note = proj.get("note", "collecting history")
            if card.get("history_median") is not None:
                note += f" · history median {card['history_median']:+.2f}"
            tk.Label(
                self.detail, text=note, bg=PANEL, fg=MUTED,
                font=("DejaVu Sans", 9), anchor="w", wraplength=340,
                justify="left",
            ).pack(anchor="w", **pad)

    # ------------------------------------------------------------------ big 4
    def _on_big4_select(self, _event: object) -> None:
        selection = self.big4_tree.selection()
        if not selection:
            return
        card = self._big4_cards.get(selection[0])
        if card:
            self._render_big4_detail(card)

    def _clear_big4_detail(self) -> None:
        for child in self.big4_detail.winfo_children():
            child.destroy()
        ttk.Label(
            self.big4_detail,
            text="Select a desk to see the month.",
            style="Muted.TLabel",
        ).pack(anchor="w", padx=16, pady=16)

    def _render_big4(self, cards: list[dict]) -> None:
        selected = self.big4_tree.selection()
        self._big4_cards = {card["family"]: card for card in cards}
        self.big4_tree.delete(*self.big4_tree.get_children())

        for card in cards:
            family = card.get("family", "?")
            if card.get("missing"):
                self.big4_tree.insert(
                    "", "end", iid=family,
                    values=(family, f"no {family} release", "-", "-", "-", "-"),
                    tags=("missing",),
                )
                continue

            proj = card.get("projection") or {}
            if card["state"] == "released":
                value = _fmt(card["actual"], card["unit"])
                call = "DONE"
                tag = "flat"
            else:
                value = _fmt(proj.get("projected"), card["unit"]) if proj.get("ready") else "-"
                call = proj.get("call", "NO TRADE")
                tag = "buy" if call.startswith("BUY") else (
                    "sell" if call.startswith("SELL") else "flat"
                )

            self.big4_tree.insert(
                "", "end", iid=family,
                values=(
                    family, card["title"], self._when(card),
                    _fmt(card["forecast"], card["unit"]),
                    value, call,
                ),
                tags=(tag,),
            )

        if selected and self.big4_tree.exists(selected[0]):
            self.big4_tree.selection_set(selected[0])
            self._render_big4_detail(self._big4_cards[selected[0]])
        else:
            self._clear_big4_detail()

    def _render_big4_detail(self, card: dict) -> None:
        self._clear_big4_detail()
        pad = {"padx": 16}
        family = card.get("family", "?")
        ttk.Label(self.big4_detail, text=f"{family} desk", style="Muted.TLabel").pack(
            anchor="w", pady=(16, 0), **pad
        )
        if card.get("missing"):
            ttk.Label(self.big4_detail, text=f"No {family} in {self.month.get()}",
                      style="Title.TLabel").pack(anchor="w", pady=(2, 0), **pad)
            ttk.Label(
                self.big4_detail,
                text="This desk did not meet or release in the selected month.",
                style="Muted.TLabel", wraplength=340, justify="left",
            ).pack(anchor="w", pady=(6, 0), **pad)
            return

        ttk.Label(self.big4_detail, text=card["title"], style="Title.TLabel").pack(
            anchor="w", pady=(2, 0), **pad
        )
        meta = (f"{self._when(card)} · consensus "
                f"{_fmt(card['forecast'], card['unit'])}")
        if card["state"] == "released":
            meta += (f"\nactual {_fmt(card['actual'], card['unit'])} · "
                     f"{card['classification']} surprise")
        ttk.Label(self.big4_detail, text=meta, style="Muted.TLabel",
                  justify="left").pack(anchor="w", pady=(2, 8), **pad)

        proj = card.get("projection") or {}
        if card["state"] == "released":
            call = "DONE"
            colour = GRAY
        else:
            call = proj.get("call", "WAIT")
            colour = GREEN if call.startswith("BUY") else (
                RED if call.startswith("SELL") else GRAY
            )
        tk.Label(
            self.big4_detail, text=call, bg=PANEL, fg=colour,
            font=("DejaVu Sans", 15, "bold"), anchor="w",
        ).pack(anchor="w", **pad)

        if card["state"] != "released" and proj.get("ready"):
            printed = ("expected print " + _fmt(proj["projected"], card["unit"])
                       if proj.get("projected") is not None else "no forecast yet")
            tk.Label(
                self.big4_detail,
                text=printed,
                bg=PANEL, fg=TEXT, font=("DejaVu Sans", 10, "bold"),
                anchor="w", justify="left", wraplength=340,
            ).pack(anchor="w", pady=(4, 0), **pad)
            tk.Label(
                self.big4_detail, text=proj.get("call_reason", ""), bg=PANEL,
                fg=MUTED, font=("DejaVu Sans", 9), wraplength=340,
                justify="left", anchor="w",
            ).pack(anchor="w", pady=(2, 0), **pad)
            tk.Label(
                self.big4_detail,
                text=f"Based on {proj['samples']} past releases.",
                bg=PANEL, fg=MUTED, font=("DejaVu Sans", 8),
                anchor="w",
            ).pack(anchor="w", pady=(2, 0), **pad)
        elif card["state"] != "released":
            note = proj.get("note", "collecting history")
            tk.Label(
                self.big4_detail, text=note, bg=PANEL, fg=MUTED,
                font=("DejaVu Sans", 9), anchor="w", wraplength=340,
                justify="left",
            ).pack(anchor="w", pady=(4, 0), **pad)
        else:
            tk.Label(
                self.big4_detail,
                text=card["lines"][0] if card["lines"] else "",
                bg=PANEL, fg=TEXT, font=("DejaVu Sans Mono", 9),
                anchor="w", justify="left", wraplength=340,
            ).pack(anchor="w", pady=(4, 0), **pad)

        ttk.Label(self.big4_detail, text="previous releases",
                  style="Muted.TLabel").pack(anchor="w", pady=(12, 4), **pad)

        history_rows = list(reversed(card.get("history") or []))
        if not history_rows:
            tk.Label(
                self.big4_detail, text="No earlier releases stored.", bg=PANEL,
                fg=MUTED, font=("DejaVu Sans", 9), anchor="w",
            ).pack(anchor="w", **pad)
            return

        table = tk.Frame(self.big4_detail, bg=PANEL)
        table.pack(fill="x", **pad)
        table.grid_columnconfigure(0, weight=1)
        headers = ("Date", "Actual", "Forecast", "Previous")
        for col, title in enumerate(headers):
            tk.Label(
                table, text=title, bg=PANEL, fg=MUTED,
                font=("DejaVu Sans", 8, "bold"), width=15 if col == 0 else 8,
                anchor="w" if col == 0 else "e",
            ).grid(row=0, column=col, sticky="ew", pady=(0, 2))

        for index, item in enumerate(history_rows, start=1):
            when = item["when"][:10]
            try:
                when = datetime.strptime(when, "%Y-%m-%d").strftime("%b %d, %Y")
            except ValueError:
                pass
            values = (
                when,
                _fmt(item["actual"], card["unit"]),
                _fmt(item["forecast"], card["unit"]),
                _fmt(item.get("previous"), card["unit"]),
            )
            for col, value in enumerate(values):
                tk.Label(
                    table, text=value, bg=SOFT_PANEL, fg=MUTED if col == 0 else TEXT,
                    font=("DejaVu Sans Mono" if col else "DejaVu Sans", 8),
                    width=15 if col == 0 else 8,
                    anchor="w" if col == 0 else "e",
                ).grid(row=index, column=col, sticky="ew", pady=1)


def run(tz: str = "Africa/Nairobi") -> None:
    app = App(tz)
    app.mainloop()
