"""
category: risk
description: Review one trader over a period: total P&L, worst day, maximum drawdown, closing VaR and VaR exceptions.
use_when: trader review, trader summary, how did a trader perform in a month or quarter
not_for: desk totals across several traders, or explaining why VaR changed
"""
import pandas as pd


def run(trader: str, start_date: str, end_date: str) -> dict:
    pnl = pd.DataFrame(get_trader_pnl(trader, start_date, end_date))
    drawdown = calculate_drawdown(pnl["pnl"].tolist())
    worst = pnl.loc[pnl["pnl"].idxmin()]
    # VaR is negative P&L, so an exception is a day below it.
    var = get_trader_var(trader, pnl["date"].iloc[-1])
    return {
        "trader": trader,
        "days": len(pnl),
        "total_pnl": pnl["pnl"].sum(),
        "worst_day": {"date": worst["date"], "pnl": worst["pnl"]},
        "max_drawdown": drawdown["max_drawdown"],
        "closing_var": var["var"],
        "days_worse_than_closing_var": (pnl["pnl"] < var["var"]).sum(),
        "currency": var["currency"],
    }
