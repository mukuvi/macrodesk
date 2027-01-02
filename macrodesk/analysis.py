"""Surprise maths and the per-event playbook."""

from __future__ import annotations

import statistics
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import catalog, parse

# One reporting tick per unit. This is what makes a surprise "meaningful":
# 0.1 percentage points, 5 thousand jobs, 1 billion, and 1% of a plain index.
MEANINGFUL = {"%": 0.1, "K": 5.0, "M": 0.1, "B": 1.0, "T": 0.01, "": 0.1}

Z_MIN_SAMPLES = 5


def meaningful(unit: str, forecast: float | None) -> float:
    if unit == "":
        if forecast is not None and float(forecast).is_integer():
            return 1.0  # vote counts, policy rates quoted whole, etc.
        if forecast:
            return max(0.1, abs(forecast) * 0.01)
        return 0.1
    return MEANINGFUL.get(unit, 0.1)


def resolved_rows(con: sqlite3.Connection, key: str, exclude_id: int | None = None) -> list[sqlite3.Row]:
    sql = (
        "select * from events where event_key = ? and actual is not null"
        " and forecast is not null"
    )
    args: list[object] = [key]
    if exclude_id is not None:
        sql += " and id <> ?"
        args.append(exclude_id)
    sql += " order by scheduled_at"
    seen: set[str] = set()
    unique: list[sqlite3.Row] = []
    for row in con.execute(sql, args):
        day = row["scheduled_at"][:10]
        if day in seen:
            continue
        seen.add(day)
        unique.append(row)
    return unique


def _classify(surprise: float, threshold: float) -> str:
    if abs(surprise) < threshold - 1e-9:
        return "in-line"
    return "hot" if surprise > 0 else "soft"


def _zscore(surprise: float, history: list[float]) -> float | None:
    if len(history) < Z_MIN_SAMPLES:
        return None
    sigma = statistics.pstdev(history)
    if sigma == 0:
        return None
    return (surprise - statistics.mean(history)) / sigma


def _to_local(iso: str, tz: str) -> str:
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
        tz = "UTC"
    try:
        moment = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return iso
    return moment.astimezone(zone).strftime("%a %d %b %H:%M") + f" {tz.split('/')[-1]}"


def _direction(slug: str, surprise: float, threshold: float) -> str:
    if abs(surprise) < threshold - 1e-9:
        return "flat"
    hawkish = surprise > 0
    if slug in catalog.DOVISH_WHEN_HIGHER or slug.startswith("UNEMPLOYMENT"):
        hawkish = not hawkish
    return "hawkish" if hawkish else "dovish"


def _stance(currency: str, direction: str, category: str) -> str:
    if direction == "flat":
        return f"{currency} priced in · flat"
    stronger = direction == "hawkish"
    text = f"{currency} {'firmer' if stronger else 'softer'}"
    if currency == "USD" and category in catalog.RISK_CATEGORIES:
        text += " · gold offered" if stronger else " · gold bid"
    return text


def _weighted_median(values: list[float], weights: list[float]) -> float:
    ordered = sorted(zip(values, weights), key=lambda item: item[0])
    total = sum(weights)
    cutoff = total / 2
    running = 0.0
    for value, weight in ordered:
        running += weight
        if running >= cutoff:
            return value
    return ordered[-1][0]


