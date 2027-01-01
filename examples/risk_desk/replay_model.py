"""A stand-in model that replays prepared code, so the examples run without an API key.

Everything else is real: the worker process, interpreter, tools, knowledge and
scripts. The code below also shows what good agent code looks like.
"""
from __future__ import annotations

from smolagents.models import ChatMessage, Model

from risk_desk.questions import QUESTIONS

FINISH = '''
final_answer({{"task_type": "{kind}", "summary": {summary}, "metrics": {metrics}, "assumptions": {assumptions}}})'''


def finish(summary: str, metrics: str = "{}", assumptions: str = '["All data is synthetic"]', kind: str = "analysis") -> str:
    return FINISH.format(kind=kind, summary=summary, metrics=metrics, assumptions=assumptions)


VAR_CHANGE_SCRIPT = '''
def run(trader: str, start_date: str, end_date: str) -> dict:
    before = get_trader_positions(trader, start_date)
    after = get_trader_positions(trader, end_date)
    old = calculate_historical_var(before, start_date)["var"]
    moved = calculate_historical_var(after, start_date)["var"]
    new = calculate_historical_var(after, end_date)["var"]
    return {"var_start": old, "var_end": new, "position_effect": moved - old, "market_effect": new - moved}
'''

STEPS = {
    "daily_summary": ['''import pandas as pd
rows = []
for trader in list_traders():
    pnl = sum(row["pnl"] for row in get_trader_pnl(trader, "2026-12-31", "2026-12-31"))
    var = get_trader_var(trader, "2026-12-31")["var"]
    limit = get_var_limit(trader)["limit"]
    rows.append({"trader": trader, "pnl": pnl, "var": var, "limit": limit, "limit_use": abs(var) / limit})
table = pd.DataFrame(rows)
print(table)''', '''breaches = sorted(table.loc[table["limit_use"] > 1, "trader"])
write_artifact(filename="daily_summary.csv", content=table.to_csv(index=False))''' + finish(
        'f"Total P&L {table.pnl.sum():,.0f} USD; over limit: {breaches}"',
        '{"total_pnl": table["pnl"].sum(), "worst_trader": table.loc[table["pnl"].idxmin(), "trader"], '
        '"var_breaches": breaches, "highest_limit_use": table["limit_use"].max()}')],

    "trader_review": ['print(read_knowledge("trader_review"))',
                      'review = trader_period_review("ALICE", "2026-10-01", "2026-12-31")\nprint(review)' + finish(
        'f"ALICE\'s Q4 P&L was {review[\'total_pnl\']:+,.0f} USD (script trader_period_review)"',
        '{key: review[key] for key in ["total_pnl", "max_drawdown", "closing_var"]}')],

    "var_change": ['print(read_knowledge("var_change"))', '''before = get_trader_positions("BEN", "2026-12-11")
after = get_trader_positions("BEN", "2026-12-31")
print(before, after)
old = calculate_historical_var(before, "2026-12-11")["var"]
moved = calculate_historical_var(after, "2026-12-11")["var"]
new = calculate_historical_var(after, "2026-12-31")["var"]
print(old, new, get_trader_var("BEN", "2026-12-11")["var"], get_trader_var("BEN", "2026-12-31")["var"])''',
                   f'''answer = {{"var_start": old, "var_end": new, "position_effect": moved - old, "market_effect": new - moved}}
print(save_script_draft(name="var_change_split", category="risk",
    description="Split a trader's VaR change between two dates into position and market effects.",
    use_when="why did VaR move, VaR up or down between two dates", not_for="several traders together",
    code={VAR_CHANGE_SCRIPT!r},
    arguments={{"trader": "BEN", "start_date": "2026-12-11", "end_date": "2026-12-31"}}, expected=answer))''' + finish(
        'f"Risk rose from {-old:,.0f} to {-new:,.0f} USD, because BEN\'s January gas position grew"', 'answer',
        '["All data is synthetic", "Positions are changed before the market; the other order splits differently"]')],

    "hedge_to_limit": ['''positions = get_trader_positions("CHLOE", "2026-12-31")
limit = get_var_limit("CHLOE")["limit"]
lot = [row["lot_size"] for row in list_curves() if row["curve"] == "COPPER"][0]
print(positions, limit, lot)''', '''lots = 0
var = calculate_historical_var(positions, "2026-12-31")["var"]
while abs(var) > limit:
    lots += 1
    hedge = {"curve": "COPPER", "contract_month": "202703", "delta": -lot * lots}
    var = calculate_historical_var(positions + [hedge], "2026-12-31")["var"]''' + finish(
        'f"Sell {lots} lots; what-if VaR is then {var:,.0f} USD against a limit of {limit:,.0f}"',
        '{"lots_to_sell": lots, "var_after": var}',
        '["All data is synthetic", "VaR after the hedge is recalculated, not official"]')],

    "curve_shape": ['print(read_knowledge("forward_curves"))', '''change = {}
for row in list_curves():
    curve = {point["contract_month"]: point["price"] for point in get_term_structure(row["curve"], "2026-12-31")}
    change[row["curve"]] = curve["202801"] / curve["202701"] - 1
print(change)''' + finish('"Shape from January 2027 to January 2028"', '''{
    "contango": sorted([c for c in change if change[c] > 0]),
    "backwardation": sorted([c for c in change if change[c] < 0]),
    "steepest_curve": max(change, key=lambda c: abs(change[c]))}''')],

    "option_premium": ['print(read_knowledge("black_scholes"))\nprint(describe_tool("price_option_t"))',
                       '''future = get_price_history("WTI", "202706", "2026-12-31", "2026-12-31")[0]["price"]
vol = get_implied_volatility("WTI", "202706", "2026-12-31")["volatility"]
rate = get_interest_rate("USD", "2026-12-31")
# An option on a future: dividend_yield = rate turns the spot formula into Black-76.
inputs = dict(option_type="call", spot=future, strike=75, time_to_expiry=0.4, volatility=vol, rate=rate, dividend_yield=rate)
price, delta = price_option_t(**inputs), calc_greeks_t(**inputs)["delta"]
print(future, vol, price, delta)''' + finish(
        'f"Premium {price:.2f} USD/bbl; buy futures to hedge the short calls"',
        '{"premium_usd": price * 200 * 1000, "futures_lots_to_buy": round(delta * 200)}',
        '["All data is synthetic", "Black-76, at-the-money volatility without a smile"]')],

    "stress_test": ['''shocks = {"WTI": -0.20, "HENRY_HUB": 0.30, "COPPER": -0.10, "GOLD": 0.05}
pnl = {}
for trader in list_traders():
    rows = calculate_stress_pnl(get_trader_positions(trader, "2026-12-31"), "2026-12-31", shocks)["rows"]
    assert {row["currency"] for row in rows} == {"USD"}
    pnl[trader] = sum(row["pnl"] for row in rows)
print(pnl)
worst = min(pnl, key=pnl.get)''' + finish(
        'f"The scenario makes {sum(pnl.values()):,.0f} USD; worst is {worst}"',
        '{"total_stress_pnl": sum(pnl.values()), "worst_trader": worst, "worst_trader_pnl": pnl[worst]}')],

    "spark_spread": ['print(read_knowledge("power"))', '''import pandas as pd
def curve(name):
    return pd.DataFrame(get_term_structure(name, "2026-12-31")).set_index("contract_month")["price"]
table = pd.DataFrame({"power": curve("POWER_DE_BASE"), "gas": curve("TTF")}).loc["202701":"202712"]
table["spark"] = table["power"] - table["gas"] / 0.5
table["hours"] = pd.to_datetime(table.index, format="%Y%m").days_in_month * 24
margin = (table["spark"] * table["hours"] * 100).sum()
fx = get_fx_rate("EURUSD", "2026-12-31")
print(table.round(2))''' + finish(
        'f"2027 gross margin is {margin:,.0f} EUR before carbon and other costs"',
        '{"average_spark_eur": table["spark"].mean(), "margin_eur": margin, "margin_usd": margin * fx}')],

    "clean_feed": ['''import numpy as np
import pandas as pd
raw = pd.DataFrame(get_raw_price_feed("COPPER", "202703", "2026-07-01", "2026-12-31"))
print(raw.describe(), raw["date"].is_monotonic_increasing, raw.duplicated().sum())''', '''unique = raw.drop_duplicates()
middle = unique["price"].median()
good = unique[(unique["price"] > 0) & ((unique["price"] / middle - 1).abs() <= 0.5)].sort_values("date")
returns = np.log(good["price"]).diff().dropna()''' + finish(
        'f"Kept {len(good)} of {len(raw)} rows"',
        '{"duplicates_removed": len(raw) - len(unique), "bad_prices_removed": len(unique) - len(good), '
        '"annual_volatility": returns.std() * np.sqrt(252)}',
        '["All data is synthetic", "Removed days leave one return that spans two days"]')],

    "missing_input": [finish('"Please give me the strike, the option expiry date and the quantity in lots."',
                             assumptions="[]", kind="needs_input")],

    "explain_var": ['print(read_knowledge("value_at_risk"))', finish(
        '"On about 1 trading day in 20 the loss is expected to be larger than 1 million USD. It does not say how '
        'large that loss could be, and it is not the maximum loss."', assumptions="[]", kind="no_action")],
}


class ReplayModel(Model):
    def __init__(self):
        super().__init__(model_id="replay")
        self.step = 0

    def generate(self, messages, stop_sequences=None, **kwargs):
        if stop_sequences == ["<end_plan>"]:
            return ChatMessage(role="assistant", content="Read the relevant knowledge, call the tools, check, answer.")
        question = next((q for q in QUESTIONS if q.prompt in _text(messages)), None)
        if question is None:
            code = finish('"Replay mode only knows the prepared questions. Configure a model to ask your own."',
                          assumptions="[]", kind="unsupported")
        else:
            code = STEPS[question.id][min(self.step, len(STEPS[question.id]) - 1)]
        self.step += 1
        return ChatMessage(role="assistant", content=f"<code>\n{code.strip()}\n</code>")


def _text(messages) -> str:
    parts = []
    for message in messages:
        content = message.content if hasattr(message, "content") else message["content"]
        parts += [content] if isinstance(content, str) else [part.get("text", "") for part in content or []]
    return "\n".join(parts)


def build(timeout_seconds: int) -> ReplayModel:
    return ReplayModel()
