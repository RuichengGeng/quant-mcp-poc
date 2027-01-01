"""Common trading-company risk questions, each with an independently calculated answer.

Add your own by appending a Question. ``expected`` is ordinary Python that calls
your functions directly, so it checks the agent's answer without using an AI.
"""
from __future__ import annotations

import math
from calendar import monthrange
from dataclasses import dataclass
from statistics import mean, median, stdev
from typing import Callable

from pricing import calc_greeks_t, price_option_t
from risk_desk import analytics, market_data, risk_metrics

AS_OF = "2026-12-31"


@dataclass(frozen=True)
class Question:
    id: str
    title: str
    prompt: str
    expected: Callable[[], dict] = dict  # Metric name -> value; empty when no numbers are due.
    task_type: str = "analysis"
    save_script: bool = False


def _positions(trader: str, as_of: str) -> list[analytics.Position]:
    return [analytics.Position(**row) for row in risk_metrics.get_trader_positions(trader, as_of)]


def _price(curve: str, month: str) -> float:
    return market_data.get_price_history(curve, month, AS_OF, AS_OF)[0]["price"]


def daily_summary() -> dict:
    pnl = {t: sum(r["pnl"] for r in risk_metrics.get_trader_pnl(t, AS_OF, AS_OF)) for t in risk_metrics.BOOKS}
    used = {t: -risk_metrics.get_trader_var(t, AS_OF)["var"] / risk_metrics.LIMITS[t] for t in pnl}
    return {"total_pnl": sum(pnl.values()), "worst_trader": min(pnl, key=pnl.get),
            "var_breaches": sorted(t for t in used if used[t] > 1), "highest_limit_use": max(used.values())}


def trader_review() -> dict:
    pnl = [r["pnl"] for r in risk_metrics.get_trader_pnl("ALICE", "2026-10-01", AS_OF)]
    return {"total_pnl": sum(pnl), "max_drawdown": analytics.calculate_drawdown(pnl)["max_drawdown"],
            "closing_var": risk_metrics.get_trader_var("ALICE", AS_OF)["var"]}


def var_change() -> dict:
    start = "2026-12-11"
    before, after = _positions("BEN", start), _positions("BEN", AS_OF)
    old = analytics.calculate_historical_var(before, start)["var"]
    moved = analytics.calculate_historical_var(after, start)["var"]
    new = analytics.calculate_historical_var(after, AS_OF)["var"]
    return {"var_start": old, "var_end": new, "position_effect": moved - old, "market_effect": new - moved}


def hedge_to_limit() -> dict:
    lots, book = 0, _positions("CHLOE", AS_OF)
    while True:
        hedge = analytics.Position(curve="COPPER", contract_month="202703", delta=-25.0 * lots)
        var = analytics.calculate_historical_var([*book, hedge], AS_OF)["var"]
        if abs(var) <= risk_metrics.LIMITS["CHLOE"]:
            return {"lots_to_sell": lots, "var_after": var}
        lots += 1


def curve_shape() -> dict:
    change = {curve: _price(curve, "202801") / _price(curve, "202701") - 1 for curve in market_data.CURVES}
    return {"contango": sorted(c for c in change if change[c] > 0),
            "backwardation": sorted(c for c in change if change[c] < 0),
            "steepest_curve": max(change, key=lambda curve: abs(change[curve]))}


def option_premium() -> dict:
    inputs = ("call", _price("WTI", "202706"), 75, 0.4, 0.32, 0.04, 0.04)  # Black-76: dividend yield = rate.
    return {"premium_usd": price_option_t(*inputs) * 200_000,
            "futures_lots_to_buy": round(calc_greeks_t(*inputs)["delta"] * 200)}


def stress_test() -> dict:
    shocks = {"WTI": -0.20, "HENRY_HUB": 0.30, "COPPER": -0.10, "GOLD": 0.05}
    pnl = {trader: sum(p.delta * _price(p.curve, p.contract_month) * shocks[p.curve] for p in _positions(trader, AS_OF))
           for trader in risk_metrics.BOOKS}
    return {"total_stress_pnl": sum(pnl.values()), "worst_trader": min(pnl, key=pnl.get),
            "worst_trader_pnl": min(pnl.values())}


def spark_spread() -> dict:
    months = [f"2027{m:02d}" for m in range(1, 13)]
    spark = [_price("POWER_DE_BASE", m) - _price("TTF", m) / 0.5 for m in months]
    margin = sum(s * 100 * 24 * monthrange(2027, i + 1)[1] for i, s in enumerate(spark))
    return {"average_spark_eur": mean(spark), "margin_eur": margin, "margin_usd": margin * 1.08}


