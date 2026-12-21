import unittest

from macrodesk import analysis, db


def add(con, *, key="USD.CORE_PPI_MOM", when="2026-07-15T12:30:00Z",
        actual=0.2, forecast=0.3, unit="%", currency="USD",
        category="PPI", impact="high", title="Core PPI m/m"):
    con.execute(
        """
        insert into events (
          event_key, title, currency, category, impact, scheduled_at,
          actual, forecast, unit, source, first_seen_at, last_seen_at, released_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, 'test', ?, ?, ?)
        """,
        (
            key, title, currency, category, impact, when,
            actual, forecast, unit, when, when,
            when if actual is not None else None,
        ),
    )


def seed_history(con):
    rows = [
        ("2026-07-15T12:30:00Z", 0.2, 0.3),
        ("2026-08-13T12:30:00Z", 0.2, 0.3),
        ("2026-09-10T12:30:00Z", 0.2, 0.3),
        ("2026-10-15T12:30:00Z", 0.7, 0.3),
        ("2026-11-13T13:30:00Z", 0.3, 0.3),
    ]
    for when, actual, forecast in rows:
        add(con, when=when, actual=actual, forecast=forecast)


def latest(con, key="USD.CORE_PPI_MOM"):
    return con.execute(
        "select * from events where event_key = ? order by scheduled_at desc limit 1", (key,)
    ).fetchone()


class PlaybookTests(unittest.TestCase):
    def setUp(self):
        self.con = db.connect(":memory:")
        seed_history(self.con)

    def tearDown(self):
        self.con.close()

    def test_upcoming_lines_match_rule(self):
        add(self.con, when="2026-12-15T13:30:00Z", actual=None, forecast=0.2)
        card = analysis.playbook(self.con, latest(self.con))
        self.assertEqual(card["state"], "upcoming")
        self.assertEqual(
            card["lines"],
            [
                "≤ 0.1% → USD softer · gold bid",
                "0.2% consensus → USD priced in · flat",
                "≥ 0.3% → USD firmer · gold offered",
            ],
        )
        self.assertEqual(card["soft_at"], 0.1)
        self.assertEqual(card["hot_at"], 0.3)
        self.assertEqual(card["samples"], 5)

    def test_released_hot(self):
        add(self.con, when="2026-12-15T13:30:00Z", actual=0.7, forecast=0.3)
        card = analysis.playbook(self.con, latest(self.con))
        self.assertEqual(card["state"], "released")
        self.assertEqual(card["classification"], "hot")
        self.assertAlmostEqual(card["surprise"], 0.4, places=6)
        self.assertIsNotNone(card["z"])
        self.assertIn("gold offered", " ".join(card["lines"]))
        self.assertIn("above forecast", card["news"]["headline"])

    def test_released_in_line(self):
        add(self.con, when="2026-12-15T13:30:00Z", actual=0.3, forecast=0.3)
        card = analysis.playbook(self.con, latest(self.con))
        self.assertEqual(card["classification"], "in-line")
        self.assertIn("priced in", " ".join(card["lines"]))
        self.assertIn("in line", card["news"]["headline"])

    def test_no_forecast(self):
        add(self.con, when="2026-12-15T13:30:00Z", actual=None, forecast=None)
        card = analysis.playbook(self.con, latest(self.con))
        self.assertEqual(card["lines"], ["No forecast yet; the call comes from past releases."])


