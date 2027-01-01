---
description: Use for any commodity term structure, contango or backwardation, calendar spread, roll, seasonality or contract-month question.
---
# Commodity forward curves

A commodity is a set of delivery months, not one price. Always state the contract month.

- **Contango:** later months cost more; usual when supply is ample and storage is paid for.
- **Backwardation:** near months cost more; usual when supply is tight.
- Storable goods: `F = S * exp((r + storage - convenience yield) * T)`. Contango is limited by the cost of
  carry. Backwardation has no such limit. Power can hardly be stored, so this does not apply to it.
- Seasonal curves (gas, power, gasoline, heating oil) rise and fall by season. Compare the same month across
  years; do not call a winter premium "contango".

**Calendar spread** = near month minus far month in most markets. Confirm the convention. Positive then
means backwardation.

**Roll yield:** a long position that rolls gains in backwardation and loses in contango, if the curve does
not move. It is part of futures returns, not extra P&L on top.

## Working with curves
1. Take all months from one snapshot date and one source.
2. Key by contract month (YYYYMM), not by position: M1 refers to a different contract after expiry.
3. Check the last trade date. The front contract may be illiquid or expired; "prompt" is not always the
   calendar month.
4. Flat price risk is not enough. A long Dec / short Mar position has almost no net delta but real spread risk.
   Report exposure by month.
5. Averaging contracts price over many days, so their delta falls as prices fix during the month.

Contract sizes, last trade dates and holiday rules change. Figures in the commodity files are for orientation;
use contract reference data when a tool provides it.
