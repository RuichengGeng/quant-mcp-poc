---
description: Use when building or cleaning risk factors, returns, shocks, volatility or correlation from market data.
---
# Building risk factors

A risk factor is a market variable whose moves drive P&L, such as a curve at a fixed tenor.

1. **Choose the tenor basis.** A fixed contract (Dec-27) ages toward expiry. A nearby contract (M1)
   jumps when it rolls. A constant maturity point interpolates between contracts. Map each position
   to a factor with similar time to delivery.
2. **Clean a copy.** Sort by date, remove exact duplicates, and report conflicting ones. Look for
   missing days, zeros, repeated stale prices, and unit or currency changes.
3. **Roll correctly.** Calculate each return from two prices of the same contract, then join the
   returns. Never take a return across two contracts: the roll gap is not P&L.
4. **Choose the return type.**
   - relative `P1/P0 - 1`: normal choice for positive outright prices
   - log `ln(P1/P0)`: adds over time; for P&L convert back with `exp(r) - 1`
   - absolute `P1 - P0`: needed for spreads, basis and any price that can be near or below zero
5. **Align dates across factors** before portfolio or correlation work. Markets have different holidays
   and closing times. Do not fill a missing price forward without reporting it: it creates a zero
   return and then a catch-up move.
6. **Investigate outliers, do not delete them.** Remove only proven data errors. Real spikes are what VaR
   is meant to capture.

Annualise daily volatility with `sqrt(252)` for exchange trading days; power that trades every day may
need 365. Correlations from overlapping or asynchronous returns are biased, and unstable in short windows.

Checks: one return per factor per date, no infinite values, daily volatility plausible for the market, and
largest moves matching known events.
