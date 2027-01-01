from math import exp, log, sqrt

import pytest

from pricing import price_option_t
from risk_desk.analytics import Position, build_risk_factor, calculate_drawdown, calculate_historical_var
from risk_desk.market_data import get_price_history, get_term_structure
from risk_desk.risk_metrics import get_trader_pnl, get_trader_var

AS_OF = "2026-12-31"


def test_market_data_is_repeatable_and_consistent_across_tools():
    curve = {row["contract_month"]: row["price"] for row in get_term_structure("WTI", AS_OF)}
    assert len(curve) == 24
    assert curve["202703"] == get_price_history("WTI", "202703", AS_OF, AS_OF)[0]["price"]
    assert curve["202701"] > curve["202812"]  # Backwardated by construction.


def test_historical_var_matches_an_independent_calculation():
    numpy = pytest.importorskip("numpy")
    shocks = [row["shock"] for row in build_risk_factor("WTI", "202703", AS_OF)]
    price = get_price_history("WTI", "202703", AS_OF, AS_OF)[0]["price"]
    result = calculate_historical_var([Position(curve="WTI", contract_month="202703", delta=1000)], AS_OF)
    assert result["scenarios"] == 250
    assert result["var"] == pytest.approx(numpy.quantile(numpy.array(shocks) * 1000 * price, 0.05))
    # Close to the parametric estimate quoted in the VaR knowledge file.
    assert result["var"] == pytest.approx(-1.645 * 0.02 * 1000 * price, rel=0.25)


def test_offsetting_positions_diversify_and_mixed_currencies_are_rejected():
    assert -5_000 * 70 * 0.04 * 10 < get_trader_var("ALICE", AS_OF)["var"] < 0
    with pytest.raises(ValueError, match="currencies"):
        calculate_historical_var([Position(curve="WTI", contract_month="202703", delta=1),
                                  Position(curve="POWER_DE_BASE", contract_month="202703", delta=1)], AS_OF)


def test_drawdown_counts_losses_from_the_start_and_finds_dates():
    assert calculate_drawdown([10, -4, -8, 20, -5]) == {"max_drawdown": -12, "peak_index": 0, "trough_index": 2}
    assert calculate_drawdown([-3, -2, 4]) == {"max_drawdown": -5, "peak_index": -1, "trough_index": 1}
    assert calculate_drawdown([1, 2])["max_drawdown"] == 0


def test_pnl_includes_the_first_day_of_the_period():
    assert [row["date"] for row in get_trader_pnl("BEN", "2026-12-28", AS_OF)] == [
        "2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"]


def test_black_76_recipe_in_the_knowledge_file():
    """Spot form with S=F and q=r equals Black-76, and the quick checks hold."""
    from scipy.stats import norm

    forward, strike, time, vol, rate = 72.0, 70.0, 0.5, 0.3, 0.04
    d1 = (log(forward / strike) + vol**2 * time / 2) / (vol * sqrt(time))
    black = exp(-rate * time) * (forward * norm.cdf(d1) - strike * norm.cdf(d1 - vol * sqrt(time)))
    call, put = (price_option_t(kind, forward, strike, time, vol, rate, dividend_yield=rate) for kind in ("call", "put"))
    assert call == pytest.approx(black)
    assert call - put == pytest.approx(exp(-rate * time) * (forward - strike))
    at_the_money = price_option_t("call", 72, 72, time, vol, rate, dividend_yield=rate)
    assert at_the_money == pytest.approx(0.4 * 72 * vol * sqrt(time) * exp(-rate * time), rel=0.02)
