---
description: Use when asked why VaR moved between two dates, or to split a VaR change into drivers.
---
# Explaining a change in VaR

1. Get both VaRs with the same confidence, horizon, method, window length and portfolio scope. If a
   setting changed, say so first: that alone can explain the move.
2. Split the change. P is positions, M is the market scenario set, 0 and 1 are the two dates:
   - position effect = `VaR(P1, M0) - VaR(P0, M0)`
   - market effect = `VaR(P1, M1) - VaR(P1, M0)`
   - they add up exactly to `VaR(P1, M1) - VaR(P0, M0)`
   Get `VaR(P1, M0)` by passing the date 1 positions to the what-if VaR tool with date 0 as its date.
   Do not rebuild the VaR calculation yourself when such a tool exists.
   The split depends on the order, so state it. Changing the market first gives different numbers.
3. If M0 and M1 cannot be recalculated, report the official change and describe likely drivers as
   unproven. Do not present a guess as a decomposition.
4. Position effect: list the largest exposure changes by curve and tenor. Include expiries and rolls,
   which change VaR without any trade.
5. Market effect: separate the cause where possible:
   - price level: relative shocks on a higher price give a larger loss
   - a new large move entered the window, or an old one dropped out
6. Look at the scenario dates that set VaR on each day. A different tail date often explains a jump.

Drivers by desk or curve do not add up to the total, because diversification changes too. Use component
VaR for an additive view, or show the remainder as "diversification".

Word it clearly: say "risk rose from 1.0m to 1.3m", whatever the sign convention of the data.
