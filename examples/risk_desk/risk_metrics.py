"""Synthetic trader results: stand-ins for your official risk and P&L system."""
from __future__ import annotations

from datetime import date, timedelta

from risk_desk.analytics import Position, calculate_historical_var
from risk_desk.market_data import get_price_history

BOOKS = {
    "ALICE": [("WTI", "202703", 50_000), ("WTI", "202712", -40_000)],
    "BEN": [("HENRY_HUB", "202701", 800_000), ("HENRY_HUB", "202704", -500_000)],
    "CHLOE": [("COPPER", "202703", 600), ("GOLD", "202704", -1_500)],
}


def _book(trader: str):
    if trader not in BOOKS:
        raise ValueError(f"Unknown trader {trader!r}; available: {', '.join(BOOKS)}")
    return BOOKS[trader]


def list_traders() -> list[str]:
    """List the traders that have positions, P&L and VaR."""
    return list(BOOKS)


def get_trader_positions(trader: str) -> list[dict]:
    """Get a trader's positions, which stay constant in this example.

    Returns rows with curve, contract_month (YYYYMM) and delta in units of the
    underlying (bbl, MMBtu, t or oz). Negative is short.
    """
    return [{"curve": curve, "contract_month": month, "delta": delta} for curve, month, delta in _book(trader)]


def get_trader_pnl(trader: str, start_date: str, end_date: str) -> list[dict]:
    """Get a trader's official daily P&L in USD between two inclusive dates.

    Dates are YYYY-MM-DD. Returns rows with date and pnl, oldest first. Daily
    amounts are not cumulative; sum them for a period total.
    """
    before = (date.fromisoformat(start_date) - timedelta(days=7)).isoformat()
    pnl: dict[str, float] = {}
    for curve, month, delta in _book(trader):
        prices = get_price_history(curve, month, before, end_date)
        for old, new in zip(prices, prices[1:]):
            if new["date"] >= start_date:
                pnl[new["date"]] = pnl.get(new["date"], 0.0) + delta * (new["price"] - old["price"])
    return [{"date": day, "pnl": round(amount, 2)} for day, amount in sorted(pnl.items())]


def get_trader_var(trader: str, as_of: str) -> dict:
    """Get a trader's official 1-day 95% historical VaR in USD on a date.

    as_of is a YYYY-MM-DD business day. Negative VaR means a loss.
    """
    positions = [Position(curve=curve, contract_month=month, delta=delta) for curve, month, delta in _book(trader)]
    return {"trader": trader, "as_of": as_of, **calculate_historical_var(positions, as_of)}
