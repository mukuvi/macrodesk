# MacroDesk

MacroDesk follows the four US releases that move the dollar and gold: **CPI,
PPI, NFP and FOMC**. For each month it shows the forecast, what actually
printed, and a plain call for the next release: buy, sell or no trade.

## What you see

- A month picker with Past, Upcoming and All.
- All four desks in one place. If a desk did not meet that month, it says so.
- Released prints show actual versus forecast and the surprise.
- Upcoming prints show the expected number and a short reason for the call.
- The same view on the desktop and on a phone.

## Use it

Desktop:

```bash
python3 -m macrodesk app
```

Phone on the same WiFi:

```bash
python3 -m macrodesk serve
# open the address it prints
```

One **Update** button refreshes the calendar and the history. The app also
refreshes itself every minute, so normally you only need to read it.

## Live page

https://mukuvi.tech/macrodesk

The page rebuilds automatically a few times a day from a small GitHub Action.
There is no server to keep alive.
