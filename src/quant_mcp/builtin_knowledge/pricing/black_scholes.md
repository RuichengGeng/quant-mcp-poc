---
description: Use for European option pricing, Black-Scholes, Black-76, Greeks, implied volatility or choosing an option model.
---
# Black-Scholes framework

Prices a European option by continuous hedging. Assumes lognormal prices, constant volatility and rate, no
jumps, and free trading. Real markets break these; the volatility smile is the market's correction.

## Spot form (q is dividend yield, or foreign rate, or net convenience yield)
```
d1 = [ln(S/K) + (r - q + sigma^2/2) T] / (sigma sqrt(T)),   d2 = d1 - sigma sqrt(T)
call = S e^(-qT) N(d1) - K e^(-rT) N(d2)
put  = K e^(-rT) N(-d2) - S e^(-qT) N(-d1)
```

## Black-76: the usual choice for options on futures and commodity forwards
```
d1 = [ln(F/K) + sigma^2 T/2] / (sigma sqrt(T)),   d2 = d1 - sigma sqrt(T)
call = e^(-rT) [F N(d1) - K N(d2)],   put = e^(-rT) [K N(-d2) - F N(-d1)]
```
A spot-form pricer gives Black-76 when S = F and q = r. Do not pass a futures price as spot with q = 0:
that adds carry twice.

Hedging with daily-margined futures uses dV/dF, the **discounted** delta `e^(-rT) N(d1)` for a call. That is
what the spot-form delta gives with S = F and q = r. The undiscounted `N(d1)` is for hedging with a forward.
Round lots only at the end.

T runs to **option** expiry, which is often before futures expiry.

## Units
- volatility and rates are annual decimals: 0.25, not 25
- T in years; know the day count (ACT/365 or trading days/252)
- price per unit; multiply by contract size, lots and sign for position value

| Greek | Meaning | Check the unit |
| --- | --- | --- |
| Delta | dV/dS | spot, forward or futures delta |
| Gamma | d2V/dS2 | per 1.00 price move |
| Vega | dV/dsigma | per 1.00 of vol, or per vol point (divide by 100) |
| Theta | dV/dt | per year or per day |
| Rho | dV/dr | per 1.00, or per percentage point or basis point |

## When not to use it
| Situation | Use instead |
| --- | --- |
| Price or strike can be zero or negative (spreads, power, some gas; WTI in April 2020) | Bachelier (normal) model |
| Average-price options, common in oil and metals | Asian option model (Turnbull-Wakeman, Monte Carlo) |
| Spread options: crack, spark, calendar | Kirk, or Bachelier on the spread |
| American exercise | Tree, finite difference or Barone-Adesi-Whaley |
| Barriers and strong smile dependence | Local or stochastic volatility |

If no suitable tool exists, say so. Do not silently use Black-Scholes.

## Checks
- Put-call parity: `C - P = e^(-rT) (F - K)`.
- Value lies between discounted intrinsic and `F e^(-rT)` for a call, `K e^(-rT)` for a put.
- At the money: value is about `0.4 * F * sigma * sqrt(T) * e^(-rT)`.
- Implied vol does not exist if the price is below discounted intrinsic: suspect stale or mismatched data.
- Use the volatility for that strike and expiry, not one flat number, when a surface is available.
