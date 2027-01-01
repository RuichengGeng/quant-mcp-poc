---
description: Use for trader or desk P&L, P&L explain or attribution, drawdown, hit ratio or risk-adjusted performance.
---
# P&L and drawdown

## P&L
- Ask which P&L is meant: daily, month-to-date, year-to-date or since inception; realised, unrealised
  or total; before or after fees and funding.
- MTD and YTD reset at period start. Do not sum MTD numbers across days.
- Daily P&L = value change of yesterday's positions + new-deal P&L + cash flows, fees and carry.

**P&L explain** for yesterday's positions:
`delta*dS + 0.5*gamma*dS^2 + vega*dVol + theta*dt + rho*dr + cross terms + unexplained`
- Use start-of-day Greeks with the move over the same day, in matching units.
- Always show the unexplained amount. A large one suggests missing trades, bad marks, stale vols or
  a move too large for Greeks.

## Drawdown
Use cumulative P&L ordered by date:
1. `peak_t = max(start, cumulative P&L up to t)`, where start is 0 for a period that begins flat.
2. `drawdown_t = cumulative_t - peak_t`, zero or negative.
3. Maximum drawdown is the lowest drawdown_t. Report its amount with the peak date, trough date and
   recovery date, or "not recovered".

Report in currency. A percentage needs an agreed capital base: dividing by peak P&L is misleading when
the peak is small. Maximum drawdown depends on the period, so always state it.
Portfolio drawdown must use summed P&L. Traders' separate drawdowns happen on different dates and do not add.

## Performance
- Sharpe-like ratio on P&L: `mean(daily P&L) / stdev(daily P&L) * sqrt(252)`. Few days make it unreliable.
- P&L divided by average VaR compares use of risk. Use the same VaR settings for everyone.
- Fill in zero-P&L days only if they were real trading days, not missing data.
