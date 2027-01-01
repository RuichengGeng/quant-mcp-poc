"""MOCK market data. Keep the signatures and docstrings; replace the bodies.

In a real project each function would query your market-data database or API. The
numbers here are random but repeatable, so every example gives the same answer.
"""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from math import cos, exp, log, pi
from random import Random

# unit, price on LAST_DAY, annual slope, daily volatility, winter premium, lot size, option volatility
CURVES = {
    "WTI": ("USD/bbl", 70.0, -0.04, 0.020, 0.0, 1_000, 0.32),
    "HENRY_HUB": ("USD/MMBtu", 3.5, 0.05, 0.035, 0.10, 10_000, 0.55),
    "TTF": ("EUR/MWh", 32.0, -0.03, 0.030, 0.15, 1, 0.50),
    "POWER_DE_BASE": ("EUR/MWh", 85.0, -0.02, 0.030, 0.08, 1, 0.45),
    "COPPER": ("USD/t", 9500.0, 0.01, 0.013, 0.0, 25, 0.21),
    "GOLD": ("USD/oz", 2600.0, 0.04, 0.009, 0.0, 100, 0.15),
}
FIRST_DAY, LAST_DAY = date(2025, 7, 1), date(2026, 12, 31)


@lru_cache
def _levels(curve: str) -> dict[date, float]:
    if curve not in CURVES:
        raise ValueError(f"Unknown curve {curve!r}; available: {', '.join(CURVES)}")
    base = level = CURVES[curve][1]
    volatility = CURVES[curve][3]
    random, levels, day = Random(curve), {}, FIRST_DAY
    while day <= LAST_DAY:
        if day.weekday() < 5:
            levels[day] = level
            level *= exp(random.gauss(0, volatility) - 0.01 * log(level / base))  # Pull back to base.
        day += timedelta(days=1)
    # Rescale the random path so that it ends at a realistic price.
    scale = CURVES[curve][1] / levels[LAST_DAY]
    return {day: price * scale for day, price in levels.items()}


def _slope(curve: str, contract_month: str) -> float:
    if len(contract_month) != 6 or not contract_month.isdigit() or not 1 <= int(contract_month[4:]) <= 12:
        raise ValueError("contract_month must be YYYYMM, for example 202703")
    months = (int(contract_month[:4]) - 2027) * 12 + int(contract_month[4:]) - 1
    if not 0 <= months < 24:
        raise ValueError("contract_month must be between 202701 and 202812")
    season = 1 + CURVES[curve][4] * cos(2 * pi * (months % 12) / 12)
    return exp(CURVES[curve][2] * months / 12) * season


def list_curves() -> list[dict]:
    """List the available commodity curves with their price units and futures lot sizes.

    Returns rows with curve, unit and lot_size, in the unit's volume (1,000 means
    1,000 bbl for WTI). Use the curve name in the other tools.
    """
    return [{"curve": name, "unit": values[0], "lot_size": values[5]} for name, values in CURVES.items()]


def month_name(contract_month: str) -> str:
    """Returned beside the code, so that a wrong contract is easy to notice."""
    return date(int(contract_month[:4]), int(contract_month[4:]), 1).strftime("%B %Y")


def get_latest_date() -> str:
    """Get the latest date (YYYY-MM-DD) that has prices, positions, P&L and VaR."""
    return LAST_DAY.isoformat()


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
    (YYYYMM), month (its name) and price in the curve's unit, nearest month first.
    """
    levels, day = _levels(curve), date.fromisoformat(as_of)
    if day not in levels:
        raise ValueError(f"No prices for {as_of}; use a weekday between {FIRST_DAY} and {LAST_DAY}")
    months = [f"{year}{month:02d}" for year in (2027, 2028) for month in range(1, 13)]
    return [{"contract_month": month, "month": month_name(month), "price": round(levels[day] * _slope(curve, month), 6)}
            for month in months]


def get_implied_volatility(curve: str, contract_month: str, as_of: str) -> dict:
    """Get the at-the-money implied volatility for options on one futures contract.

    Returns volatility as an annual decimal fraction (0.32 means 32%). This mock
    has no smile, so the same volatility applies to every strike.
    """
    get_price_history(curve, contract_month, as_of, as_of)  # Same argument checks.
    return {"curve": curve, "contract_month": contract_month, "month": month_name(contract_month),
            "volatility": CURVES[curve][6]}


def get_interest_rate(currency: str, as_of: str) -> float:
    """Get the continuously compounded annual risk-free rate as a decimal (0.04 means 4%).

    currency is USD or EUR. The mock curve is flat, so it applies to any maturity.
    """
    rates = {"USD": 0.04, "EUR": 0.02}
    if currency not in rates:
        raise ValueError(f"No rate for {currency!r}; available: {', '.join(rates)}")
    return rates[currency]


def get_fx_rate(pair: str, as_of: str) -> float:
    """Get a spot FX rate. EURUSD is the number of USD for one EUR."""
    if pair != "EURUSD":
        raise ValueError("Only EURUSD is available")
    return 1.08


def get_raw_price_feed(curve: str, contract_month: str, start_date: str, end_date: str) -> list[dict]:
    """Get UNCLEANED vendor prices, which can contain duplicates, zeros, unit errors and wrong order.

    Use get_price_history for normal analysis. Use this only to check or clean the
    vendor feed. Returns rows with date and price in the order they arrived.
    """
    rows = get_price_history(curve, contract_month, start_date, end_date)
    if len(rows) < 20:
        return rows
    rows[5]["price"] = 0.0                                          # Missing price sent as zero.
    rows[11]["price"] = round(rows[11]["price"] / 2204.62, 6)       # Sent per lb instead of per t.
    return rows[:8] + [dict(rows[7])] + rows[9:15] + [rows[8]] + rows[15:]  # A duplicate, and a late row.
