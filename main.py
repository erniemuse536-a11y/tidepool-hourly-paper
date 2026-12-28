#!/usr/bin/env python3
"""Tidepool: a deterministic hourly paper-trading bot for bars-replay/v1.

Idea in one line: stay mostly in cash when the tide is going out, and only
wade in where the water is already rising.

The bot reads newline-delimited JSON from stdin (hello, batch..., done) and
writes one reply per batch to stdout, echoing the batch seq.  Orders decided
on a batch fill at the next bar's open, so every signal here uses only bars
that have already closed.

Strategy, fresh for this entry:
  * Rank every symbol by risk-adjusted momentum (6h and 18h returns divided
    by recent hourly volatility), with a small bonus for trading above its
    30h exponential average.
  * Market breadth (share of symbols above their 30h EMA) picks the
    regime.  At breadth of one half or more, hold at most the top three
    qualifying symbols at real size, each capped below the harness
    weight limit and sized in proportion to their scores.
  * Below that breadth, take only small "dip probes": symbols that are
    deeply oversold (RSI and drawdown) but have just started bouncing,
    closed on a 2% bounce, a 2.5% stop, RSI recovery, or six bars.
  * Leave a momentum position when its trend breaks, when it loses 3.5%
    against cost, or when it gives back 2.8% from its best close.
  * Rebalance only when a position is at least 6% of equity away from
    its target, so fees (10 bps plus slippage) are not paid for noise.
  * A quiet-market activity floor places one small trade if nine trading
    bars pass with no order at all, keeping the entry above the minimum
    trade count without forcing size.

Everything is a pure function of the bars received: no clock, no randomness,
no network, no files.  Two runs over the same tape produce identical replies.
"""

import json
import math
import sys

MAX_WEIGHT = 0.18          # per-symbol cap, safely under the 2500 bps cap
REBALANCE_BAND = 0.06      # ignore target drift smaller than this of equity
STOP_LOSS = -0.035         # exit a position down this much against cost
TRAIL_GIVEBACK = -0.028    # exit after giving back this much from the peak
DIP_WEIGHT = 0.08          # size of one oversold-bounce probe
DIP_TAKE_PROFIT = 0.02     # a probe that bounced this much has done its job
DIP_STOP = -0.025          # a probe that kept falling was not a bounce
DIP_MAX_HOLD = 6           # trading bars before a probe is closed anyway
PROBE_WEIGHT = 0.05        # size of the quiet-market activity trade
MAX_SLIPPAGE_BPS = 60


def ema(values, span):
    """Exponential moving average of the last value, seeded with values[0]."""
    if not values:
        return 0.0
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def momentum(closes, bars):
    if len(closes) <= bars or closes[-1 - bars] <= 0:
        return 0.0
    return closes[-1] / closes[-1 - bars] - 1.0


def volatility(closes, bars=18):
    """Standard deviation of hourly log returns over the recent window."""
    window = closes[-(bars + 1):]
    if len(window) < 4:
        return 0.01
    rets = [math.log(window[i] / window[i - 1])
            for i in range(1, len(window)) if window[i - 1] > 0]
    if len(rets) < 3:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.0015)


def rsi(closes, bars=14):
    window = closes[-(bars + 1):]
    if len(window) < 3:
        return 50.0
    gains = losses = 0.0
    for i in range(1, len(window)):
        diff = window[i] - window[i - 1]
        if diff > 0:
            gains += diff
        else:
            losses -= diff
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


