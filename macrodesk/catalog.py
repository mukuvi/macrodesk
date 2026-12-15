"""Stable event keys and categories for calendar titles.

The calendar gives a human title ("Core PPI m/m") and a currency. Everything
downstream needs a key that survives punctuation and wording changes, so a
curated map handles the releases that matter and a slugified fallback keeps the
rest queryable.
"""

from __future__ import annotations

import re

# Normalised title (lowercase, non-alphanumerics collapsed) -> slug.
EXACT: dict[str, str] = {
    "core ppi m m": "CORE_PPI_MOM",
    "ppi m m": "PPI_MOM",
    "ppi input m m": "PPI_INPUT_MOM",
    "ppi output m m": "PPI_OUTPUT_MOM",
    "core cpi m m": "CORE_CPI_MOM",
    "cpi m m": "CPI_MOM",
    "core cpi y y": "CORE_CPI_YOY",
    "cpi y y": "CPI_YOY",
    "trimmed cpi y y": "TRIMMED_CPI_YOY",
    "median cpi y y": "MEDIAN_CPI_YOY",
    "common cpi y y": "COMMON_CPI_YOY",
    "non farm employment change": "NFP",
    "nonfarm employment change": "NFP",
    "unemployment rate": "UNEMPLOYMENT",
    "unemployment claims": "JOBLESS_CLAIMS",
    "jobless claims": "JOBLESS_CLAIMS",
    "adp employment change": "ADP",
    "average hourly earnings m m": "AHE",
    "federal funds rate": "FED_FUNDS",
    "fomc statement": "FOMC_STATEMENT",
    "fomc economic projections": "FOMC_SEP",
    "fomc press conference": "FOMC_PRESS",
    "gdp q q": "GDP_QOQ",
    "prelim gdp q q": "GDP_QOQ",
    "final gdp q q": "GDP_QOQ",
    "retail sales m m": "RETAIL_SALES_MOM",
    "core retail sales m m": "CORE_RETAIL_SALES_MOM",
    "ism manufacturing pmi": "ISM_MFG",
    "ism services pmi": "ISM_SERVICES",
    "pce price index m m": "PCE_MOM",
    "core pce price index m m": "CORE_PCE_MOM",
}

# A higher print than forecast means a weaker currency for these.
DOVISH_WHEN_HIGHER = {"UNEMPLOYMENT", "JOBLESS_CLAIMS"}

# Categories whose USD surprise usually moves gold, indices and crypto
# inversely to the dollar.
RISK_CATEGORIES = {"CPI", "PPI", "PCE", "RATES", "EMPLOYMENT", "GROWTH", "CONSUMER"}


def _normalise(title: str) -> str:
    text = (title or "").strip()
    # Drop a leading "USD: " style prefix if the feed embedded the currency.
    text = re.sub(r"^[A-Z]{2,4}\s*:\s*", "", text)
    text = text.lower().replace("/", " ").replace("%", " ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def categorize(title: str) -> str:
    text = (title or "").lower()
    if "ppi" in text or "producer price" in text:
        return "PPI"
    if "cpi" in text or "consumer price" in text:
        return "CPI"
    if "pce" in text:
        return "PCE"
    if any(word in text for word in ("non-farm", "nonfarm", "payroll", "employment change")):
        return "EMPLOYMENT"
    if "unemployment" in text or "jobless" in text:
        return "EMPLOYMENT"
    if ("fomc" in text or "federal funds" in text or "rate decision" in text
            or "bank rate" in text or "refinancing rate" in text
            or "policy rate" in text or "interest rate" in text):
        return "RATES"
    if "gdp" in text:
        return "GROWTH"
    if "retail sales" in text:
        return "CONSUMER"
    if "ism" in text or "pmi" in text:
        return "SURVEY"
    if "sentiment" in text or "confidence" in text:
        return "SURVEY"
    if "inflation" in text:
        return "CPI"
    return "OTHER"


def event_key(currency: str, title: str) -> tuple[str, str]:
    """Return (event_key, category) for a calendar row."""
    normalised = _normalise(title)
    slug = EXACT.get(normalised)
    if slug is None:
        slug = re.sub(r"\s+", "_", normalised).upper() or "UNKNOWN"
    ccy = (currency or "ALL").strip().upper()
    return f"{ccy}.{slug}", categorize(title)


def slug_of(key: str) -> str:
    return key.split(".", 1)[1] if "." in key else key
