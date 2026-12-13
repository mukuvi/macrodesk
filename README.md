# MacroDesk

A standalone fundamental-analysis lab for high-impact macro releases (CPI,
Core CPI, PPI, Core PPI, NFP, unemployment, FOMC, GDP, retail sales, PCE).

It is deliberately **not** inside Winger yet: the point is to prove the data
model, the surprise maths and the playbook output before any of it is ported
into `apps/api`.

## What it does

1. **Ingests** the ForexFactory weekly calendar (the same feed Winger already
   uses) into a structured table instead of stuffing everything into a text
   summary.
2. **Normalises** each event into a stable key (`USD.CORE_PPI_MOM`) with a
   category, impact, unit and currency.
3. **Computes the surprise** (`actual - forecast`) and a z-score against the
   event's own history.
4. **Emits a playbook**: the consensus, the print levels that mean soft /
   in-line / hot, the resulting USD / gold stance, and a statistical
   **projection** (consensus shifted by the median past surprise, with
   empirical probabilities).
5. **Dedicated Big 4 tab** for CPI, PPI, NFP and FOMC.
6. **Opens a Tkinter desktop app** (no browser) and, separately, a JSON API so
   the engine can be called by another service.

## What it does not do

- It cannot predict the print. Nothing can. It tells you what the consensus is,
  what counts as a surprise, and how the event behaved historically.
- It does not place trades and has no broker connection.
- It does not log price reactions yet. That is the next layer (see Roadmap).

## Stack

| Layer | Choice | Why |
| --- | --- | --- |
| Language | Python 3.11+ | fastest iteration for parsing + statistics |
| Storage | SQLite (stdlib) | zero setup, one file, easy to inspect |
| HTTP | `http.server` (stdlib) | no framework to install for a prototype |
| Frontend | Tkinter (stdlib) | native window, no browser, no node_modules |
| Tests | `unittest` (stdlib) | runs anywhere |

**No third-party dependencies.** `pip install` is not needed. Everything used
ships with Python.

## Run it

```bash
cd /home/mukuvi/Github/Personal/macrodesk

# 1. load the last five Core PPI prints (seed data)
python3 -m macrodesk import-csv data/seed_core_ppi.csv

# 2. pull this week's calendar
python3 -m macrodesk sync

# 3. backfill history + the next release from the event pages
python3 -m macrodesk backfill

# 4. see the upcoming playbook in Nairobi time
python3 -m macrodesk playbook --days 14

# 5. desktop app (auto-syncs, auto-backfills, refreshes every 60s)
python3 -m macrodesk app

# 6. mobile / browser view (responsive page + JSON API)
python3 -m macrodesk serve --port 8099
# open http://<this-machine-lan-ip>:8099 on the phone

# 7. build the static site for hosting
python3 -m macrodesk export --out site
```

The app filters by **calendar month** (January 2026, December 2026, ...) and by
**Past / Upcoming / All**, so a monthly release is never lost between 7-day
windows. Each month shows all four desks (CPI, PPI, NFP, FOMC); a desk that did
not release that month is labelled instead of hidden. It refreshes every 60
seconds, syncs the calendar every 30 minutes and backfills history every 12
hours on its own.

Tkinter is desktop-only. For phones, `serve` exposes the same engine as a
responsive web page on the local network: one column on a phone, two on a
tablet, four Big 4 cards on a wide screen. Nothing is installed on the phone.

Other commands:

```bash
python3 -m macrodesk list --days 7 --impact high
python3 -m macrodesk event USD.CORE_PPI_MOM
python3 -m macrodesk backfill --only CPI,PPI
python3 -m macrodesk sync --url <calendar.xml>
python3 -m unittest discover -s tests -v
```

## Hosting (free): Cloudflare Pages

`python -m macrodesk export --out site` writes `index.html`, `data.json`,
`_headers` and `robots.txt`. The page tries `data.json` first and falls back to
the live API, so the same file works on Pages and on `serve`.

`data/history.csv` is committed so a runner always has the four desks, even if
ForexFactory challenges a datacenter IP. The workflow refreshes the weekly
calendar, tries the event pages, rebuilds and deploys every 3 hours.

One-time setup:

1. Push this folder to a GitHub repository.
2. Cloudflare dashboard -> Workers & Pages -> Create -> Pages -> Direct Upload,
   project name `macrodesk`.
3. Create an API token with `Cloudflare Pages: Edit`, and note the account ID.
4. In the GitHub repo, add Actions secrets `CLOUDFLARE_API_TOKEN` and
   `CLOUDFLARE_ACCOUNT_ID`.
5. Run the `deploy` workflow once.

Free URL: `https://macrodesk.pages.dev`.

### mukuvi.tech/macrodesk

`mukuvi.tech` is a Vercel project. The rewrite is already added to
`client/vercel.json`:

```json
{ "source": "/macrodesk", "destination": "https://macrodesk.pages.dev/" },
{ "source": "/macrodesk/:path*", "destination": "https://macrodesk.pages.dev/:path*" }
```

Commit and deploy the mukuvi repository once. After that, MacroDesk updates
flow through Pages, so the Vercel app never needs another deploy for it.

