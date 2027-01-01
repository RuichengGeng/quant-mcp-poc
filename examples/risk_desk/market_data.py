"""Synthetic market data: replace these bodies with your own data access."""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from math import exp
from random import Random

# unit, price level, annual slope of the curve, daily volatility
CURVES = {
    "WTI": ("USD/bbl", 70.0, -0.04, 0.020),
    "HENRY_HUB": ("USD/MMBtu", 3.5, 0.05, 0.035),
    "POWER_DE_BASE": ("EUR/MWh", 85.0, -0.02, 0.030),
    "COPPER": ("USD/t", 9500.0, 0.01, 0.013),
    "GOLD": ("USD/oz", 2600.0, 0.04, 0.009),
}
FIRST_DAY, LAST_DAY = date(2025, 7, 1), date(2026, 12, 31)


@lru_cache
def _levels(curve: str) -> dict[date, float]:
    if curve not in CURVES:
        raise ValueError(f"Unknown curve {curve!r}; available: {', '.join(CURVES)}")
    _, level, _, volatility = CURVES[curve]
    random, levels, day = Random(curve), {}, FIRST_DAY
    while day <= LAST_DAY:
        if day.weekday() < 5:
            levels[day] = level
            level *= exp(random.gauss(0, volatility))
        day += timedelta(days=1)
    return levels


def _slope(curve: str, contract_month: str) -> float:
    if len(contract_month) != 6 or not contract_month.isdigit() or not 1 <= int(contract_month[4:]) <= 12:
        raise ValueError("contract_month must be YYYYMM, for example 202703")
    months = (int(contract_month[:4]) - 2027) * 12 + int(contract_month[4:]) - 1
    if not 0 <= months < 24:
        raise ValueError("contract_month must be between 202701 and 202812")
    return exp(CURVES[curve][2] * months / 12)


def list_curves() -> list[dict]:
    """List the available commodity curves with their price units.

    Returns rows with curve and unit. Use the curve name in the other tools.
    """
    return [{"curve": name, "unit": values[0]} for name, values in CURVES.items()]


def get_price_history(curve: str, contract_month: str, start_date: str, end_date: str) -> list[dict]:
    """Get the daily settlement time series for one futures contract.

    contract_month is YYYYMM. Dates are YYYY-MM-DD and inclusive. Every price
    belongs to the same contract, so returns contain no roll gaps.
    Returns rows with date and price, oldest first, in the curve's unit.
    """
    levels, slope = _levels(curve), _slope(curve, contract_month)
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    return [{"date": day.isoformat(), "price": round(level * slope, 6)}
            for day, level in levels.items() if start <= day <= end]


def get_term_structure(curve: str, as_of: str) -> list[dict]:
    """Get the forward curve (term structure) on one date for 24 contract months.

    as_of is a YYYY-MM-DD business day. Returns rows with contract_month
    (YYYYMM) and price in the curve's unit, nearest month first.
    """
    levels, day = _levels(curve), date.fromisoformat(as_of)
    if day not in levels:
        raise ValueError(f"No prices for {as_of}; use a weekday between {FIRST_DAY} and {LAST_DAY}")
    months = [f"{year}{month:02d}" for year in (2027, 2028) for month in range(1, 13)]
    return [{"contract_month": month, "price": round(levels[day] * _slope(curve, month), 6)} for month in months]