def data_health(con: sqlite3.Connection, stale_minutes: int = 180) -> dict:
    """Flag when the calendar sync or the latest print has gone stale.

    The updater is scheduled every 15 minutes, but GitHub can delay scheduled
    runs for hours, so allow a three-hour window before calling the calendar
    sync stale. History backfill rows (source='ff-history') are excluded: they
    record page fetches and can log zero rows when ForexFactory blocks them,
    which must not mask the calendar sync timestamp. A past high-impact print
    with a published consensus and no actual is stale unless it is a vote
    breakdown, whose value is a composite string the numeric feed cannot take.
    """
    now = datetime.now(timezone.utc)

    def age(iso: str | None) -> int | None:
        if not iso:
            return None
        try:
            moment = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            return None
        return max(0, int((now - moment).total_seconds() // 60))

    last_sync = con.execute(
        "select ran_at, fetched, error from sync_log"
        " where source != 'ff-history' order by id desc limit 1"
    ).fetchone()
    last_actual = con.execute(
        "select released_at, event_key, title from events where actual is not null"
        " and released_at is not null order by released_at desc limit 1"
    ).fetchone()
    due_no_actual = con.execute(
        "select count(*) c from events where actual is null and scheduled_at < ?"
        " and impact = 'high' and forecast is not null"
        " and event_key not like '%VOTES%'",
        (now.strftime("%Y-%m-%dT%H:%M:%SZ"),),
    ).fetchone()["c"]

    sync_age = age(last_sync["ran_at"]) if last_sync else None
    actual_age = age(last_actual["released_at"]) if last_actual else None
    sync_error = last_sync["error"] if last_sync else None

    reasons: list[str] = []
    if sync_age is None:
        reasons.append("no sync has ever run")
    elif sync_age > stale_minutes:
        reasons.append(f"last sync was {sync_age} min ago")
    if sync_error:
        reasons.append(f"last sync failed: {sync_error}")
    if due_no_actual:
        reasons.append(f"{due_no_actual} past high-impact releases have no actual")

    ok = not reasons
    if ok:
        status = "LIVE"
        detail = f"Synced {sync_age} min ago · last print {actual_age} min ago"
    else:
        status = "STALE"
        detail = "; ".join(reasons)

    return {
        "ok": ok,
        "status": status,
        "detail": detail,
        "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "last_sync": last_sync["ran_at"] if last_sync else None,
        "sync_age_minutes": sync_age,
        "last_sync_fetched": last_sync["fetched"] if last_sync else None,
        "sync_error": sync_error,
        "last_actual": last_actual["released_at"] if last_actual else None,
        "last_actual_event": last_actual["title"] if last_actual else None,
        "last_actual_age_minutes": actual_age,
        "past_high_impact_without_actual": due_no_actual,
        "stale_after_minutes": stale_minutes,
    }


def _event_category(row: sqlite3.Row) -> str:
    guessed = catalog.categorize(row["title"] or "")
    return guessed if guessed != "OTHER" else (row["category"] or "OTHER")


def projection(con: sqlite3.Connection, row: sqlite3.Row, min_samples: int = 3) -> dict:
    """A call from the event's own history.

    It counts how often the dollar surprised soft or hot against forecast and
    turns that into a side. Recent releases are weighted more than older ones.
    A published forecast is only needed for the expected print, not for the call.
    """
    unit = row["unit"] or ""
    forecast = row["forecast"]
    category = _event_category(row)
    rows = resolved_rows(con, row["event_key"], exclude_id=row["id"])
    if not unit:
        for hist in reversed(rows):
            if hist["unit"]:
                unit = hist["unit"]
                break
    surprises = [float(r["actual"]) - float(r["forecast"]) for r in rows]
    samples = len(surprises)

    if samples < min_samples:
        return {
            "samples": samples,
            "ready": False,
            "projected": None,
            "has_forecast": forecast is not None,
            "note": f"Not enough history ({samples}/{min_samples}).",
            "call": "NO TRADE",
            "call_note": "Not enough past releases to call a side.",
            "call_reason": "There are not enough past releases to measure a habit yet.",
        }

    threshold = meaningful(unit, forecast)
    # Linear recency weights: oldest=1 ... newest=n
    weights = [float(i + 1) for i in range(samples)]
    total_w = sum(weights)

    median = statistics.median(surprises)
    w_median = _weighted_median(surprises, weights)
    mean = statistics.mean(surprises)
    sigma = statistics.pstdev(surprises) if samples > 1 else 0.0

    counts = {"soft": 0, "in-line": 0, "hot": 0}
    w_counts = {"soft": 0.0, "in-line": 0.0, "hot": 0.0}
    recent = surprises[-3:]
    recent_counts = {"soft": 0, "in-line": 0, "hot": 0}
    for surprise, weight in zip(surprises, weights):
        kind = _classify(surprise, threshold)
        counts[kind] += 1
        w_counts[kind] += weight
    for surprise in recent:
        recent_counts[_classify(surprise, threshold)] += 1

    slug = catalog.slug_of(row["event_key"])
    # Use weighted median for the bias/lean (more responsive to recent habit).
    lean = _direction(slug, w_median, threshold)

    edge = counts["soft"] / samples - counts["hot"] / samples
    w_edge = (w_counts["soft"] - w_counts["hot"]) / total_w
    recent_n = len(recent)
    recent_edge = (recent_counts["soft"] - recent_counts["hot"]) / recent_n

    # Direction-aware scores (+1 hawkish, -1 dovish). _direction inverts
    # events like unemployment where a higher print is actually dovish.
    dirs = [_direction(slug, s, threshold) for s in surprises]
    bias_hawkish = sum(
        weight for d, weight in zip(dirs, weights) if d == "hawkish"
    ) / total_w - sum(
        weight for d, weight in zip(dirs, weights) if d == "dovish"
    ) / total_w
    recent_dirs = [_direction(slug, s, threshold) for s in recent]
    momentum_hawkish = (
        sum(d == "hawkish" for d in recent_dirs)
        - sum(d == "dovish" for d in recent_dirs)
    ) / recent_n

    # Policy-rate events often print exactly in line, so surprise bias is zero.
    # Their level trend (hiking vs cutting) is the usable signal instead.
    policy_hawkish = None
    if category == "RATES":
        levels = [float(r["actual"]) for r in rows
                  if r["actual"] is not None and float(r["actual"]) != 0]
        if len(levels) >= 4:
            trend = levels[-1] - statistics.mean(levels[-4:-1])
            if abs(trend) >= max(threshold, 0.1):
                policy_hawkish = 1.0 if trend > 0 else -1.0

    # Blend: established bias first, then recent momentum, then policy trend.
    score = bias_hawkish
    signal_source = "surprise bias"
    if abs(score) < 0.18 and abs(momentum_hawkish) >= 0.34:
        score = momentum_hawkish * 0.6
        signal_source = "recent momentum"
    if abs(score) < 0.05 and policy_hawkish is not None:
        score = policy_hawkish * 0.6
        signal_source = "policy trend"
    # A strong recent reversal overrides a stale bias rather than going flat.
    if abs(momentum_hawkish) >= 0.67 and (
        (score > 0 and momentum_hawkish < 0) or (score < 0 and momentum_hawkish > 0)
    ):
        score = momentum_hawkish * 0.6
        signal_source = "recent momentum"

    soft_side = None if abs(score) < 0.05 else score < 0

    # Conviction blends overall edge, recency-weighted edge, and recent streak.
    conviction = min(1.0, max(0.0, (abs(bias_hawkish) * 0.55 + abs(edge) * 0.25 + abs(momentum_hawkish) * 0.20)))
    if signal_source != "surprise bias":
        conviction *= 0.7  # momentum/policy lean is softer than a proven habit
    if samples < 6:
        confidence = "low"
    elif samples < 12:
        confidence = "medium" if conviction < 0.45 else "high"
    else:
        confidence = "moderate" if conviction < 0.45 else "high"

    if row["currency"] == "USD" and category in catalog.RISK_CATEGORIES:
        instrument = "GOLD"
        call = ("NO TRADE" if soft_side is None else
                "BUY GOLD" if soft_side else "SELL GOLD")
    else:
        instrument = row["currency"]
        call = ("NO TRADE" if soft_side is None else
                f"SELL {row['currency']}" if soft_side else
                f"BUY {row['currency']}")

    recent_text = (
        f"Last {recent_n}: {recent_counts['soft']} soft, {recent_counts['in-line']} in-line, "
        f"{recent_counts['hot']} hot. Source: {signal_source}."
    )
    call_note = "Statistical lean, not investment advice."
    if call == "BUY GOLD":
        reason = (
            "The dollar has been coming in weaker than forecast more often than not, "
            "and a weaker dollar usually lifts gold. "
            f"{recent_text}"
        )
    elif call == "SELL GOLD":
        reason = (
            "The dollar has been coming in stronger than forecast more often than not, "
            "and a stronger dollar usually pushes gold down. "
            f"{recent_text}"
        )
    elif call.startswith("BUY"):
        reason = (
            f"{row['currency']} has been beating forecasts more often than not. "
            f"{recent_text}"
        )
    elif call.startswith("SELL"):
        reason = (
            f"{row['currency']} has been missing forecasts more often than not. "
            f"{recent_text}"
        )
    else:
        reason = (
            "Surprises are mixed and recent momentum is flat, so there is no clear side. "
            f"{recent_text}"
        )
    if forecast is None:
        reason = "No forecast is out yet. " + reason

    # Bias-adjusted projection: use weighted median surprise (more recent-aware).
    bias = w_median
    projected = (
        parse.round_for_unit(float(forecast) + bias, unit)
        if forecast is not None else None
    )

    if row["actual"] is not None:
        call = "RELEASED"
        call_note = "Already released."
        reason = "Already released. The actual result is shown above."

    return {
        "samples": samples,
        "ready": True,
        "projected": projected,
        "has_forecast": forecast is not None,
        "median_surprise": round(median, 4),
        "weighted_median_surprise": round(w_median, 4),
        "mean_surprise": round(mean, 4),
        "sigma": round(sigma, 4),
        "p_soft": round(counts["soft"] / samples, 3),
        "p_inline": round(counts["in-line"] / samples, 3),
        "p_hot": round(counts["hot"] / samples, 3),
        "recent_soft": recent_counts["soft"],
        "recent_inline": recent_counts["in-line"],
        "recent_hot": recent_counts["hot"],
        "momentum_hawkish": round(momentum_hawkish, 3),
        "policy_hawkish": None if policy_hawkish is None else round(policy_hawkish, 3),
        "signal_source": signal_source,
        "lean": lean,
        "lean_text": _stance(row["currency"], lean, row["category"]),
        "confidence": confidence,
        "conviction": round(conviction, 3),
        "call": call,
        "call_edge": round(edge, 3),
        "weighted_edge": round(w_edge, 3),
        "recent_edge": round(recent_edge, 3),
        "instrument": instrument,
        "call_note": call_note,
        "call_reason": reason,
        "note": f"Based on {samples} past releases (recent-weighted).",
    }


def _row_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "event_key": row["event_key"],
        "title": row["title"],
        "currency": row["currency"],
        "category": row["category"],
        "impact": row["impact"],
        "scheduled_at": row["scheduled_at"],
        "actual": row["actual"],
        "forecast": row["forecast"],
        "previous": row["previous"],
        "unit": row["unit"],
        "released_at": row["released_at"],
        "source_url": row["source_url"],
    }


def _surprise_label(surprise: float, threshold: float) -> str:
    if abs(surprise) < threshold - 1e-9:
        return "in line with forecast"
    size = abs(surprise)
    if size >= threshold * 3:
        tone = "well"
    elif size >= threshold * 2:
        tone = "clearly"
    else:
        tone = "slightly"
    side = "above" if surprise > 0 else "below"
    return f"{tone} {side} forecast"


def _market_line(currency: str, category: str, direction: str) -> str:
    stance = _stance(currency, direction, category)
    if direction == "flat":
        return f"Market read: {stance}."
    if currency == "USD" and category in catalog.RISK_CATEGORIES:
        if direction == "hawkish":
            return "Market read: USD firmer, gold offered on a hotter print."
        return "Market read: USD softer, gold bid on a cooler print."
    if direction == "hawkish":
        return f"Market read: {currency} firmer (hawkish surprise)."
    return f"Market read: {currency} softer (dovish surprise)."


def news_brief(con: sqlite3.Connection, row: sqlite3.Row, tz: str = "Africa/Nairobi") -> dict:
    """A plain-language news brief for an event (released or upcoming)."""
    slug = catalog.slug_of(row["event_key"])
    unit = row["unit"] or ""
    if not unit:
        for hist in reversed(resolved_rows(con, row["event_key"], exclude_id=row["id"])):
            if hist["unit"]:
                unit = hist["unit"]
                break
    forecast = row["forecast"]
    actual = row["actual"]
    previous = row["previous"]
    threshold = meaningful(unit, forecast)
    when = _to_local(row["scheduled_at"], tz)
    title = f"{row['currency']} {row['title']}"
    category = _event_category(row)

    actual_s = parse.format_value(float(actual), unit) if actual is not None else None
    forecast_s = parse.format_value(float(forecast), unit) if forecast is not None else "n/a"
    previous_s = parse.format_value(float(previous), unit) if previous is not None else "n/a"
    proj = projection(con, row)

    if actual is not None and forecast is not None:
        surprise = float(actual) - float(forecast)
        direction = _direction(slug, surprise, threshold)
        surprise_s = parse.format_value(surprise, unit, signed=True)
        label = _surprise_label(surprise, threshold)
        headline = f"{title}: {actual_s} vs {forecast_s} forecast ({label})"
        summary = (
            f"{title} printed {actual_s} on {when}, {label} ({forecast_s} forecast, "
            f"surprise {surprise_s}). Previous was {previous_s}. "
            f"{_market_line(row['currency'], category, direction)}"
        )
        what_it_means = _stance(row["currency"], direction, row["category"])
    elif actual is not None:
        headline = f"{title}: {actual_s} (no forecast)"
        summary = (
            f"{title} printed {actual_s} on {when}. No consensus forecast was available; "
            f"previous was {previous_s}."
        )
        what_it_means = "No forecast to judge surprise."
        direction = "flat"
        surprise_s = None
        label = "no forecast"
    else:
        call = proj.get("call", "NO TRADE")
        projected = proj.get("projected")
        projected_s = (
            parse.format_value(float(projected), unit)
            if projected is not None else None
        )
        lean = proj.get("lean_text", "No clear lean yet.")
        headline = f"{title} due {when}: forecast {forecast_s}"
        if projected_s and forecast is not None:
            headline += f", bias-adjusted {projected_s} ({call})"
        bits = [
            f"{title} is due {when}. Consensus: {forecast_s}. Previous: {previous_s}."
        ]
        if projected_s and forecast is not None:
            bits.append(
                f"Bias-adjusted expectation: {projected_s} (median historical surprise "
                f"{parse.format_value(float(proj['median_surprise']), unit, signed=True)}, "
                f"n={proj.get('samples', 0)})."
            )
        bits.append(f"Model lean: {call}. {proj.get('call_reason', '')}")
        summary = " ".join(bits)
        what_it_means = lean
        direction = proj.get("lean", "flat")
        surprise_s = None
        label = "upcoming"

    return {
        "headline": headline,
        "summary": summary,
        "what_it_means": what_it_means,
        "direction": direction,
        "surprise_label": label,
        "surprise": surprise_s,
        "actual": actual_s,
        "forecast": forecast_s,
        "previous": previous_s,
        "when": when,
        "source_url": row["source_url"],
    }


def playbook(con: sqlite3.Connection, row: sqlite3.Row, tz: str = "Africa/Nairobi") -> dict:
    slug = catalog.slug_of(row["event_key"])
    unit = row["unit"] or ""
    forecast = row["forecast"]
    actual = row["actual"]
    previous = row["previous"]

    # Include the current row when released so the newest print shows in the
    # history table. Upcoming rows have no actual, so resolved_rows skips them.
    history_rows = resolved_rows(con, row["event_key"])
    if not unit:
        for hist in reversed(history_rows):
            if hist["unit"]:
                unit = hist["unit"]
                break

    if previous is None and history_rows:
        previous = history_rows[-1]["actual"]

    threshold = meaningful(unit, forecast)
    history_surprises = [float(r["actual"]) - float(r["forecast"]) for r in history_rows]
    history = [
        {
            "when": r["scheduled_at"],
            "actual": r["actual"],
            "forecast": r["forecast"],
            "previous": r["previous"],
            "surprise": round(float(r["actual"]) - float(r["forecast"]), 4),
            "classification": _classify(float(r["actual"]) - float(r["forecast"]), threshold),
        }
        for r in history_rows[-8:]
    ]

    result = {
        **_row_dict(row),
        "unit": unit,
        "previous": previous,
        "scheduled_local": _to_local(row["scheduled_at"], tz),
        "timezone": tz,
        "state": "released" if actual is not None else "upcoming",
        "threshold": round(threshold, 4),
        "history": history,
        "samples": len(history_surprises),
        "history_median": (
            round(statistics.median(history_surprises), 4)
            if history_surprises else None
        ),
        "surprise": None,
        "z": None,
        "classification": None,
        "lines": [],
        "projection": projection(con, row),
        "not_a_prediction": (
            "Consensus and thresholds, plus a statistical projection from past "
            "surprises. The print itself is never predicted."
        ),
    }

    if forecast is None:
        result["lines"] = ["No forecast yet; the call comes from past releases."]
        result["news"] = news_brief(con, row, tz)
        return result

    if actual is not None:
        surprise = float(actual) - float(forecast)
        classification = _classify(surprise, threshold)
        direction = _direction(slug, surprise, threshold)
        previous = row["previous"]
        prev_line = (
            f"Previous {parse.format_value(float(previous), unit)}."
            if previous is not None else "Previous n/a."
        )
        surprise_s = parse.format_value(surprise, unit, signed=True)
        result.update(
            {
                "surprise": round(surprise, 4),
                "z": _zscore(surprise, history_surprises),
                "classification": classification,
                "direction": direction,
                "lines": [
                    f"Actual {parse.format_value(float(actual), unit)} vs "
                    f"consensus {parse.format_value(float(forecast), unit)} "
                    f"({surprise_s}, {_surprise_label(surprise, threshold)}).",
                    prev_line,
                    _market_line(row["currency"], row["category"], direction),
                ],
            }
        )
        result["news"] = news_brief(con, row, tz)
        return result

    low = parse.round_for_unit(float(forecast) - threshold, unit)
    high = parse.round_for_unit(float(forecast) + threshold, unit)
    below = _direction(slug, -threshold, threshold)
    above = _direction(slug, threshold, threshold)
    result.update(
        {
            "soft_at": low,
            "hot_at": high,
            "direction_below": below,
            "direction_above": above,
            "lines": [
                f"≤ {parse.format_value(low, unit)} → {_stance(row['currency'], below, row['category'])}",
                f"{parse.format_value(float(forecast), unit)} consensus → "
                f"{_stance(row['currency'], 'flat', row['category'])}",
                f"≥ {parse.format_value(high, unit)} → {_stance(row['currency'], above, row['category'])}",
            ],
        }
    )
    result["news"] = news_brief(con, row, tz)
    return result


def window(con: sqlite3.Connection, days: int, impacts: set[str] | None = None,
           currency: str | None = None, include_released: bool = False,
           lookback_days: int | None = None) -> list[sqlite3.Row]:
    now = datetime.now(timezone.utc)
    if lookback_days is None:
        lookback_days = 1 if include_released else 0
    start = now - timedelta(days=lookback_days)
    end = now + timedelta(days=days)
    sql = "select * from events where scheduled_at between ? and ?"
    args: list[object] = [
        start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    ]
    if impacts and "all" not in impacts:
        sql += " and impact in (" + ",".join("?" for _ in impacts) + ")"
        args.extend(sorted(impacts))
    if currency:
        sql += " and currency = ?"
        args.append(currency.upper())
    if not include_released:
        sql += " and actual is null"
    sql += " order by scheduled_at"
    return list(con.execute(sql, args))


def playbook_window(con: sqlite3.Connection, days: int, tz: str,
                    impacts: set[str] | None = None, currency: str | None = None,
                    include_released: bool = False,
                    lookback_days: int | None = None) -> list[dict]:
    return [
        playbook(con, row, tz)
        for row in window(con, days, impacts, currency, include_released, lookback_days)
    ]


# The four releases the desk cares about. NFP is the headline payrolls print;
# unemployment and earnings are part of the same release but do not replace it.
BIG4: list[tuple[str, tuple[str, ...], str]] = [
    ("CPI", ("CPI", "CORE_CPI"), "prefix"),
    ("PPI", ("PPI", "CORE_PPI"), "prefix"),
    ("NFP", ("NFP",), "exact"),
    ("FOMC", ("FED_FUNDS", "FOMC_STATEMENT", "FOMC_PRESS", "FOMC_SEP"), "exact"),
]


PREFERRED: dict[str, tuple[str, ...]] = {
    "CPI": ("USD.CORE_CPI_MOM", "USD.CPI_MOM"),
    "PPI": ("USD.CORE_PPI_MOM", "USD.PPI_MOM"),
    "NFP": ("USD.NFP",),
    "FOMC": ("USD.FED_FUNDS", "USD.FOMC_STATEMENT", "USD.FOMC_PRESS", "USD.FOMC_SEP"),
}


def _matches(slug: str, families: tuple[str, ...], mode: str) -> bool:
    if mode == "exact":
        return slug in families
    return any(slug == family or slug.startswith(family + "_") for family in families)


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = (datetime(year + 1, 1, 1, tzinfo=timezone.utc) if month == 12
           else datetime(year, month + 1, 1, tzinfo=timezone.utc))
    return (
        start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def months_available(con: sqlite3.Connection) -> list[str]:
    return [
        row["m"] for row in con.execute(
            "select distinct substr(scheduled_at, 1, 7) m from events order by m"
        )
    ]


def month_events(con: sqlite3.Connection, year: int, month: int,
                 scope: str = "all", impacts: set[str] | None = None,
                 currency: str | None = None) -> list[sqlite3.Row]:
    start, end = _month_bounds(year, month)
    sql = "select * from events where scheduled_at >= ? and scheduled_at < ?"
    args: list[object] = [start, end]
    if scope == "past":
        sql += " and actual is not null"
    elif scope == "upcoming":
        sql += " and actual is null"
    if impacts and "all" not in impacts:
        sql += " and impact in (" + ",".join("?" for _ in impacts) + ")"
        args.extend(sorted(impacts))
    if currency:
        sql += " and currency = ?"
        args.append(currency.upper())
    sql += " order by scheduled_at"

    seen: set[tuple[str, str]] = set()
    rows: list[sqlite3.Row] = []
    for row in con.execute(sql, args):
        ident = (row["event_key"], row["scheduled_at"][:10])
        if ident in seen:
            continue
        seen.add(ident)
        rows.append(row)
    return rows


def month_playbook(con: sqlite3.Connection, year: int, month: int, tz: str,
                   scope: str = "all", impacts: set[str] | None = None,
                   currency: str | None = None) -> list[dict]:
    return [
        playbook(con, row, tz)
        for row in month_events(con, year, month, scope, impacts, currency)
    ]


def big4_month(con: sqlite3.Connection, year: int, month: int, tz: str) -> list[dict]:
    rows = month_events(con, year, month, "all", None, "USD")
    picked: dict[str, dict] = {}
    for family, slugs, mode in BIG4:
        matches = [
            row for row in rows
            if _matches(catalog.slug_of(row["event_key"]), slugs, mode)
        ]
        if not matches:
            continue
        preferred = PREFERRED.get(family, ())

        def priority(row: sqlite3.Row) -> int:
            key = row["event_key"]
            return preferred.index(key) if key in preferred else len(preferred)

        chosen = sorted(matches, key=priority)[0]
        picked[family] = {"family": family, **playbook(con, chosen, tz)}

    out: list[dict] = []
    for family, _slugs, _mode in BIG4:
        card = picked.get(family)
        out.append(card if card else {
            "family": family,
            "missing": True,
            "state": "none",
            "month": f"{year}-{month:02d}",
        })
    return out


def family_history(con: sqlite3.Connection, family: str) -> dict:
    """How much resolved history exists for one Big 4 family, even without a
    scheduled event in the current feed."""
    slugs, mode = next(((s, m) for f, s, m in BIG4 if f == family), ((), "exact"))
    rows = list(con.execute(
        "select event_key, actual, forecast, scheduled_at from events"
        " where actual is not null order by scheduled_at"
    ))
    seen: set[tuple[str, str]] = set()
    hits: list[sqlite3.Row] = []
    for row in rows:
        if not _matches(catalog.slug_of(row["event_key"]), slugs, mode):
            continue
        ident = (row["event_key"], row["scheduled_at"][:10])
        if ident in seen:
            continue
        seen.add(ident)
        hits.append(row)
    if not hits:
        return {"samples": 0}
    surprises = [float(r["actual"]) - float(r["forecast"]) for r in hits]
    last = hits[-1]
    return {
        "samples": len(hits),
        "median_surprise": round(statistics.median(surprises), 4),
        "last_surprise": round(float(last["actual"]) - float(last["forecast"]), 4),
        "last_when": last["scheduled_at"],
    }


def big4(con: sqlite3.Connection, days: int, tz: str) -> list[dict]:
    """The next US occurrence of each Big 4 release, with its projection."""
    now = datetime.now(timezone.utc)
    rows = list(con.execute(
        "select * from events where currency = 'USD' and actual is null"
        " and scheduled_at between ? and ? order by scheduled_at",
        (
            now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            (now + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
    ))

    picked: dict[str, dict] = {}
    for family, slugs, mode in BIG4:
        matches = [
            row for row in rows
            if _matches(catalog.slug_of(row["event_key"]), slugs, mode)
        ]
        if not matches:
            continue
        first = matches[0]["scheduled_at"]
        same_time = [row for row in matches if row["scheduled_at"] == first]
        preferred = PREFERRED.get(family, ())

        def priority(row: sqlite3.Row) -> int:
            key = row["event_key"]
            return preferred.index(key) if key in preferred else len(preferred)

        chosen = sorted(same_time, key=priority)[0]
        picked[family] = {"family": family, **playbook(con, chosen, tz)}

    out: list[dict] = []
    for family, _slugs, _mode in BIG4:
        card = picked.get(family)
        out.append(
            card
            if card
            else {
                "family": family,
                "missing": True,
                "state": "none",
                "history": family_history(con, family),
            }
        )
    return out