After this one-time setup, no code is needed: the GitHub Action is what keeps
the page fresh.

## JSON API (headless)

The desktop app talks to SQLite directly; the API exists for scripts and for the
next round of price-reaction logging.

| Route | Purpose |
| --- | --- |
| `GET /` | responsive mobile page |
| `GET /api/months` | months that have data |
| `GET /api/month?month=2026-12&scope=all` | one month, past / upcoming / all |
| `GET /api/big4_month?month=2026-12` | the four desks for that month |
| `GET /api/health` | liveness + row counts |
| `GET /api/events?months=1&scope=both` | events by month |
| `GET /api/events/{id}` | one event with history |
| `GET /api/history?key=USD.CORE_PPI_MOM` | release history |
| `GET /api/playbook?days=14` | playbook cards for upcoming events |

## Data model

`events` holds one row per (event_key, scheduled time, source):

```
event_key      'USD.CORE_PPI_MOM'
title          'Core PPI m/m'
currency       'USD'
category       'PPI'
impact         'high'
scheduled_at   ISO-8601 UTC
actual/forecast/previous   numeric (parsed) + _raw (as published)
unit           '%', 'K', 'M', 'B', or ''
source         'forexfactory' | 'seed'
released_at    set once an actual exists
```

The raw columns matter: parsing must never lose what the agency said.

## Surprise maths

- `surprise = actual - forecast` in the event's own unit.
- A "meaningful" surprise is one reporting tick: `0.1` for percentages,
  `5` for thousands, `1` for billions. That is why Core PPI at 0.2% consensus
  gives `soft ≤ 0.1%`, `in-line 0.2%`, `hot ≥ 0.3%`.
- `z` is only reported once the event has at least five resolved surprises,
  because a z-score on two observations is theatre.

## The Big 4 view

Both the desktop app and the mobile page show the four releases the desk
trades for the selected month: **CPI, PPI, NFP, FOMC**. Released prints show
actual vs forecast and the realized surprise. Upcoming prints show consensus,
the projected print, the soft/in-line/hot probabilities, the call and a short
reason for it. A desk with no meeting that month says so instead of disappearing.

The weekly feed only covers the current week, so the app also reads each event
page: `backfill` stores the release history, the next occurrence, and its
consensus once ForexFactory publishes one. That is why CPI, NFP and FOMC show a
date even in a week where they do not trade. A family with no date inside 60
days is labelled rather than guessed.

## Projection

The projection is deliberately modest:

```
projected print = consensus + median(past surprises)
p(soft), p(in-line), p(hot) = share of past surprises in each bucket
lean = direction of that median surprise
```

It appears only after **three resolved surprises** for that exact event and only
when a consensus exists. The confidence label rises with the sample. It is a
statistical estimate; it does not know the next print, and it is not a trading
instruction. Without a published consensus the app shows the historical median
surprise instead of inventing a projected print.

To backfill history for CPI, NFP or FOMC, import a CSV with these columns:

```
event_key,title,currency,category,impact,scheduled_at,actual,forecast,previous,unit,source
USD.CPI_MOM,CPI m/m,USD,CPI,high,2026-10-15T12:30:00Z,0.3,0.3,0.2,%,seed
```

Use `python3 -m macrodesk import-csv <file>` if you want more history than the
event pages provide. Keys are `<CURRENCY>.<SLUG>`; run `event` on a known key to
see the pattern.

## The call

The app explains every call in plain words:

- The dollar keeps coming in weaker than forecast, and a weaker dollar usually
  lifts gold, so the call is **buy**.
- The dollar keeps coming in stronger than forecast, and a stronger dollar
  usually pushes gold down, so the call is **sell**.
- It has surprised both ways about equally, so there is no clear side and the
  call is **no trade**.
- **WAIT** means no forecast is published yet.

For non-USD releases the call is on that currency instead of gold. It is a
statistical lean, not investment advice.

## Roadmap (in order)

1. **Price reactions**: record 1/5/15/60-minute returns and MFE/MAE per
   release, and whether the release candle held. Needs a candle source.
2. **Outcome table**: what the rule would have done, in R, after spread.
3. **Expectancy report**: per event type: does reacting beat not trading?
4. **Backfill**: official actuals from BLS/BEA/Fed and FRED vintages for
   longer history and revision safety.
5. **Consensus upgrades**: ForexFactory has forecast/previous; a second
   provider (Trading Economics / Finnhub) if you want more robust consensus.
6. **Port to Winger**: `apps/api/internal/macro` + migration, calling this
   service or reimplementing the maths in Go.

## Integration path into Winger

The prototype is intentionally shaped like the eventual Go package:

```
macrodesk/feed.py      -> apps/api/internal/macro/ingest.go
macrodesk/catalog.py   -> apps/api/internal/macro/catalog.go
macrodesk/analysis.py  -> apps/api/internal/macro/surprise.go
macrodesk/server.py    -> apps/api/internal/api/macro.go
macrodesk/gui.py       -> apps/web/src/components/Fundamentals.tsx
```

Nothing here writes to Winger's database. Exporting the SQLite rows to CSV is
enough to replay them into Postgres when the maths is trusted.
