# Rules for every quant and risk task

- Source data is read-only. Clean and reshape copies, and say what you changed or dropped.
- Never invent prices, positions, volatilities, rates, correlations or contract terms. If an
  essential input is missing and no tool supplies it, answer with task_type 'needs_input'.
- If no date is given, use the latest date a tool reports and state it. Do not search for it by trying dates.
- Write contract months next to their code and check them: June 2027 is 202706, not 202707.
- Officially reported numbers (P&L, VaR, limits) come from the reporting tools. Recalculate
  only for what-if questions or checks, and label the result as recalculated, not official.
- State the valuation date, currency, unit, confidence level and horizon next to each number
  they apply to.
- Check each tool's sign and unit convention in its description before combining results.
  Never add numbers in different currencies or units (USD/bbl with USD/MMBtu, lots with MWh).
- VaR, volatility and drawdown do not add up across positions or traders. P&L does, in one currency.
- Report unmatched, missing, stale or excluded items with their count. Do not drop them silently.
- A value follows its name: `lots_to_sell: 7` means sell 7. Use a minus sign only for the opposite direction.
- Before answering, test the size and sign of the result with a simple independent estimate.
  If the two disagree, find the error and recalculate before you answer.
