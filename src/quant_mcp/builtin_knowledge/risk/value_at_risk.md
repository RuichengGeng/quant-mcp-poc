---
description: Use when asked what VaR is, or to calculate, check, compare or interpret VaR or expected shortfall.
---
# Value at risk (VaR)

VaR is the loss that should not be exceeded over a horizon at a confidence level. A 1-day 95% VaR of
1m means losses above 1m are expected on about 1 day in 20. It says nothing about how large those
losses are. It is not the maximum loss.

Every VaR needs: portfolio, valuation date, confidence, horizon, method, history window, currency.
Two VaR numbers with different settings are not comparable.

**Sign:** some systems report VaR as a positive loss, others as negative P&L. Check the tool. With the
negative convention, "VaR increased" means it became more negative.

## Methods
| Method | How | Weakness |
| --- | --- | --- |
| Historical | Apply past factor moves to today's positions, take the P&L quantile | Only knows events in the window |
| Parametric | `z * sigma_P * sqrt(h)`, with `sigma_P = sqrt(d' C d)` | Assumes normal moves and linear positions |
| Monte Carlo | Simulate factors, reprice, take the quantile | Depends on the model and its calibration |

z is 1.645 for 95% and 2.326 for 99% (one-sided).

## Historical VaR steps
1. Take today's positions as exposure per risk factor (curve and tenor), not yesterday's.
2. Get aligned factor returns. Use one date set for all factors. Never align by row number.
3. Scenario P&L per date: sum over factors of exposure times shock. The exposure must match the shock:
   - relative return: delta in units * current price * return
   - absolute price change: delta in units * price change
4. VaR is the (1 - confidence) quantile of portfolio scenario P&L. State the quantile method; on a
   short window, interpolation changes the result.
5. Sum P&L across positions per date first, then take the quantile. Never sum individual VaRs.

Delta P&L misses gamma and vega. For material options use full revaluation, or at least add
`0.5 * gamma * dS^2 + vega * dVol`, and say which one you used.

## Related measures
- **Expected shortfall (ES):** average P&L in the tail beyond VaR. Use it when tail size matters.
- **Standalone VaR:** one position alone. The sum of standalone VaRs minus portfolio VaR is the
  diversification benefit.
- **Incremental VaR:** VaR with the position minus VaR without it.
- **Component VaR:** contributions that do add up to portfolio VaR.
- **Horizon scaling:** `sqrt(h)` assumes independent, identically distributed returns. It is an
  approximation, and poor for mean-reverting or spiky markets such as gas and power.

## Checks
- Expected exceptions in 250 days: about 12.5 at 95%, 2.5 at 99%. Many more suggests VaR is too low;
  almost none suggests it is too high. Compare with P&L from the same unchanged positions.
- Quick estimate: single position VaR at 95% is about 1.645 * daily vol * exposure value.
- Few scenarios make the tail unreliable: 100 days at 99% rests on one observation.
