---
description: Use for crude oil and refined products such as WTI, Brent, gasoil, heating oil, gasoline, crack spreads or barrel and tonne conversion.
---
# Oil

| Contract | Typical size | Quote |
| --- | --- | --- |
| WTI (CL) | 1,000 bbl | USD/bbl, physical delivery at Cushing |
| Brent | 1,000 bbl | USD/bbl, cash settlement option against the ICE Brent Index |
| Heating oil / ULSD (HO), gasoline (RB) | 42,000 gal (1,000 bbl) | USD/gal |
| ICE gasoil | 100 t | USD/t |

**Conversions:** 1 bbl = 42 US gal. Barrels per tonne depend on density: about 7.45 for gasoil and 7.3 to 7.6
for many crudes. Use the contract's own factor when available.
- HO in USD/bbl = USD/gal * 42
- gasoil in USD/bbl is about USD/t / 7.45

**Expiry trap:** contracts stop trading before the delivery month. CL stops in the month before delivery, and
Brent about two months before. At the same date the two front contracts may be different months.

**Main drivers:** OPEC+ supply, inventories (Cushing for WTI), refinery runs and maintenance, freight, geopolitics,
the dollar.

**Spreads**
- Crack: product price minus crude price, in the same unit. 3-2-1 crack per barrel:
  `(2 * gasoline * 42 + 1 * distillate * 42 - 3 * crude) / 3`
- WTI-Brent: location, quality and freight. Align contract months first.

**Traps**
- Mixing USD/gal, USD/bbl and USD/t in one sum. This is the most common error.
- WTI settled at -37.63 USD/bbl on 20 April 2020. Relative returns and lognormal models fail there.
- Many physical deals price on monthly averages (Platts, Argus), so exposure falls day by day during pricing.
