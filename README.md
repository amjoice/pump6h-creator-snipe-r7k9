# pump6h-creator-snipe-r7k9

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/amjoice/pump6h-creator-snipe-r7k9/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/amjoice/pump6h-creator-snipe-r7k9/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)

Bounty: https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b

A deterministic paper-trading bot for the pumpfun-replay harness. It snipes
coins whose creator opens with a large first buy (at least 4 SOL) while the
coin is still in its first two trades, pyramids into strength in capped adds
up to a per-coin cost ceiling, and exits mechanically on take profit, stop
loss, a trailing stop, or a hard time stop. Minimum-size probes on liquid
coins keep the round-trip guardrail satisfied. Paper money only; no real
funds are traded.

Entrypoint: `main.py` (Python 3.13, standard library only, plus the vendored
make.fun bot shim in `vendor/makefun_bot.py`).
