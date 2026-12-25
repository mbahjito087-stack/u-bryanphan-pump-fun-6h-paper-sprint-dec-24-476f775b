# Senja Sprint Rider

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/mbahjito087-stack/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/mbahjito087-stack/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)

A deterministic paper-trading bot for the pump.fun bonding-curve replay:
it rides short bursts of proven buying pressure on young coins and leaves
fast, instead of marrying any single launch.

## Strategy

- **Join the burst early, but not the bundle.** A coin becomes a candidate
  while it is still young and its curve holds a few real SOL, once several
  trades from distinct buyers have printed and net buy flow over the
  trailing slots is buy-dominated. Crucially, that flow must be only a
  fraction of the curve's reserves: when the recent flow *is* the whole
  reserve, it is a bundled launch about to dump, not organic demand, and
  the bot stays out. Coins already well off their peak are refused too.
- **Size to the curve.** Each clip is a small fraction of the curve's real
  reserves (inside the harness cap), so entries do not shove the price
  they are trying to ride. At most five positions are open at once, and
  each mint gets exactly one attempt, which keeps breadth across coins.
  Late in the window, if the round-trip pace is behind the guardrail, a
  looser small-clip tier fills the remaining count.
- **Leave on rules, not hope.** Winners are rare and large, losers common
  and small: half comes off at a large gain, the rest rides to a bigger
  target or a trailing exit, while a hard stop and time stops cut the
  rest quickly. New entries stop well before the six-hour tape ends and
  everything is flat by the close.

No clock and no randomness: every decision is a pure function of the
batch stream, so two runs on the same tape produce identical orders.

## Run

```sh
python3 -P -s main.py
```

The bot speaks the make.fun replay protocol on stdin/stdout (hello, then
one reply per batch); diagnostics go to stderr. `vendor/makefun_bot.py`
is the unmodified Python SDK shim from the competition kit.
