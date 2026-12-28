"""Protocol smoke tests for the Tidepool bot.

Feeds a synthetic rising tape through the bot as a subprocess and checks
the bars-replay/v1 contract: one reply per batch, seq echoed, orders well
formed, and byte-identical replies across two runs (determinism).
"""

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYMBOLS = ["SOL", "WETH", "RAY"]


def tape(bars=48):
    lines = [{
        "type": "hello",
        "protocol": "agent-fun/bars-replay/v1",
        "seed": "7",
        "symbols": [
            {"symbol": s, "mint": "So11111111111111111111111111111111111111112",
             "price_scale": 6, "qty_scale": 6}
            for s in SYMBOLS
        ],
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": "10000000000"},
        "bar_interval": "1h",
        "first_close_ms": 0,
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 2500, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 10, "slippage_bps": 5,
                 "min_notional_quote_units": "1000000"},
        "latency_bars": 1,
        "warmup_bars": 24,
    }]
    for i in range(bars):
        batch_bars = []
        for j, sym in enumerate(SYMBOLS):
            price = int((100 + j * 10) * (1.004 ** i) * 1_000_000)
            batch_bars.append({
                "symbol": sym, "t": i * 3_600_000,
                "o": str(price), "h": str(price), "l": str(price),
                "c": str(price), "v": None,
                "o_depth": ["1000000000000"], "c_depth": ["1000000000000"],
            })
        lines.append({
            "type": "batch", "seq": i, "t": i * 3_600_000,
            "bars": batch_bars, "fills": [],
            "account": {"cash_quote_units": "10000000000", "positions": [],
                        "equity_quote_units": "10000000000"},
        })
    lines.append({
        "type": "done", "seq": bars, "reason": "end_of_data",
        "account": {"cash_quote_units": "10000000000", "positions": [],
                    "equity_quote_units": "10000000000"},
    })
    return "\n".join(json.dumps(x) for x in lines) + "\n"


def run_bot():
    proc = subprocess.run(
        [sys.executable, os.path.join(ROOT, "main.py")],
        input=tape(), capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_protocol_and_determinism():
    first = run_bot()
    second = run_bot()
    assert first == second, "same tape must produce identical replies"
    replies = [json.loads(line) for line in first.strip().split("\n")]
    assert len(replies) == 48
    for i, reply in enumerate(replies):
        assert reply["type"] == "reply"
        assert reply["seq"] == i
        assert isinstance(reply["orders"], list)
        assert len(reply["orders"]) <= 16
        for order in reply["orders"]:
            assert order["symbol"] in SYMBOLS
            assert order["side"] in ("buy", "sell")
            assert not order["client_id"].startswith("_")
            if order["side"] == "buy":
                assert int(order["notional_quote_units"]) >= 1_000_000
            else:
                assert int(order["qty"]) > 0
    # Warmup bars must stay silent; the rising tape should eventually buy.
    assert all(not r["orders"] for r in replies[:24])
    assert any(r["orders"] for r in replies[24:])


if __name__ == "__main__":
    test_protocol_and_determinism()
    print("ok")
