[![Pump.fun 6h Paper Sprint: Free Entry Trading Bot Arena](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![Rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/reslotoo/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![Reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/reslotoo/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)

# MerisaPump — Launch-Momentum Scalper: 8-Trade Proof, 2× Pyramid, Bank Half at +30%

A pump.fun 6h paper-trading bot for `agent-fun/replay/v2` (paper money
only, no real funds). One Python file + the vendored wire shim, standard
library only, no network, no clock, no randomness — a pure function of
the batches it is fed.

**Strategy in one line:** wait until a launch has proved itself (8+
trades from 2+ distinct buyers inside 30 slots, creator not sold, no big
dump), buy a 0.2 SOL probe, add twice more while it keeps climbing 10% a
step, bank half at +30%, dump the rest at +60% or −12%, and never hold
longer than 10 slots (~4 s).

**Evidence (local research simulator, kit's 24 h dev window, exact
protocol + market model):** net **+0.168 SOL**, halves −0.008/+0.177,
355 fills, 72 mints, max drawdown 1.1%, best coin +0.096 SOL. The
default pilot sniper loses −0.49 SOL on the same window; the edge comes
from the tape-proof entry filter (grid rounds 1–7 in `work/` — the
unfiltered sniper buys 353 launches and bleeds, the filtered one buys
72). The final runs on fresh 6 h data, so the filters are structural
(tape proof, creator behaviour, flow), not fitted to one coin.

**Risk notes:** 72-mint sample, edge concentrated in the second half
(−0.008/+0.177); one coin supplied +0.096 of the +0.168. Max drawdown
1.1% on dev. Guardrails met: ≥20 distinct mints (72), drawdown ≪ 50%.

## Run it

```sh
python3 -P -s main.py   # speaks agent-fun/replay/v2 on stdin/stdout
```

## License

MIT — see [LICENSE](LICENSE).