class DirectionTests(unittest.TestCase):
    def test_unemployment_inverts(self):
        con = db.connect(":memory:")
        try:
            add(
                con,
                key="USD.UNEMPLOYMENT",
                when="2026-12-15T13:30:00Z",
                actual=4.5,
                forecast=4.2,
                category="EMPLOYMENT",
                title="Unemployment Rate",
            )
            card = analysis.playbook(con, latest(con, "USD.UNEMPLOYMENT"))
            self.assertEqual(card["direction"], "dovish")
            self.assertIn("USD softer", " ".join(card["lines"]))
        finally:
            con.close()

    def test_payrolls_threshold_is_five_thousand(self):
        self.assertEqual(analysis.meaningful("K", 150.0), 5.0)
        self.assertEqual(analysis.meaningful("", 6.0), 1.0)
        self.assertAlmostEqual(analysis.meaningful("", 55.8), 0.558)
        con = db.connect(":memory:")
        try:
            add(
                con,
                key="USD.NFP",
                when="2026-12-15T13:30:00Z",
                actual=None,
                forecast=150.0,
                unit="K",
                category="EMPLOYMENT",
                title="Non-Farm Employment Change",
            )
            card = analysis.playbook(con, latest(con, "USD.NFP"))
            self.assertIn("≤ 145K", card["lines"][0])
            self.assertIn("≥ 155K", card["lines"][2])
        finally:
            con.close()


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.con = db.connect(":memory:")
        seed_history(self.con)

    def tearDown(self):
        self.con.close()

    def test_projection_uses_median_surprise(self):
        add(self.con, when="2026-12-15T13:30:00Z", actual=None, forecast=0.2)
        card = analysis.playbook(self.con, latest(self.con))
        proj = card["projection"]
        self.assertTrue(proj["ready"])
        self.assertEqual(proj["samples"], 5)
        # Median surprise is -0.1 but recent releases (+0.4, 0.0) pull the
        # recency-weighted bias to 0.0, so projection stays at consensus.
        self.assertAlmostEqual(proj["median_surprise"], -0.1, places=6)
        self.assertAlmostEqual(proj["weighted_median_surprise"], 0.0, places=6)
        self.assertAlmostEqual(proj["projected"], 0.2, places=6)
        self.assertEqual(proj["p_soft"], 0.6)
        self.assertEqual(proj["p_inline"], 0.2)
        self.assertEqual(proj["p_hot"], 0.2)
        self.assertEqual(proj["lean"], "flat")

    def test_projection_needs_history(self):
        con = db.connect(":memory:")
        try:
            add(con, when="2026-11-01T13:30:00Z", actual=0.2, forecast=0.3)
            add(con, when="2026-12-15T13:30:00Z", actual=None, forecast=0.2)
            card = analysis.playbook(con, latest(con))
            proj = card["projection"]
            self.assertFalse(proj["ready"])
            self.assertEqual(proj["samples"], 1)
            self.assertIn("Not enough history", proj["note"])
        finally:
            con.close()


class Big4Tests(unittest.TestCase):
    def test_next_of_each_family(self):
        from datetime import datetime, timedelta, timezone

        def future(days):
            return (datetime.now(timezone.utc) + timedelta(days=days)).strftime(
                "%Y-%m-%dT%H:00:00Z"
            )

        con = db.connect(":memory:")
        try:
            add(con, key="USD.CPI_MOM", title="CPI m/m", category="CPI",
                when=future(2), actual=None, forecast=0.3)
            add(con, key="USD.PPI_MOM", title="PPI m/m", category="PPI",
                when=future(3), actual=None, forecast=0.2)
            add(con, key="USD.NFP", title="Non-Farm Employment Change",
                category="EMPLOYMENT", when=future(4), actual=None,
                forecast=150.0, unit="K")
            add(con, key="USD.FOMC_STATEMENT", title="FOMC Statement",
                category="RATES", when=future(5), actual=None,
                forecast=4.0, unit="%")
            add(con, key="EUR.CPI_MOM", title="CPI m/m", currency="EUR",
                category="CPI", when=future(1), actual=None, forecast=0.4)

            cards = analysis.big4(con, 30, "UTC")
            self.assertEqual([c["family"] for c in cards], ["CPI", "PPI", "NFP", "FOMC"])
            self.assertTrue(all(not c.get("missing") for c in cards))
            self.assertEqual(cards[0]["currency"], "USD")
        finally:
            con.close()

    def test_missing_families_are_placeholders(self):
        con = db.connect(":memory:")
        try:
            cards = analysis.big4(con, 30, "UTC")
            self.assertEqual(len(cards), 4)
            self.assertTrue(all(c.get("missing") for c in cards))
        finally:
            con.close()


    def test_fomc_speech_is_not_the_decision(self):
        from datetime import datetime, timedelta, timezone

        def future(days):
            return (datetime.now(timezone.utc) + timedelta(days=days)).strftime(
                "%Y-%m-%dT%H:00:00Z"
            )

        con = db.connect(":memory:")
        try:
            add(con, key="USD.FOMC_MEMBER_MUSALEM_SPEAKS",
                title="FOMC Member Musalem Speaks", category="RATES",
                when=future(1), actual=None, forecast=None)
            add(con, key="USD.FOMC_STATEMENT", title="FOMC Statement",
                category="RATES", when=future(2), actual=None,
                forecast=4.0, unit="%")

            fomc = [c for c in analysis.big4(con, 30, "UTC") if c["family"] == "FOMC"][0]
            self.assertEqual(fomc["title"], "FOMC Statement")
        finally:
            con.close()


    def test_family_history_counts(self):
        con = db.connect(":memory:")
        try:
            seed_history(con)
            self.assertEqual(analysis.family_history(con, "PPI")["samples"], 5)
            self.assertEqual(analysis.family_history(con, "CPI")["samples"], 0)
        finally:
            con.close()


