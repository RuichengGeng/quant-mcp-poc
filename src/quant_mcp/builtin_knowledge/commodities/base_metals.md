---
description: Use for industrial metals such as copper, aluminium, zinc, nickel, lead and tin, including LME prompt dates, cash-3M spreads and warehouse stocks.
---
# Base metals

LME contracts are quoted in USD/t. Typical lots: copper, aluminium, zinc and lead 25 t; nickel 6 t; tin 5 t.
COMEX copper (HG) is 25,000 lb, quoted per lb. SHFE quotes are in CNY/t with different tax and delivery terms.

**Conversion:** 1 t = 2,204.62 lb. COMEX copper in USD/t = USD/lb * 2,204.62 (first divide by 100 if in cents).

**LME dates are different from monthly futures**
- Contracts settle on prompt dates: daily out to 3 months, then weekly, then monthly.
- "3M" is a rolling date, so today's 3M and yesterday's 3M are different prompts. A trade done at 3M becomes a
  fixed date that moves toward cash.
- "Cash" is for settlement in two business days.
- Map each position to its actual prompt date and interpolate the curve. Netting a 3M trade against another
  prompt hides spread risk.

**Cash-3M spread:** cash minus 3M. Positive is backwardation and signals tight nearby supply. Check the quote
convention, as some sources show contango as positive.

**Main drivers:** Chinese demand, property and grid spending, mine and smelter disruption, treatment charges, energy
cost (especially aluminium and zinc), the dollar, exchange stocks and cancelled warrants.

**Traps**
- Exchange stocks are only part of supply and can move between warehouses without a change in demand.
- In March 2022 LME suspended nickel trading and cancelled trades. Treat nickel data from then as unreliable and
  say how you handled it.
- Regional premiums (for example US Midwest aluminium) are a separate exposure from the LME price.
- Comparing SHFE with LME needs FX, tax, freight and the same delivery date.
