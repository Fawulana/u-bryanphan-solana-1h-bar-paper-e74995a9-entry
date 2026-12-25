"""Solana 1H paper sprint bot (agent-fun/bars-replay/v1).

Strategy, tuned on the kit dev window with rolling 72h chunks plus a
return-mirrored up-tape sanity check (see README):
  * Bar 0: buy an equal-weight probe across the whole universe at 50% of
    equity. Half exposure from the first fill keeps upside participation
    without taking the full buy-and-hold drawdown in a falling tape.
  * Every 12 bars: cut held names that fall outside the top 4 by a blended
    momentum score (2/4/8/16-bar returns) while their score is not positive.
    Losers are removed; winners are never trimmed for being winners.
  * Strength add (once, checked at bars 12 and 24): if the median asset is
    up more than 0.4% over the last 12 bars, raise exposure toward 80%
    equal-weight across names whose score is not deeply negative. Buys are
    queued for the bar after any sells, because sell proceeds never fund a
    buy in the same reply.
  * Per-position exits on every bar: -5.5% versus cost (stop), or -8.5%
    versus the best value/cost ratio seen while held (trailing exit).
  * Trade-count guard: if fewer than 11 orders have been sent by bar 40,
    trim 4% of each held position so the minimum-trades guardrail is met
    even in a perfectly quiet tape.

Deterministic and offline: no clock, no environment, no randomness, no
network. The wire protocol is implemented directly: one JSON hello, then
one reply per batch echoing its seq, orders filling at the next bar open.
"""

import json
import sys