class WindowTests(unittest.TestCase):
    def test_same_day_events_are_not_collapsed(self):
        from datetime import datetime, timedelta, timezone

        when = (datetime.now(timezone.utc) + timedelta(days=2)).strftime(
            "%Y-%m-%dT%H:00:00Z"
        )
        con = db.connect(":memory:")
        try:
            add(con, key="USD.CPI_MOM", title="CPI m/m", category="CPI",
                when=when, actual=None, forecast=0.3)
            add(con, key="USD.PPI_MOM", title="PPI m/m", category="PPI",
                when=when, actual=None, forecast=0.2)
            rows = analysis.window(con, 30, None, None, False)
            self.assertEqual(len(rows), 2)
        finally:
            con.close()

    def test_past_window_uses_lookback(self):
        from datetime import datetime, timedelta, timezone

        when = (datetime.now(timezone.utc) - timedelta(days=10)).strftime(
            "%Y-%m-%dT%H:00:00Z"
        )
        con = db.connect(":memory:")
        try:
            add(con, when=when, actual=0.3, forecast=0.3)
            rows = analysis.window(con, 0, None, None, True, 30)
            self.assertEqual(len(rows), 1)
            future_only = analysis.window(con, 30, None, None, False)
            self.assertEqual(future_only, [])
        finally:
            con.close()


class NoHistoryTests(unittest.TestCase):
    def test_no_history_is_no_trade(self):
        con = db.connect(":memory:")
        try:
            add(con, when="2026-12-15T13:30:00Z", actual=None, forecast=None)
            card = analysis.playbook(con, latest(con))
            self.assertEqual(card["projection"]["call"], "NO TRADE")
        finally:
            con.close()


class MonthTests(unittest.TestCase):
    def test_big4_month_fills_all_and_marks_missing(self):
        con = db.connect(":memory:")
        try:
            add(con, key="USD.NFP", title="Non-Farm Employment Change",
                category="EMPLOYMENT", when="2026-06-05T12:30:00Z",
                actual=100.0, forecast=80.0, unit="K")
            add(con, key="USD.CPI_MOM", title="CPI m/m", category="CPI",
                when="2026-06-10T12:30:00Z", actual=0.3, forecast=0.2)
            add(con, key="USD.PPI_MOM", title="PPI m/m", category="PPI",
                when="2026-06-12T12:30:00Z", actual=0.2, forecast=0.3)

            cards = analysis.big4_month(con, 2026, 6, "UTC")
            self.assertEqual([c["family"] for c in cards],
                             ["CPI", "PPI", "NFP", "FOMC"])
            self.assertEqual(cards[0]["state"], "released")
            self.assertAlmostEqual(cards[0]["actual"], 0.3)
            self.assertTrue(cards[3].get("missing"))
        finally:
            con.close()

    def test_month_scope_splits_past_and_upcoming(self):
        con = db.connect(":memory:")
        try:
            add(con, when="2026-06-05T12:30:00Z", actual=0.3, forecast=0.2)
            add(con, when="2026-06-20T12:30:00Z", actual=None, forecast=0.2)
            past = analysis.month_events(con, 2026, 6, "past")
            upcoming = analysis.month_events(con, 2026, 6, "upcoming")
            both = analysis.month_events(con, 2026, 6, "all")
            self.assertEqual(len(past), 1)
            self.assertEqual(len(upcoming), 1)
            self.assertEqual(len(both), 2)
        finally:
            con.close()


