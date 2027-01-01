---
description: Use for natural gas and LNG such as Henry Hub, TTF, NBP or JKM, including storage, seasonality and MMBtu, therm or MWh conversion.
---
# Natural gas and LNG

| Hub | Region | Quote |
| --- | --- | --- |
| Henry Hub (NG) | US | USD/MMBtu, 10,000 MMBtu per contract |
| TTF | Netherlands, European benchmark | EUR/MWh, contract is MW for every hour of the period |
| NBP | UK | pence/therm |
| JKM | LNG, north-east Asia | USD/MMBtu |

**Conversions:** 1 MWh = 3.412 MMBtu; 1 therm = 0.1 MMBtu; 1 MMBtu = 0.2931 MWh.
- TTF in USD/MMBtu = EUR/MWh * EURUSD / 3.412
- NBP in USD/MMBtu = pence/therm / 100 * 10 * GBPUSD
- TTF monthly volume in MWh = MW * hours in the month (check clock-change months)

**Seasonality:** heating demand drives winter prices. US winter strip is November to March; European winter is
October to March and summer is April to September. Injections refill storage in summer. March-April is the key
US spread, because it marks the end of winter.

**Main drivers:** weather (heating and cooling degree days), storage against the five-year average, production,
pipeline outages, LNG flows, and coal and carbon prices through power demand.

**Traps**
- Volatility rises sharply toward delivery and differs by season. One flat volatility misprices options.
- Front-month returns across the winter-to-summer roll are not market moves. Use same-contract returns.
- Location basis matters: a hub hedge leaves basis risk, and US regional basis can spike or go negative.
- Monthly, daily and balance-of-month prices are different products.
- Square-root-of-time scaling and normal tails understate risk.