class Tidepool:
    def __init__(self):
        self.meta = {}          # symbol -> {price_scale, qty_scale}
        self.closes = {}        # symbol -> [close, ...] in quote units
        self.warmup_bars = 0
        self.quote_scale = 6
        self.peak = {}          # symbol -> best close while held
        self.probes = set()     # symbols bought as oversold-bounce probes
        self.held_since = {}    # symbol -> trading bar first seen held
        self.last_order_bar = -100
        self.trading_bars = 0

    # -- protocol ---------------------------------------------------------
    def on_hello(self, msg):
        self.quote_scale = int(msg.get("capital", {}).get("quote_scale", 6))
        self.warmup_bars = int(msg.get("warmup_bars", 0) or 0)
        for entry in msg.get("symbols", []):
            sym = entry["symbol"]
            self.meta[sym] = {
                "price_scale": int(entry["price_scale"]),
                "qty_scale": int(entry["qty_scale"]),
            }
            self.closes.setdefault(sym, [])

    def on_batch(self, msg):
        seq = int(msg["seq"])
        for bar in msg.get("bars", []):
            sym = bar["symbol"]
            if sym not in self.meta:
                continue
            scale = 10 ** self.meta[sym]["price_scale"]
            close = int(bar["c"]) / scale
            if close > 0:
                self.closes[sym].append(close)

        account = msg.get("account", {})
        unit = 10 ** self.quote_scale
        cash = int(account.get("cash_quote_units", "0")) / unit
        equity = int(account.get("equity_quote_units", "0")) / unit
        positions = {}
        for pos in account.get("positions", []):
            sym = pos["symbol"]
            if sym not in self.meta:
                continue
            qty = int(pos["qty"]) / (10 ** self.meta[sym]["qty_scale"])
            if qty > 0:
                positions[sym] = {
                    "qty": qty,
                    "qty_units": int(pos["qty"]),
                    "cost": int(pos["cost_quote_units"]) / unit,
                }

        # Track the best close seen while each position is open; forget a
        # symbol's peak as soon as it is flat so re-entries start clean.
        for sym in list(self.peak):
            if sym not in positions:
                del self.peak[sym]
                self.held_since.pop(sym, None)
                self.probes.discard(sym)
        for sym in positions:
            self.held_since.setdefault(sym, self.trading_bars)
            if self.closes.get(sym):
                self.peak[sym] = max(self.peak.get(sym, 0.0),
                                     self.closes[sym][-1])

        orders = []
        ready = seq >= self.warmup_bars and equity > 0
        history = min((len(v) for v in self.closes.values()), default=0)
        if ready and history >= 20:
            self.trading_bars += 1
            orders = self.decide(seq, cash, equity, positions)
            if orders:
                self.last_order_bar = self.trading_bars
        return {"type": "reply", "seq": seq, "orders": orders}

    # -- strategy ---------------------------------------------------------
    def signals(self):
        """Per-symbol signal bundle plus the market breadth reading."""
        out = {}
        above = 0
        counted = 0
        for sym in sorted(self.closes):
            closes = self.closes[sym]
            if len(closes) < 20:
                continue
            price = closes[-1]
            ema12 = ema(closes, 12)
            ema30 = ema(closes, 30)
            mom6 = momentum(closes, 6)
            mom18 = momentum(closes, 18)
            vol = volatility(closes)
            score = (0.55 * mom6 + 0.45 * mom18) / (vol * 4.0)
            if price > ema30:
                score += 0.15
                above += 1
            if price > ema12:
                score += 0.05
            counted += 1
            high24 = max(closes[-24:])
            out[sym] = {
                "price": price,
                "ema12": ema12,
                "ema30": ema30,
                "mom3": momentum(closes, 3),
                "mom6": mom6,
                "mom18": mom18,
                "vol": vol,
                "rsi": rsi(closes),
                "drawdown24": price / high24 - 1.0 if high24 > 0 else 0.0,
                "score": score,
            }
        breadth = above / counted if counted else 0.0
        return out, breadth

    def targets(self, sig, breadth, positions, equity):
        """Desired weight per symbol, before exit rules are applied.

        Two regimes.  When at least half the universe trades above its
        30h EMA the tide is coming in: hold the strongest names at real
        size.  When breadth is weak the tide is going out and long
        momentum entries mostly donate fees to a falling market, so the
        only new risk is a small probe into an oversold bounce, with a
        tight take-profit, stop and maximum hold.
        """
        ranked = sorted(sig.items(), key=lambda kv: (-kv[1]["score"], kv[0]))
        target = {}
        if breadth >= 0.5:
            budget = 0.70 if breadth >= 0.7 else 0.55
            qualifying = [
                (sym, s) for sym, s in ranked
                if s["score"] > 0.5 and s["mom6"] > 0.002
                and s["mom18"] > 0 and s["price"] > s["ema12"]
            ][:3]
            if qualifying:
                strength = sum(max(s["score"], 0.05) for _, s in qualifying)
                for sym, s in qualifying:
                    share = budget * max(s["score"], 0.05) / strength
                    target[sym] = min(share, MAX_WEIGHT)
        else:
            dips = [
                (sym, s) for sym, s in ranked
                if sym not in positions and s["rsi"] < 38
                and s["mom3"] > 0 and s["drawdown24"] < -0.04
            ][:2]
            for sym, _ in dips:
                target[sym] = DIP_WEIGHT
                self.probes.add(sym)

        # Exit rules override any target for a held position.  A held
        # momentum position that merely falls out of the top three is
        # kept at its current weight while its trend is intact: rotating
        # on every ranking wiggle would pay fee and slippage on both
        # sides for no signal.  Probes follow their own tighter rules.
        for sym, pos in positions.items():
            s = sig.get(sym)
            if s is None:
                continue
            value = pos["qty"] * s["price"]
            gain = value / pos["cost"] - 1.0 if pos["cost"] > 0 else 0.0
            peak = self.peak.get(sym, s["price"])
            giveback = s["price"] / peak - 1.0 if peak > 0 else 0.0
            trend_broken = s["price"] < s["ema12"] and s["mom6"] < 0
            if sym in self.probes:
                held = self.trading_bars - self.held_since.get(sym, 0)
                if (gain >= DIP_TAKE_PROFIT or gain <= DIP_STOP
                        or held >= DIP_MAX_HOLD or s["rsi"] > 62):
                    target[sym] = 0.0
                elif equity > 0:
                    target[sym] = min(value / equity, MAX_WEIGHT)
            elif gain <= STOP_LOSS or trend_broken or s["score"] < 0:
                target[sym] = 0.0
            elif gain > 0.01 and giveback <= TRAIL_GIVEBACK:
                target[sym] = 0.0
            elif sym not in target and equity > 0:
                target[sym] = min(value / equity, MAX_WEIGHT)
        return target, ranked

    def decide(self, seq, cash, equity, positions):
        sig, breadth = self.signals()
        if not sig:
            return []
        target, ranked = self.targets(sig, breadth, positions, equity)

        # Activity floor: a long quiet stretch still needs its trades.
        quiet = self.trading_bars - self.last_order_bar >= 9
        if quiet and not target and ranked:
            best = ranked[0][0]
            if best not in positions:
                target[best] = PROBE_WEIGHT

        sells, buys = [], []
        buy_budget = cash * 0.98
        for sym in sorted(set(sig) | set(positions)):
            s = sig.get(sym)
            if s is None:
                continue
            pos = positions.get(sym)
            held_value = pos["qty"] * s["price"] if pos else 0.0
            want_value = target.get(sym, 0.0) * equity
            diff = want_value - held_value
            band = max(REBALANCE_BAND * equity, 40.0)
            # A full exit is always worth doing, however small the position.
            full_exit = pos is not None and target.get(sym, 0.0) == 0.0
            if abs(diff) < band and not full_exit:
                continue
            if diff < 0 and pos:
                sell_value = min(-diff, held_value)
                fraction = sell_value / held_value if held_value > 0 else 0.0
                qty_units = int(pos["qty_units"] * fraction)
                if qty_units <= 0:
                    continue
                if fraction >= 0.999:
                    qty_units = pos["qty_units"]
                sells.append({
                    "side": "sell",
                    "client_id": "t%d-%s-s" % (seq, sym.lower()),
                    "symbol": sym,
                    "qty": str(qty_units),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
            elif diff > 0:
                notional = min(diff, buy_budget)
                unit = 10 ** self.quote_scale
                notional_units = int(notional * unit)
                if notional_units < unit:      # below the 1 USDC minimum
                    continue
                buy_budget -= notional_units / unit
                buys.append({
                    "side": "buy",
                    "client_id": "t%d-%s-b" % (seq, sym.lower()),
                    "symbol": sym,
                    "notional_quote_units": str(notional_units),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
        # Sells first so weight and position caps free up before buys land.
        return (sells + buys)[:16]


def main():
    bot = Tidepool()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