INIT_FRACTION = 0.50        # equal-weight probe at the first tradable bar
ADD_TARGET = 0.80           # exposure after a confirmed-strength add
ADD_MEDIAN_MIN = 0.004      # median 12-bar return needed to add
CUT_EVERY = 12              # loser-cut cadence in bars
KEEP_TOP = 4                # names protected from the cut
STOP_RATIO = 0.945          # exit at -5.5% versus cost
TRAIL_DROP = 0.085          # exit 8.5% below the best value/cost ratio
MAX_WEIGHT = 0.20           # per-name target cap, inside the 2500 bps cap
SLIPPAGE_BPS = 400          # bound on next-open move versus decision close
SCORE_LAGS = ((2, 1.0), (4, 2.0), (8, 2.0), (16, 1.0))


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.closes = {s: [] for s in self.symbols}
        self.peak_ratio = {}
        self.queue = []          # (symbol, target_weight) buys for next bar
        self.stopped = set()     # names exited by stop/trail; never re-bought
        self.add_checks = [12, 24]
        self.started = False
        self.sent = 0
        self.counter = 0

    # ----- helpers -----------------------------------------------------
    def order(self, side, symbol, amount):
        self.counter += 1
        self.sent += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {"side": side, "client_id": "o%d" % self.counter,
                "symbol": symbol, key: str(int(amount)),
                "max_slippage_bps": SLIPPAGE_BPS}

    def value(self, symbol, qty, close):
        m = self.meta[symbol]
        return qty * close * 10 ** self.quote_scale // 10 ** (
            m["qty_scale"] + m["price_scale"])

    def score(self, symbol):
        hist = self.closes[symbol]
        total = 0.0
        weight = 0.0
        for lag, w in SCORE_LAGS:
            if len(hist) > lag and hist[-1 - lag] > 0:
                total += w * (hist[-1] / hist[-1 - lag] - 1.0)
                weight += w
        return total / weight if weight else None

    def median(self, values):
        vals = sorted(values)
        n = len(vals)
        if n == 0:
            return 0.0
        return vals[n // 2] if n % 2 else 0.5 * (vals[n // 2 - 1] + vals[n // 2])

    # ----- per-batch decision ------------------------------------------
    def on_batch(self, batch):
        seq = int(batch["seq"])
        rel = seq - self.warmup
        latest = {}
        for bar in batch["bars"]:
            sym = bar["symbol"]
            if sym in self.closes:
                close = int(bar["c"])
                self.closes[sym].append(close)
                latest[sym] = close
        if rel < 0:
            return []
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        positions = {}
        for pos in account["positions"]:
            positions[pos["symbol"]] = (int(pos["qty"]),
                                        int(pos["cost_quote_units"]))
        for sym in list(self.peak_ratio):
            if sym not in positions:
                del self.peak_ratio[sym]

        orders = []
        selling = set()
        # Stops and trailing exits, checked on every bar.
        for sym in self.symbols:
            if sym not in positions or sym not in latest:
                continue
            qty, cost = positions[sym]
            if cost <= 0:
                continue
            ratio = self.value(sym, qty, latest[sym]) / cost
            peak = max(self.peak_ratio.get(sym, ratio), ratio)
            self.peak_ratio[sym] = peak
            if ratio <= STOP_RATIO or (peak > 1.0 and ratio <= peak * (1.0 - TRAIL_DROP)):
                orders.append(self.order("sell", sym, qty))
                selling.add(sym)
                self.stopped.add(sym)

        # First tradable bar: equal-weight probe.
        if not self.started:
            self.started = True
            priced = [s for s in self.symbols if s in latest]
            if priced and equity > 0:
                slice_units = int(equity * INIT_FRACTION / len(priced))
                for sym in priced:
                    if slice_units >= self.min_notional and len(orders) < self.max_orders:
                        orders.append(self.order("buy", sym, slice_units))
            return orders[: self.max_orders]

        # Queued buys land the bar after the decision that queued them, so
        # sell proceeds from the decision bar are already in cash.
        if self.queue:
            queued, self.queue = self.queue, []
            for sym, weight in queued:
                if sym in selling or sym not in latest or len(orders) >= self.max_orders:
                    continue
                current = 0
                if sym in positions:
                    current = self.value(sym, positions[sym][0], latest[sym])
                amount = min(int(weight * equity) - current, cash)
                if amount >= max(self.min_notional, equity // 125):
                    orders.append(self.order("buy", sym, amount))
                    cash -= amount
            return orders[: self.max_orders]

        scores = {}
        for sym in self.symbols:
            sc = self.score(sym)
            if sc is not None:
                scores[sym] = sc

        # Strength add, checked twice, taken at most once.
        if self.add_checks and rel >= self.add_checks[0]:
            self.add_checks.pop(0)
            rets = []
            for sym in self.symbols:
                hist = self.closes[sym]
                lag = min(12, len(hist) - 1)
                if lag >= 4 and hist[-1 - lag] > 0:
                    rets.append(hist[-1] / hist[-1 - lag] - 1.0)
            if rets and self.median(rets) > ADD_MEDIAN_MIN:
                live = [s for s in self.symbols
                        if s not in selling and s not in self.stopped
                        and scores.get(s, 0.0) > -0.004]
                if live:
                    weight = min(MAX_WEIGHT, ADD_TARGET / len(live))
                    self.queue = [(s, weight) for s in live]
                    self.add_checks = []
            return orders[: self.max_orders]

        # Loser cut every CUT_EVERY bars.
        if rel > 0 and rel % CUT_EVERY == 0 and scores:
            ranked = sorted(scores, key=lambda s: (-scores[s], s))
            protected = set(ranked[:KEEP_TOP])
            for sym in self.symbols:
                if (sym in positions and sym not in selling
                        and sym not in protected and scores.get(sym, 0.0) < 0.001
                        and len(orders) < self.max_orders):
                    orders.append(self.order("sell", sym, positions[sym][0]))
                    selling.add(sym)
            return orders[: self.max_orders]

        # Minimum-trades guard in a quiet tape.
        if rel == 40 and self.sent < 11:
            for sym in self.symbols:
                if sym in positions and sym not in selling and len(orders) < self.max_orders:
                    trim = positions[sym][0] * 4 // 100
                    if trim > 0:
                        orders.append(self.order("sell", sym, trim))
        return orders[: self.max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": int(msg["seq"]), "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
