"""MOCK trader results: stand-ins for your official position, P&L and risk system."""
from __future__ import annotations

from datetime import date, timedelta

from risk_desk.analytics import Position, calculate_historical_var
from risk_desk.market_data import get_price_history

# Trader: curve, contract month, delta. BEN changes his book on CHANGE_DAY.
CHANGE_DAY = "2026-12-16"
BEN_BEFORE = [("HENRY_HUB", "202701", 500_000), ("HENRY_HUB", "202704", -500_000)]
LIMITS = {"ALICE": 40_000, "BEN": 90_000, "CHLOE": 100_000}
BOOKS = {
    "ALICE": [("WTI", "202703", 50_000), ("WTI", "202712", -40_000)],
    "BEN": [("HENRY_HUB", "202701", 800_000), ("HENRY_HUB", "202704", -500_000)],
    "CHLOE": [("COPPER", "202703", 600), ("GOLD", "202704", -1_500)],
}


def _book(trader: str, as_of: str):
    if trader not in BOOKS:
        raise ValueError(f"Unknown trader {trader!r}; available: {', '.join(BOOKS)}")
    return BEN_BEFORE if trader == "BEN" and as_of < CHANGE_DAY else BOOKS[trader]


def list_traders() -> list[str]:
    """List the traders that have positions, P&L and VaR."""
    return list(BOOKS)


def get_trader_positions(trader: str, as_of: str) -> list[dict]:
    """Get a trader's official end-of-day positions on one date (YYYY-MM-DD).

    Returns rows with curve, contract_month (YYYYMM) and delta in units of the
    underlying (bbl, MMBtu, t or oz). Negative is short.
    """
    return [{"curve": curve, "contract_month": month, "delta": delta} for curve, month, delta in _book(trader, as_of)]


def _day_pairs(start: str, end: str) -> list[tuple[str, str]]:
    days = [row["date"] for row in get_price_history("WTI", "202701", start, end)]
    return list(zip(days, days[1:]))


def get_trader_pnl(trader: str, start_date: str, end_date: str) -> list[dict]:
    """Get a trader's official daily P&L in USD between two inclusive dates.

    Dates are YYYY-MM-DD. Returns rows with date and pnl, oldest first. Daily
    amounts are not cumulative; sum them for a period total.
    """
    before = (date.fromisoformat(start_date) - timedelta(days=7)).isoformat()
    pnl: dict[str, float] = {}
    prices = {}
    for old, new in _day_pairs(before, end_date):
        if new < start_date:
            continue
        for curve, month, delta in _book(trader, old):  # Yesterday's positions earn today's move.
            if (curve, month) not in prices:
                prices[curve, month] = {row["date"]: row["price"]
                                        for row in get_price_history(curve, month, before, end_date)}
            series = prices[curve, month]
            pnl[new] = pnl.get(new, 0.0) + delta * (series[new] - series[old])
    return [{"date": day, "pnl": round(amount, 2)} for day, amount in sorted(pnl.items())]


def get_trader_var(trader: str, as_of: str) -> dict:
    """Get a trader's official 1-day 95% historical VaR in USD on a date.

    as_of is a YYYY-MM-DD business day. Returns var (negative means a loss), currency,
    confidence, scenarios and nearest_scenario.
    """
    positions = [Position(curve=curve, contract_month=month, delta=delta) for curve, month, delta in _book(trader, as_of)]
    return {"trader": trader, "as_of": as_of, **calculate_historical_var(positions, as_of)}


def get_var_limit(trader: str) -> dict:
    """Get a trader's approved limit for 1-day 95% VaR.

    Returns trader, limit and currency. limit is a POSITIVE amount in USD. VaR is negative, so a breach means
    that the size of the VaR, abs(var), is larger than limit.
    """
    _book(trader, CHANGE_DAY)
    return {"trader": trader, "limit": LIMITS[trader], "currency": "USD"}
