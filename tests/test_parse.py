import unittest

from macrodesk import catalog, parse


class ParseNumberTests(unittest.TestCase):
    def test_percent(self):
        self.assertEqual(parse.parse_number("0.2%"), (0.2, "%"))
        self.assertEqual(parse.parse_number("-1.6%"), (-1.6, "%"))

    def test_suffixes(self):
        self.assertEqual(parse.parse_number("220B"), (220.0, "B"))
        self.assertEqual(parse.parse_number("5.1K"), (5.1, "K"))
        self.assertEqual(parse.parse_number("1,200"), (1200.0, ""))

    def test_empty(self):
        self.assertEqual(parse.parse_number(""), (None, ""))
        self.assertEqual(parse.parse_number("-"), (None, ""))
        self.assertEqual(parse.parse_number(None), (None, ""))

    def test_loose(self):
        self.assertEqual(parse.parse_number("about 1.2%"), (1.2, "%"))


class ParseTimeTests(unittest.TestCase):
    def test_afternoon_utc(self):
        when = parse.parse_ff_time("12-15-2026", "1:30pm")
        self.assertIsNotNone(when)
        self.assertEqual((when.year, when.month, when.day), (2026, 12, 15))
        self.assertEqual((when.hour, when.minute), (13, 30))
        self.assertEqual(when.utcoffset().total_seconds(), 0)

    def test_empty_time(self):
        when = parse.parse_ff_time("12-15-2026", "")
        self.assertEqual((when.hour, when.minute), (0, 0))

    def test_bad_date(self):
        self.assertIsNone(parse.parse_ff_time("", "1:30pm"))


class RoundingTests(unittest.TestCase):
    def test_percent_rounding(self):
        self.assertEqual(parse.round_for_unit(0.30000000000000004, "%"), 0.3)
        self.assertEqual(parse.round_for_unit(0.1499999, "%"), 0.1)

    def test_format(self):
        self.assertEqual(parse.format_value(0.2, "%"), "0.2%")
        self.assertEqual(parse.format_value(150, "K"), "150K")
        self.assertEqual(parse.format_value(-0.04, "%"), "0.0%")
        self.assertEqual(parse.format_value(None, "%"), "-")


class CatalogTests(unittest.TestCase):
    def test_core_ppi(self):
        self.assertEqual(catalog.event_key("USD", "Core PPI m/m"), ("USD.CORE_PPI_MOM", "PPI"))

    def test_nfp(self):
        self.assertEqual(
            catalog.event_key("USD", "Non-Farm Employment Change"), ("USD.NFP", "EMPLOYMENT")
        )

    def test_fomc(self):
        self.assertEqual(
            catalog.event_key("USD", "FOMC Statement"), ("USD.FOMC_STATEMENT", "RATES")
        )

    def test_strips_currency_prefix(self):
        self.assertEqual(catalog.event_key("USD", "USD: Core PPI m/m")[0], "USD.CORE_PPI_MOM")

    def test_fallback_slug(self):
        key, category = catalog.event_key("EUR", "German PPI m/m")
        self.assertEqual(key, "EUR.GERMAN_PPI_M_M")
        self.assertEqual(category, "PPI")

    def test_dovish_sets(self):
        self.assertIn("UNEMPLOYMENT", catalog.DOVISH_WHEN_HIGHER)
        self.assertIn("PPI", catalog.RISK_CATEGORIES)


if __name__ == "__main__":
    unittest.main()
