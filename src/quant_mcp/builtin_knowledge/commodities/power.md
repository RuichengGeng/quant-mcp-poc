---
description: Use for electricity such as baseload, peak, hourly or nodal prices, spark and dark spreads, heat rates, or MW to MWh volumes.
---
# Power

Electricity can hardly be stored, so each hour and location is almost a separate product. Prices spike, revert
quickly and can be negative.

**Volume:** positions are in MW, value needs MWh.
`MWh = MW * delivery hours` (days * 24 for baseload), and `value = MWh * price per MWh`
- Baseload is every hour. Peak is a set of weekday hours that depends on the market: 08:00-20:00 in much of
  Europe, a 16-hour block in US eastern markets. Use the market's own calendar and holidays.
- Clock-change days have 23 or 25 hours. State the time zone.
- Baseload price is the hour-weighted average of peak and off-peak, not the simple average.

**Locations:** European prices are mostly by zone. US markets such as PJM use nodal prices:
`LMP = energy + congestion + losses`. A hub hedge leaves congestion risk.

**Spreads**, with heat rate in MMBtu/MWh or efficiency as a fraction:
- spark = power - gas * heat rate (gas in price/MMBtu)
- spark = power - gas / efficiency (both in price/MWh)
- clean spark = spark - carbon price * emission factor (tCO2 per MWh of power)
- dark spread: the same with coal
A gas plant behaves like a strip of options on the spark spread: it runs when the spread is positive.

**Main drivers:** weather, wind and solar output, plant outages, gas, coal and carbon prices, interconnectors.

**Traps**
- Relative returns and lognormal models fail near or below zero. Use absolute changes.
- Day-ahead, intraday or real-time, and forward prices are different factors. Do not join them in one series.
- Yearly contracts split into quarters, then months, as delivery nears. Do not count both parent and children.
- Spot VaR from a calm window badly understates spike risk. Show a stress test too.