class CallTests(unittest.TestCase):
    def setUp(self):
        self.con = db.connect(":memory:")
        seed_history(self.con)

    def tearDown(self):
        self.con.close()

    def test_call_buys_gold_on_soft_history(self):
        add(self.con, when="2026-12-15T13:30:00Z", actual=None, forecast=0.2)
        card = analysis.playbook(self.con, latest(self.con))
        proj = card["projection"]
        self.assertEqual(proj["call"], "BUY GOLD")
        self.assertGreater(proj["call_edge"], 0.2)
        self.assertIn("weaker than forecast", proj["call_reason"])

    def test_call_uses_history_without_consensus(self):
        add(self.con, when="2026-12-15T13:30:00Z", actual=None, forecast=None)
        card = analysis.playbook(self.con, latest(self.con))
        self.assertEqual(card["projection"]["call"], "BUY GOLD")
        self.assertIsNone(card["projection"]["projected"])

    def test_call_is_no_trade_when_balanced(self):
        con = db.connect(":memory:")
        try:
            for day in ("2026-07-15", "2026-08-15", "2026-09-15", "2026-10-15"):
                add(con, when=f"{day}T12:30:00Z", actual=0.3, forecast=0.3)
            add(con, when="2026-12-15T13:30:00Z", actual=None, forecast=0.2)
            card = analysis.playbook(con, latest(con))
            self.assertEqual(card["projection"]["call"], "NO TRADE")
        finally:
            con.close()


class DataHealthTests(unittest.TestCase):
    def test_no_sync_is_stale(self):
        con = db.connect(":memory:")
        try:
            health = analysis.data_health(con)
            self.assertEqual(health["status"], "STALE")
            self.assertFalse(health["ok"])
            self.assertIn("no sync", health["detail"])
        finally:
            con.close()

    def test_recent_sync_is_live(self):
        con = db.connect(":memory:")
        try:
            now = db.now_iso()
            con.execute(
                "insert into sync_log (ran_at, source, fetched) values (?, 'test', 1)",
                (now,),
            )
            health = analysis.data_health(con)
            self.assertEqual(health["status"], "LIVE")
            self.assertTrue(health["ok"])
            self.assertEqual(health["sync_age_minutes"], 0)
        finally:
            con.close()

    def test_past_high_impact_without_actual_is_stale(self):
        con = db.connect(":memory:")
        try:
            now = db.now_iso()
            con.execute(
                "insert into sync_log (ran_at, source, fetched) values (?, 'test', 1)",
                (now,),
            )
            add(con, when="2020-01-01T12:30:00Z", actual=None, forecast=0.2)
            health = analysis.data_health(con)
            self.assertEqual(health["status"], "STALE")
            self.assertEqual(health["past_high_impact_without_actual"], 1)
        finally:
            con.close()

    def test_history_backfill_row_does_not_mask_last_calendar_sync(self):
        con = db.connect(":memory:")
        try:
            from datetime import datetime, timedelta, timezone

            old = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            now = db.now_iso()
            con.execute(
                "insert into sync_log (ran_at, source, fetched) values (?, 'forexfactory', 10)",
                (old,),
            )
            con.execute(
                "insert into sync_log (ran_at, source, fetched) values (?, 'ff-history', 0)",
                (now,),
            )
            health = analysis.data_health(con)
            self.assertEqual(health["last_sync"], old)
            self.assertEqual(health["last_sync_fetched"], 10)
            self.assertEqual(health["status"], "LIVE")
        finally:
            con.close()

    def test_no_forecast_or_vote_rows_do_not_count_as_missing(self):
        con = db.connect(":memory:")
        try:
            now = db.now_iso()
            con.execute(
                "insert into sync_log (ran_at, source, fetched) values (?, 'test', 1)",
                (now,),
            )
            add(con, key="USD.FOMC_STATEMENT", title="FOMC Statement",
                when="2020-01-01T19:00:00Z", actual=None, forecast=None)
            add(con, key="GBP.MPC_OFFICIAL_BANK_RATE_VOTES",
                title="MPC Official Bank Rate Votes", currency="GBP",
                when="2020-01-02T12:00:00Z", actual=None, forecast=5)
            health = analysis.data_health(con)
            self.assertEqual(health["past_high_impact_without_actual"], 0)
            self.assertEqual(health["status"], "LIVE")
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