def clean_feed() -> dict:
    raw = market_data.get_raw_price_feed("COPPER", "202703", "2026-07-01", AS_OF)
    unique = {(row["date"], row["price"]) for row in raw}
    middle = median(price for _, price in unique)
    good = [price for _, price in sorted(unique) if price > 0 and abs(price / middle - 1) <= 0.5]
    returns = [math.log(new / old) for old, new in zip(good, good[1:])]
    return {"duplicates_removed": len(raw) - len(unique), "bad_prices_removed": len(unique) - len(good),
            "annual_volatility": stdev(returns) * math.sqrt(252)}


QUESTIONS = [
    Question("daily_summary", "Morning risk summary",
             "Give me the risk summary for all traders on 2026-12-31: P&L for that day, VaR against limit, and any "
             "limit breaches. Report metrics total_pnl, worst_trader, var_breaches (list of names) and "
             "highest_limit_use (fraction of the limit).", daily_summary),
    Question("trader_review", "Quarterly trader review",
             "Review trader ALICE for the fourth quarter of 2026. Report metrics total_pnl, max_drawdown and "
             "closing_var.", trader_review),
    Question("var_change", "Why did VaR move? (also saves a script)",
             "Why did BEN's VaR change between 2026-12-11 and 2026-12-31? Split it into a position effect first and "
             "then a market effect. Report metrics var_start, var_end, position_effect and market_effect.",
             var_change, save_script=True),
    Question("hedge_to_limit", "Hedge back inside the limit",
             "CHLOE is over her VaR limit on 2026-12-31. What is the smallest whole number of March 2027 copper lots "
             "she must sell to be within it? Report metrics lots_to_sell and var_after.", hedge_to_limit),
    Question("curve_shape", "Contango or backwardation?",
             "Which commodity curves are in contango and which in backwardation on 2026-12-31? Compare January 2027 "
             "with January 2028 so that seasonality does not matter. Report metrics contango, backwardation (sorted "
             "lists of curve names) and steepest_curve (name of the curve with the largest relative difference).", curve_shape),
    Question("option_premium", "Price and hedge an option",
             "We sell 200 lots of European calls on June 2027 WTI futures, strike 75, with exactly 0.4 years to option "
             "expiry. Use market data from 2026-12-31. What premium do we receive in total, and how many futures lots "
             "hedge the delta? Report metrics premium_usd and futures_lots_to_buy (rounded).", option_premium),
    Question("stress_test", "Stress test",
             "On 2026-12-31 positions, what if WTI falls 20%, Henry Hub rises 30%, copper falls 10% and gold rises 5%? "
             "Report metrics total_stress_pnl, worst_trader and worst_trader_pnl in USD.", stress_test),
    Question("spark_spread", "Gas plant margin",
             "Estimate the 2027 gross margin of a 100 MW gas plant in Germany with 50% efficiency that runs every hour. "
             "Use baseload power and TTF gas forwards from 2026-12-31, and ignore carbon and clock changes. Report "
             "metrics average_spark_eur (simple average of the 12 months, EUR/MWh), margin_eur and margin_usd.",
             spark_spread),
    Question("clean_feed", "Clean a bad price feed",
             "Clean the raw vendor feed for March 2027 copper from 2026-07-01 to 2026-12-31. Remove exact duplicates, "
             "then prices that are zero or more than 50% away from the median. Then calculate annualised volatility "
             "from log returns between the remaining consecutive rows (sample standard deviation, 252 days). Report "
             "metrics duplicates_removed, bad_prices_removed and annual_volatility.", clean_feed),
    Question("missing_input", "Incomplete request",
             "Price a call option on March 2027 WTI for me.", task_type="needs_input"),
    Question("explain_var", "Explain a concept",
             "What does a 1-day 95% VaR of 1 million USD mean, and what does it not tell me?", task_type="no_action"),
]


def check(question: Question, result: dict) -> list[str]:
    """Return the problems in a run_coding_task result; an empty list means correct."""
    if result.get("task_type") != question.task_type:
        return [f"task_type is {result.get('task_type')}, expected {question.task_type}: {result.get('summary')}"]
    problems = []
    for name, expected in question.expected().items():
        actual = result["metrics"].get(name)
        if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
            correct = math.isclose(actual, expected, rel_tol=1e-3, abs_tol=1e-3)  # Allow rounding for display.
        else:
            correct = actual == expected
        if not correct:
            problems.append(f"{name} is {actual!r}, expected {expected!r}")
    return problems
