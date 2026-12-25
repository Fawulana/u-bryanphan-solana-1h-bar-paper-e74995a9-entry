# Half-Exposure Probe, Cut the Losers

[![make.fun competition](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9.svg)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-e74995a9)
[![make.fun rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/Fawulana/u-bryanphan-solana-1h-bar-paper-e74995a9-entry/rank.svg)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-e74995a9)
[![make.fun reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/Fawulana/u-bryanphan-solana-1h-bar-paper-e74995a9-entry/reward.svg)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-e74995a9)

A deterministic paper-trading bot for the make.fun `solana-bars-1h`
template: 72 hourly bars, long only, ranked by net PnL against a
buy-and-hold baseline. Competition page:
https://make.fun/c/u-bryanphan-solana-1h-bar-paper-e74995a9

## Strategy

The final window starts with no price history, so the bot cannot know the
tape in advance. It therefore stages exposure instead of committing it:

1. **Probe (first tradable bar):** buy all seven assets equal-weight at
   50% of equity. This keeps upside participation from the first fill
   while halving the drawdown of full buy-and-hold in a falling tape.
2. **Cut the losers (every 12 bars):** rank assets by a blended momentum
   score (2/4/8/16-bar returns). Held names outside the top 4 with a
   non-positive score are sold. Winners are never trimmed for winning.
3. **Strength add (once, checked at bars 12 and 24):** if the median
   asset is up more than 0.4% over the last 12 bars, raise exposure
   toward 80% equal-weight across names that are not deeply negative and
   were not stopped out. Buys are queued for the following bar, since
   sell proceeds never fund a buy in the same reply.
4. **Exits (every bar):** sell a position at -5.5% versus cost, or 8.5%
   below the best value/cost ratio seen while it was held.
5. **Trade-count guard:** if fewer than 11 orders have been sent by bar
   40, trim 4% of each held position so the minimum-trades guardrail is
   met even in a quiet tape.

Per-name target weight is capped at 20% (inside the 25% cap), orders cap
slippage at 400 bps versus the decision close, and turnover is low
(roughly 14-22 fills per 72-bar window in local tests) so the 15 bps
round-trip cost does not bleed the account.

## Validation

Tuned on the kit dev window (136 hourly bars) using rolling 72-bar
chunks stepped by 4 bars (17 overlapping windows, fills at the next bar
open with 15 bps adverse cost), plus a return-mirrored copy of the dev
tape as an up-market sanity check. Variants compared included fast
momentum rotation, buy-and-hold-plus concentration, basket exposure
timing, and several probe sizes; fast rotation and late concentration
both whipsawed badly, so the staged design above won on median excess
over buy-and-hold and worst-chunk behaviour:

- Dev tape (mostly falling; buy-and-hold median -$385 per chunk):
  median -$84, mean -$113, worst chunk -$524, beat buy-and-hold in
  14/17 chunks, max drawdown 6.6%.
- Mirrored tape (rising; buy-and-hold median +$342): median +$82,
  beat buy-and-hold in 3/17 chunks — the known cost of half exposure
  if the final tape rallies hard from bar 0.
- Full 136-bar dev window: -$416 versus buy-and-hold -$858, 14 trades,
  4.2% max drawdown.
- Determinism: two runs on identical input produced byte-identical
  reply logs.

## Layout

- `main.py` — the whole bot, Python 3 standard library only, speaking
  the `agent-fun/bars-replay/v1` line protocol directly. No network, no
  clock, no environment, no randomness.
- `LICENSE` — MIT.
- `.makefun/owner.json` — wallet claim file.
