"""Template for a risk team. Copy this file, then replace the mock functions with yours.

1. Import your own functions instead of the risk_desk ones.
2. Put each one in the category where users would look for it.
3. Write your desk's rules in desk_knowledge/ and approved scripts in scripts/.
"""
import os
from pathlib import Path

from pricing import calc_greeks_t, price_option_t
from quant_mcp.config import load_env_file
from quant_mcp.framework import MCPFramework
from risk_desk.analytics import (build_risk_factor, calculate_drawdown, calculate_historical_var,
                                 calculate_stress_pnl)
from risk_desk.market_data import (get_fx_rate, get_implied_volatility, get_interest_rate, get_latest_date, get_price_history,
                                   get_raw_price_feed, get_term_structure, list_curves)
from risk_desk.risk_metrics import (get_trader_pnl, get_trader_positions, get_trader_var, get_var_limit,
                                    list_traders)

ROOT = Path(__file__).resolve().parent
load_env_file(ROOT.parent / ".env")

TOOLS = {
    "risk_metrics": ("Official trader results: positions, P&L, VaR and limits as reported.",
                     [list_traders, get_trader_positions, get_trader_pnl, get_trader_var, get_var_limit]),
    "market_data": ("Prices: contract time series, term structures (forward curves), volatility, rates and FX.",
                    [get_latest_date, list_curves, get_price_history, get_term_structure, get_implied_volatility,
                     get_interest_rate, get_fx_rate, get_raw_price_feed]),
    "analytics/pricing": ("Option pricing and Greeks from inputs you supply.",
                          [price_option_t, calc_greeks_t]),
    "analytics/risk": ("Recalculated or what-if risk: VaR, stress tests and drawdown from supplied data.",
                       [calculate_historical_var, calculate_stress_pnl, calculate_drawdown]),
    "analytics/risk_factors": ("Construct returns and shocks from market data.",
                               [build_risk_factor]),
}

app = MCPFramework(
    "risk-desk",
    artifacts_dir=ROOT.parent / "artifacts",
    categories={category: description for category, (description, _) in TOOLS.items()},
    knowledge_dir=ROOT / "desk_knowledge",
    scripts_dir=ROOT / "scripts",
    # Optional traces: set QUANT_MCP_TRACE_EXPORTER to otlp or console.
    telemetry_setup="telemetry_config:configure" if os.getenv("QUANT_MCP_TRACE_EXPORTER") else None,
    # Replays prepared answers, so the example runs without an API key.
    model_factory="risk_desk.replay_model:build" if os.getenv("RISK_DESK_REPLAY") else None,
)
for category, (_, functions) in TOOLS.items():
    for function in functions:
        app.expose(function, category=category, read_only=True)

if __name__ == "__main__":
    app.run()
