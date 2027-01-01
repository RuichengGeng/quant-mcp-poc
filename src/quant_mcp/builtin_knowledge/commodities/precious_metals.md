---
description: Use for gold, silver, platinum and palladium, including spot and futures basis, lease rates, ounce conversion and the gold-silver ratio.
---
# Precious metals

| Metal | COMEX / NYMEX size | Quote |
| --- | --- | --- |
| Gold (GC) | 100 oz | USD/troy oz |
| Silver (SI) | 5,000 oz | USD/troy oz |
| Platinum (PL) | 50 oz | USD/troy oz |
| Palladium (PA) | 100 oz | USD/troy oz |

**Conversion:** 1 troy oz = 31.1035 g, and 1 kg = 32.1507 troy oz. A troy ounce is not a normal ounce (28.35 g).

Gold behaves more like a currency than a consumed commodity. Large stocks exist, so the curve follows
financing rather than shortage:
`F = S * exp((r - lease rate) * T)`
- The curve is normally in mild contango close to USD rates. Backwardation suggests tight physical supply or
  high lease rates.
- London spot (XAU/USD) settles in two business days. Futures minus spot is the basis, traded as EFP
  (exchange for physical). A spot-futures hedge still has EFP risk.
- LBMA gold has a morning and an afternoon auction price. State which fixing was used.

**Main drivers:** real USD rates, the dollar, central-bank buying, ETF flows and safe-haven demand. Silver, platinum and
palladium also depend on industrial and car demand, so they are more volatile.

**Options:** the over-the-counter market quotes volatility by delta, as in FX (at the money, risk reversal, butterfly).
Convert to strikes with the right delta convention before using a strike-based pricer.

**Traps**
- Mixing spot, futures and fixing prices taken at different times creates false basis.
- Gold-silver ratio = gold price / silver price, both per ounce. Equal ounces are not equal risk.
- Gold priced in another currency also carries FX risk. Separate the two in P&L.
