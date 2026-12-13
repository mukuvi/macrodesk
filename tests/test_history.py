import unittest

from macrodesk import db, history

HTML = """
<table class="calendar-event__history">
<tbody>
<tr>
<td class="calendarhistory__row nowrap calendarhistory__row--history">
<span class="icon icon--ff-impact-red"></span>
<a href="/calendar?day=nov13.2026#detail=1">Nov 13, 2026</a>
</td>
<td class="calendarhistory__row calendarhistory__row--actual"><span>0.3%</span></td>
<td class="calendarhistory__row calendarhistory__row--forecast">0.3%</td>
<td class="calendarhistory__row calendarhistory__row--previous nowrap">
<span class="revised better" title="Revised from 0.7%">0.8%<img src="x"></span>
</td>
</tr>
<tr>
<td class="calendarhistory__row nowrap calendarhistory__row--history">
<a href="#">Jul 15, 2026</a>
</td>
<td class="calendarhistory__row calendarhistory__row--actual">0.2%</td>
<td class="calendarhistory__row calendarhistory__row--forecast">0.3%</td>
<td class="calendarhistory__row calendarhistory__row--previous">0.1%</td>
</tr>
</tbody>
</table>
"""


class ParseHistoryTests(unittest.TestCase):
    def test_rows(self):
        rows = history.parse_history(HTML)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["date"], "Nov 13, 2026")
        self.assertEqual(rows[0]["actual"], "0.3%")
        self.assertEqual(rows[0]["forecast"], "0.3%")
        self.assertEqual(rows[0]["previous"], "0.8%")
        self.assertEqual(rows[1]["actual"], "0.2%")

    def test_release_time_handles_dst(self):
        spec = history.SPECS[0]  # CPI, 08:30 New York
        self.assertEqual(history._when(spec, "Nov 13, 2026"), "2026-11-13T13:30:00Z")
        self.assertEqual(history._when(spec, "Jul 15, 2026"), "2026-07-15T12:30:00Z")

    def test_fomc_is_afternoon(self):
        spec = next(s for s in history.SPECS if s["key"] == "USD.FED_FUNDS")
        self.assertEqual(history._when(spec, "Nov 13, 2026"), "2026-11-13T19:00:00Z")


UPCOMING_WITH_FORECAST = """
<a title="View on Calendar" href="/calendar?day=dec15.2026"
   class="calendar-event__release calendar-event__release--upcoming">
  <div><span>Upcoming</span></div>
  <div><span class="darktext">Dec 15<span class="visible-tv visible-dv"> 2026</span>, 8:30am</span></div>
  <div class="calendar-event__release-info calendar-event__release-info--data">
    <span>Forecast</span><div><span class="grey">0.2%</span></div>
  </div>
</a>
"""

UPCOMING_NO_FORECAST = """
<a href="#" class="calendar-event__release--upcoming">
  <div><span>Upcoming</span></div>
  <div><span class="darktext">Jan 13<span> 2027</span>, 8:30am</span></div>
</a>
"""


class UpcomingTests(unittest.TestCase):
    def test_with_forecast(self):
        upcoming = history.parse_upcoming(UPCOMING_WITH_FORECAST)
        self.assertEqual(upcoming["month"], "Dec")
        self.assertEqual(upcoming["day"], "15")
        self.assertEqual(upcoming["forecast"], "0.2%")
        self.assertEqual(
            history._upcoming_when(history.SPECS[3], upcoming),
            "2026-12-15T13:30:00Z",
        )

    def test_without_forecast(self):
        upcoming = history.parse_upcoming(UPCOMING_NO_FORECAST)
        self.assertEqual(upcoming["month"], "Jan")
        self.assertEqual(upcoming["forecast"], "")

    def test_upsert_without_forecast_still_stores_the_date(self):
        con = db.connect(":memory:")
        try:
            upcoming = history.parse_upcoming(UPCOMING_NO_FORECAST)
            spec = next(s for s in history.SPECS if s["key"] == "USD.CPI_MOM")
            self.assertTrue(
                history._upsert_upcoming(con, spec, upcoming, "url", db.now_iso())
            )
            row = con.execute(
                "select scheduled_at, forecast from events where event_key = 'USD.CPI_MOM'"
            ).fetchone()
            self.assertEqual(row["scheduled_at"][:10], "2027-01-13")
            self.assertIsNone(row["forecast"])
        finally:
            con.close()


class UpsertTests(unittest.TestCase):
    def test_same_day_is_one_row(self):
        con = db.connect(":memory:")
        try:
            con.execute(
                "insert into events (event_key, title, scheduled_at, first_seen_at,"
                " last_seen_at) values ('USD.CPI_MOM', 'CPI m/m',"
                " '2026-11-13T12:30:00Z', 'now', 'now')"
            )
            spec = history.SPECS[0]
            row = {
                "date": "Nov 13, 2026",
                "actual": "0.3%",
                "forecast": "0.3%",
                "previous": "0.8%",
            }
            now = db.now_iso()
            self.assertFalse(history._upsert(con, spec, row, "url", now))
            self.assertFalse(history._upsert(con, spec, row, "url", now))
            count = con.execute(
                "select count(*) c from events where event_key = 'USD.CPI_MOM'"
            ).fetchone()["c"]
            self.assertEqual(count, 1)
            stored = con.execute(
                "select actual, forecast, unit from events where event_key = 'USD.CPI_MOM'"
            ).fetchone()
            self.assertAlmostEqual(stored["actual"], 0.3)
            self.assertAlmostEqual(stored["forecast"], 0.3)
            self.assertEqual(stored["unit"], "%")
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
