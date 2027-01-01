"""Example for a risk team: categorised tools plus built-in and desk knowledge."""
from pathlib import Path

from pricing import calc_greeks_t, price_option_t
from quant_mcp.config import load_env_file
from quant_mcp.framework import MCPFramework
from risk_desk.analytics import build_risk_factor, calculate_drawdown, calculate_historical_var
from risk_desk.market_data import get_price_history, get_term_structure, list_curves
from risk_desk.risk_metrics import get_trader_pnl, get_trader_positions, get_trader_var, list_traders

ROOT = Path(__file__).resolve().parent
load_env_file(ROOT.parent / ".env")

TOOLS = {
    "risk_metrics": ("Official trader results: positions, P&L and VaR as reported.",
                     [list_traders, get_trader_positions, get_trader_pnl, get_trader_var]),
    "market_data": ("Prices: contract time series and term structures (forward curves).",
                    [list_curves, get_price_history, get_term_structure]),
    "analytics/pricing": ("Option pricing and Greeks from inputs you supply.",
                          [price_option_t, calc_greeks_t]),
    "analytics/risk": ("Recalculated or what-if risk: VaR and drawdown from supplied data.",
                       [calculate_historical_var, calculate_drawdown]),
    "analytics/risk_factors": ("Construct returns and shocks from market data.",
                               [build_risk_factor]),
}

app = MCPFramework(
    "risk-desk",
    artifacts_dir=ROOT.parent / "artifacts",
    categories={category: description for category, (description, _) in TOOLS.items()},
    knowledge_dir=ROOT / "desk_knowledge",
    scripts_dir=ROOT / "scripts",
)
for category, (_, functions) in TOOLS.items():
    for function in functions:
        app.expose(function, category=category, read_only=True)

if __name__ == "__main__":
    app.run()
