# Solana 1H Paper Sprint Bot (Dec 22)

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f?utm_source=github&utm_medium=readme)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f/owendeng0-ops/makefun-solana-1h-sprint-dec22/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f?utm_source=github&utm_medium=readme)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f/owendeng0-ops/makefun-solana-1h-sprint-dec22/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f?utm_source=github&utm_medium=readme)

Entry for the make.fun bounty "Solana 1H Bar Paper Sprint (Dec 22)"
($2.00 pool, top 10 paid, paper money only): a deterministic
momentum-rotation bot for the `solana-bars-1h` template, scored on
net PnL over the 72-hour forward window after entries close.

How it trades, in `main.py`:

- Records hourly closes for all seven assets.
- Every 6 bars, once 13 closes exist, scores each asset by its
  12-hour return divided by hourly-return volatility, keeps only
  assets above their 12-hour EMA with a positive score, and rotates
  into the best three at about 24% weight each (under the 25% cap),
  sizing buys from cash on hand because a sell's proceeds cannot
  fund a buy in the same reply.
- Sells any position that falls 8% below cost immediately, on any
  bar, to stay far from the 25% drawdown guardrail.
- If nothing qualifies early on, holds the two least-bad names so
  the minimum-eight-trades guardrail is met without betting big on
  a falling tape.

No clock, no randomness, sorted tie-breaks: two executions produce
identical action logs. The bars-replay wire protocol (hello / batch /
done JSON lines, one reply per batch) is implemented directly in
`main.py`, so the entry is one self-contained file. A synthetic
72-bar simulation over stdin exercised the order path end to end:
72 replies, protocol-valid orders throughout.
