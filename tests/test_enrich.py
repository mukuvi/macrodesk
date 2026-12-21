import unittest

from macrodesk import db, enrich


def add(con, *, key, title, when, forecast=0.2, actual=None, unit="%",
        currency="USD", impact="high"):
    con.execute(
        """
        insert into events (
          event_key, title, currency, category, impact, scheduled_at,
          actual, forecast, unit, source, first_seen_at, last_seen_at,
          released_at
        ) values (?, ?, ?, 'OTHER', ?, ?, ?, ?, ?, 'test', ?, ?, ?)
        """,
        (
            key, title, currency, impact, when, actual, forecast, unit,
            when, when, when if actual is not None else None,
        ),
    )


class EnrichTests(unittest.TestCase):
    def setUp(self):
        self.con = db.connect(":memory:")
        self.rows = []

    def tearDown(self):
        self.con.close()

    def test_fills_matching_actual_with_alias(self):
        add(self.con, key="USD.CORE_RETAIL_SALES_MOM",
            title="Core Retail Sales m/m", when="2026-12-16T13:30:00Z")
        events = [{
            "title": "Retail Sales Ex Autos MoM",
            "currency": "USD",
            "date": "2026-12-16T13:30:00.000Z",
            "actual": 0.0,
            "unit": "%",
        }]
        self.assertEqual(enrich.apply_events(self.con, events), 1)
        row = self.con.execute(
            "select actual, unit, released_at from events"
        ).fetchone()
        self.assertEqual(row["actual"], 0.0)
        self.assertEqual(row["unit"], "%")
        self.assertTrue(row["released_at"].startswith("2026-12-16T13:30"))

    def test_requires_same_currency_time_and_title(self):
        add(self.con, key="GBP.CPI_YOY", title="CPI y/y",
            when="2026-12-16T07:00:00Z", currency="GBP")
        events = [
            {"title": "Inflation Rate YoY", "currency": "USD",
             "date": "2026-12-16T07:00:00Z", "actual": 3.6, "unit": "%"},
            {"title": "Inflation Rate YoY", "currency": "GBP",
             "date": "2026-12-16T15:00:00Z", "actual": 3.6, "unit": "%"},
            {"title": "Retail Sales MoM", "currency": "GBP",
             "date": "2026-12-16T07:00:00Z", "actual": 0.3, "unit": "%"},
        ]
        self.assertEqual(enrich.apply_events(self.con, events), 0)
        row = self.con.execute("select actual from events").fetchone()
        self.assertIsNone(row["actual"])

    def test_does_not_overwrite_existing_actual(self):
        add(self.con, key="USD.PPI_MOM", title="PPI m/m",
            when="2026-12-15T13:30:00Z", actual=-0.1, forecast=-0.2)
        events = [{
            "title": "PPI MoM", "currency": "USD",
            "date": "2026-12-15T13:30:00Z", "actual": 9.9, "unit": "%",
        }]
        self.assertEqual(enrich.apply_events(self.con, events), 0)
        row = self.con.execute("select actual from events").fetchone()
        self.assertEqual(row["actual"], -0.1)


if __name__ == "__main__":
    unittest.main()
