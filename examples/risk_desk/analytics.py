"""Simplified quant analytics: stand-ins for your own pricing and risk library."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel

from risk_desk.market_data import get_price_history


class Position(BaseModel):
    curve: str
    contract_month: str
    delta: float  # Units of the underlying (bbl, MMBtu, MWh, t, oz), negative when short.


def build_risk_factor(curve: str, contract_month: str, as_of: str, window: int = 250,
                      return_type: Literal["relative", "absolute"] = "relative") -> list[dict]:
    """Construct a risk factor: daily shocks for one contract up to a date.

    window is the number of shocks, ending on as_of. relative is P1/P0 - 1;
    absolute is P1 - P0 in price units. Returns rows with date and shock.
    """
    start = date.fromisoformat(as_of) - timedelta(days=window * 2 + 10)
    prices = get_price_history(curve, contract_month, start.isoformat(), as_of)[-(window + 1):]
    if len(prices) < window + 1:
        raise ValueError(f"Only {max(0, len(prices) - 1)} shocks are available up to {as_of}; reduce window")
    return [{"date": new["date"],
             "shock": new["price"] / old["price"] - 1 if return_type == "relative" else new["price"] - old["price"]}
            for old, new in zip(prices, prices[1:])]


def calculate_historical_var(positions: list[Position], as_of: str, confidence: float = 0.95,
                             window: int = 250) -> dict:
    """Calculate 1-day historical VaR for any list of positions (what-if).

    as_of selects the prices and scenarios only. Positions may come from another date,
    so end-date positions with a start-date as_of show the effect of a position change.
    Each position has curve, contract_month (YYYYMM) and delta in units of the
    underlying. Uses relative shocks on the as_of price and delta P&L only, so
    option gamma and vega are not included. All curves must share one currency.
    Negative VaR means a loss. Returns var, currency, scenarios, and the
    date of the scenario nearest to the VaR.
    """
    from risk_desk.market_data import CURVES

    if not 0.5 < confidence < 1:
        raise ValueError("confidence must be a fraction between 0.5 and 1, for example 0.95")
    unknown = {position.curve for position in positions} - set(CURVES)
    if unknown or not positions:
        raise ValueError(f"Unknown curves: {sorted(unknown)}" if unknown else "positions must not be empty")
    currencies = {CURVES[position.curve][0].split("/")[0] for position in positions}
    if len(currencies) > 1:
        raise ValueError(f"Positions mix currencies {sorted(currencies)}; convert or calculate separately")
    pnl: dict[str, float] = {}
    for position in positions:
        price = get_price_history(position.curve, position.contract_month, as_of, as_of)[0]["price"]
        for row in build_risk_factor(position.curve, position.contract_month, as_of, window):
            pnl[row["date"]] = pnl.get(row["date"], 0.0) + position.delta * price * row["shock"]
    ordered = sorted(pnl.items(), key=lambda item: item[1])
    place = (1 - confidence) * (len(ordered) - 1)
    low = int(place)
    high = min(low + 1, len(ordered) - 1)
    var = ordered[low][1] + (ordered[high][1] - ordered[low][1]) * (place - low)
    return {"var": var, "currency": currencies.pop(), "confidence": confidence,
            "scenarios": len(ordered), "nearest_scenario": ordered[round(place)][0]}


def calculate_stress_pnl(positions: list[Position], as_of: str, shocks: dict[str, float]) -> list[dict]:
    """Calculate the P&L of a price stress scenario from position deltas.

    shocks maps each curve to a relative move applied to all its contract months:
    {"WTI": -0.2} means WTI falls 20%. Curves without a shock do not move. Option
    gamma is not included. Returns rows with curve, contract_month, currency and
    pnl. P&L is in each curve's currency, so convert before adding.
    """
    from risk_desk.market_data import CURVES

    unknown = set(shocks) - set(CURVES)
    if unknown:
        raise ValueError(f"Unknown curves in shocks: {sorted(unknown)}")
    return [{
        "curve": position.curve, "contract_month": position.contract_month,
        "currency": CURVES[position.curve][0].split("/")[0],
        "pnl": position.delta * shocks.get(position.curve, 0.0)
        * get_price_history(position.curve, position.contract_month, as_of, as_of)[0]["price"],
    } for position in positions]


def calculate_drawdown(pnl: list[float]) -> dict:
    """Calculate maximum drawdown from daily P&L amounts ordered by date.

    The period starts flat at zero. Returns max_drawdown (zero or negative, same
    currency as the input) with peak_index and trough_index into the input list;
    peak_index is -1 when the peak is the starting point.
    """
    total = peak = worst = 0.0
    peak_at = worst_peak = worst_at = -1
    for index, amount in enumerate(pnl):
        total += amount
        if total > peak:
            peak, peak_at = total, index
        if total - peak < worst:
            worst, worst_peak, worst_at = total - peak, peak_at, index
    return {"max_drawdown": worst, "peak_index": worst_peak, "trough_index": worst_at}
