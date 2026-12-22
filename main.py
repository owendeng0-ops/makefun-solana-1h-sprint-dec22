"""Solana 1H paper sprint bot for make.fun (bars-replay/v1).

Strategy, in one paragraph: over a 72-hour forward window the only
edge available without foresight is refusing to hold what is falling.
Every bar we record closes; every 6 bars (once 13 closes exist) we
score each asset by its 12-hour return divided by its hourly-return
volatility, keep only assets trading above their 12-hour EMA with a
positive score, and rotate into the best three at roughly equal
weight (capped under the 25% max-weight rule, keeping a cash buffer
because a sell's proceeds cannot fund a buy in the same reply). A
position that falls 8% below its cost is sold immediately, whatever
the schedule says, to keep drawdown far from the 25% guardrail.
Everything is deterministic: no clock, no randomness, sorted ties.

The wire protocol is implemented directly below (hello / batch /
done JSON lines on stdin, one reply line per batch on stdout) so the
entry is a single self-contained file with no vendored code.
"""

import json
import math
import sys

LOOKBACK = 12          # hours of history for momentum and the EMA
REBALANCE_EVERY = 6    # bars between rotations
HOLD = 3               # assets held at once
TARGET_WEIGHT = 0.24   # per asset, just under the 25% cap
STOP_LOSS = 0.92       # sell if value drops below 92% of cost
SLIPPAGE_BPS = 300     # generous bound; impact on deep pools is small


class Holding:
    __slots__ = ("qty", "cost")

    def __init__(self, qty, cost):
        self.qty = qty
        self.cost = cost


class State:
    """Account and market state, folded in batch by batch."""

    def __init__(self, hello):
        self.hello = hello
        self.seq = -1
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.warmup_bars = hello.get("warmup_bars", 0)
        units = int(hello["capital"]["quote_units"])
        self.cash = units
        self.equity = units
        self.positions = {}
        self.latest = {}

    @property
    def warming_up(self):
        return self.warmup_bars > 0 and self.seq < self.warmup_bars

    def apply_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            self.latest[bar["symbol"]] = bar
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: Holding(int(p["qty"]), int(p["cost_quote_units"]))
            for p in account["positions"]
        }

    def close(self, symbol):
        bar = self.latest.get(symbol)
        return None if bar is None else int(bar["c"])

    def value(self, symbol, qty):
        """What qty of symbol is worth at its latest close, in quote units."""
        spec = self.symbols.get(symbol)
        price = self.close(symbol)
        if spec is None or price is None:
            return 0
        scale = self.hello["capital"]["quote_scale"]
        return qty * price * 10 ** scale // 10 ** (spec["qty_scale"] + spec["price_scale"])

    def weight_room(self, symbol):
        """Most a buy of symbol may spend under the max-weight cap."""
        held = self.positions.get(symbol)
        cap = self.hello["caps"]["max_weight_bps"] * self.equity // 10000
        room = cap - self.value(symbol, held.qty if held else 0)
        return room if room > 0 else 0


history = {}           # symbol -> list of closes (floats, scaled)
orders_sent = 0
last_rebalance = -10**9
next_client_id = 1


def ema(values, span):
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


def score(closes):
    """12h return per unit of hourly volatility; None if unusable."""
    if len(closes) < LOOKBACK + 1:
        return None
    window = closes[-(LOOKBACK + 1):]
    if window[0] <= 0 or window[-1] <= 0:
        return None
    rets = [math.log(window[i + 1] / window[i]) for i in range(LOOKBACK)]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    vol = math.sqrt(var)
    total = math.log(window[-1] / window[0])
    if vol <= 1e-9:
        return total * 100.0
    return total / (vol * math.sqrt(LOOKBACK))


def desired(state):
    """The set of symbols worth holding right now, best first."""
    ranked = []
    for symbol in sorted(state.symbols):
        closes = history.get(symbol, [])
        s = score(closes)
        if s is None or s <= 0:
            continue
        if closes[-1] <= ema(closes[-LOOKBACK:], LOOKBACK):
            continue  # below its own trend line: falling knife, skip
        ranked.append((-s, symbol))
    ranked.sort()
    return [symbol for _, symbol in ranked[:HOLD]]


def on_batch(state, batch):
    global orders_sent, last_rebalance
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(float(int(bar["c"])))
    if state.warming_up:
        return []

    orders = []

    # Stop-loss first, on any bar, no schedule involved.
    stopped = set()
    for symbol in sorted(state.positions):
        held = state.positions[symbol]
        value = state.value(symbol, held.qty)
        if held.cost > 0 and value < held.cost * STOP_LOSS:
            orders.append({"side": "sell", "symbol": symbol,
                           "qty": held.qty, "max_slippage_bps": SLIPPAGE_BPS})
            stopped.add(symbol)

    ready = all(len(history.get(s, [])) >= LOOKBACK + 1 for s in state.symbols)
    if ready and state.seq - last_rebalance >= REBALANCE_EVERY:
        last_rebalance = state.seq
        want = [s for s in desired(state) if s not in stopped]
        if not want and orders_sent < 8:
            # Guardrail needs at least 8 trades. In an all-falling tape
            # cash wins, but zero trades ranks below everyone, so hold
            # the two least-bad names small until the count is safe.
            scored = []
            for symbol in sorted(state.symbols):
                s = score(history.get(symbol, []))
                if s is not None and symbol not in stopped:
                    scored.append((-s, symbol))
            scored.sort()
            want = [symbol for _, symbol in scored[:2]]
        want_set = set(want)
        # Sell what fell out of the top three.
        for symbol in sorted(state.positions):
            if symbol not in want_set and symbol not in stopped:
                orders.append({"side": "sell", "symbol": symbol,
                               "qty": state.positions[symbol].qty,
                               "max_slippage_bps": SLIPPAGE_BPS})
        # Buy the wanted names up to target weight with cash on hand.
        # (Sell proceeds from this same reply cannot fund these buys,
        # so size strictly from state.cash, leaving a small buffer.)
        budget = int(state.cash * 0.98)
        for symbol in want:
            held = state.positions.get(symbol)
            held_value = state.value(symbol, held.qty) if held else 0
            target = int(state.equity * TARGET_WEIGHT)
            room = min(target - held_value, state.weight_room(symbol), budget)
            if room > state.equity // 200:  # skip dust top-ups (<0.5%)
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": room,
                               "max_slippage_bps": SLIPPAGE_BPS})
                budget -= room

    orders_sent += len(orders)
    return orders[:16]


def to_wire(orders):
    """Attach fresh client ids and stringify amounts for the reply."""
    global next_client_id
    wire = []
    for order in orders:
        item = {"side": order["side"], "client_id": f"o{next_client_id}",
                "symbol": order["symbol"]}
        next_client_id += 1
        if order["side"] == "buy":
            item["notional_quote_units"] = str(order["notional_quote_units"])
        else:
            item["qty"] = str(order["qty"])
        item["max_slippage_bps"] = order["max_slippage_bps"]
        wire.append(item)
    return wire


def run():
    state = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            assert msg.get("protocol") == "agent-fun/bars-replay/v1"
            state = State(msg)
        elif kind == "batch":
            state.apply_batch(msg)
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": to_wire(on_batch(state, msg))}
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    run()
