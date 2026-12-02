"""Unit + integration tests for main.py (Rider). Pure stdlib, no network.

The key test drives the production Rider through the exact-fill simulator on
the real dev dataset and requires it to reproduce the analysis result
(+$65.10, same fills). Synthetic tests cover each rule in isolation.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "analysis"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars
from main import Rider
from sim import Sim, load_bars

KIT = "/home/hatch/workspace/makefun/btc-race-24h-20261201-1800-v2-kit/btc-race-24h-20261201-1800-kit"
SYM = "CBBTC"


class FakeState:
    def __init__(self, seq, cash, qty):
        self.seq = seq
        self.warming_up = False
        self.cash = cash
        self.positions = {SYM: makefun_bars.Holding(qty, 0)} if qty else {}


def drive_dev(rider):
    """Run the production Rider over the real dev bars via the exact simulator."""
    bars = load_bars(f"{KIT}/dataset/bars/CBBTC.ndjson.gz")
    seen = [0]  # index into fills already handed to the rider

    def strategy(i, st):
        new_fills = []
        fills = st["fills"]
        while seen[0] < len(fills):
            f = fills[seen[0]]
            seen[0] += 1
            if "price" in f:
                new_fills.append({
                    "client_id": f"{f['bar']}:{f['side']}:{seen[0]}",
                    "symbol": SYM, "side": f["side"], "status": "filled",
                    "reason": None, "decided_bar": f["bar"] - 1, "fill_bar": f["bar"],
                    "price": str(f["price"]), "qty": str(f["qty"]),
                    "notional_quote_units": str(f.get("notional", f.get("proceeds", 0))),
                    "fee_quote_units": str(f.get("fee", 0)),
                })
        batch = {"bars": [{"symbol": SYM, "t": bars[i]["t"], "o": str(bars[i]["o"]),
                           "h": str(bars[i]["h"]), "l": str(bars[i]["l"]),
                           "c": str(bars[i]["c"]), "v": None,
                           "o_depth": [str(d) for d in bars[i]["od"]],
                           "c_depth": [str(d) for d in bars[i]["cd"]]}],
                 "fills": new_fills}
        state = FakeState(i, st["cash"], st["qty"])
        out = []
        for o in rider.decide(state, batch):
            if o["side"] == "buy":
                out.append({"side": "buy", "amount": int(o["notional_quote_units"])})
            else:
                out.append({"side": "sell", "amount": int(o["qty"])})
        return out

    return Sim(bars).run(strategy)


class TestDevWindow(unittest.TestCase):
    def test_reproduces_analysis(self):
        r = drive_dev(Rider(SYM))
        # Analysis sim: +$65.10, 6 trades (3 fills counted as trades by the sim:
        # 2 buys + 1 sell per trip x2 = 6 order fills), fees $1.67, max DD 0.81%.
        self.assertGreater(r["pnl"], 60.0, f"pnl {r['pnl']}")
        self.assertEqual(r["trades"], 6)
        self.assertLess(r["max_dd"], 0.02)
        got = [(f["bar"], f["side"]) for f in r["fills"] if "price" in f]
        self.assertEqual(got, [(120, "buy"), (131, "buy"), (1019, "sell"),
                               (1202, "buy"), (1231, "buy"), (1249, "sell")])

    def test_deterministic(self):
        r1 = drive_dev(Rider(SYM))
        r2 = drive_dev(Rider(SYM))
        self.assertEqual(r1["pnl"], r2["pnl"])
        self.assertEqual([(f["bar"], f["side"], f.get("price")) for f in r1["fills"]],
                         [(f["bar"], f["side"], f.get("price")) for f in r2["fills"]])


def synth_drive(closes, opens=None):
    """Drive the Rider over synthetic closes; fills execute at the next bar's
    open (= next close here) with no fees. Returns (rider, orders_by_bar)."""
    rider = Rider(SYM)
    cash = 1_000_000_000
    qty = 0
    entry = 0  # notional of last buy, for qty accounting at fill price
    orders = {}
    pending = []
    if opens is None:
        opens = closes
    for i, c in enumerate(closes):
        # resolve pending at this bar's open
        new_fills = []
        for o in pending:
            if o["side"] == "buy":
                px = opens[i]
                q = o["notional_quote_units"] * 10**7 // px
                cash -= o["notional_quote_units"]
                qty += q
                new_fills.append({"client_id": f"b{i}", "symbol": SYM, "side": "buy",
                                  "status": "filled", "price": str(px), "qty": str(q)})
            else:
                px = opens[i]
                q = min(o["qty"], qty)
                cash += q * px // 10**7
                qty -= q
                new_fills.append({"client_id": f"s{i}", "symbol": SYM, "side": "sell",
                                  "status": "filled", "price": str(px), "qty": str(q)})
        pending = []
        batch = {"bars": [{"symbol": SYM, "t": i * 60000, "o": str(opens[i]),
                           "h": str(c), "l": str(c), "c": str(c)}],
                 "fills": new_fills}
        state = FakeState(i, cash, qty)
        got = rider.decide(state, batch)
        orders[i] = got
        pending = got
    return rider, orders


def flat_then(closes, start=60_000_00):
    """Closes in price-scale units (x1e5 = dollars)."""
    return [int(c * 100000) for c in closes]


class TestRules(unittest.TestCase):
    def test_leg1_and_leg2(self):
        # Flat at 60000, then a slide to 58500 (-250bps) over 120 bars.
        closes = [60000] * 60 + [60000 - (i * 1500 // 120) for i in range(121)]
        closes = flat_then(closes)
        rider, orders = synth_drive(closes)
        buys = [(i, o) for i, os in orders.items() for o in os if o["side"] == "buy"]
        self.assertTrue(buys, "dip must trigger leg 1")
        # leg 1 buys 50% of cash
        self.assertEqual(buys[0][1]["notional_quote_units"], 500_000_000)
        self.assertGreaterEqual(len(buys), 2, "leg 2 must fire as price keeps falling")

    def test_no_buy_without_dip(self):
        closes = flat_then([60000] * 300)
        _, orders = synth_drive(closes)
        buys = [o for os in orders.values() for o in os if o["side"] == "buy"]
        self.assertEqual(buys, [])

    def test_trend_tp_exit(self):
        # Dip to 58000 then rally past +550bps from entry.
        closes = [60000] * 60 + [60000 - i * 20 for i in range(100)]
        closes += [58000 + i * 30 for i in range(200)]
        closes = flat_then(closes)
        rider, orders = synth_drive(closes)
        sells = [(i, o) for i, os in orders.items() for o in os if o["side"] == "sell"]
        self.assertTrue(sells, "TP +550bps must exit the trend trip")
        self.assertEqual(rider.trips, 1)

    def test_trailing_stop(self):
        # Dip, rally to +400bps, then fall 200bps from the peak (no TP hit).
        closes = [60000] * 60 + [60000 - i * 20 for i in range(100)]
        closes += [58000 + i * 25 for i in range(100)]   # up to ~60500
        closes += [60500 - i * 30 for i in range(100)]   # down to ~57500
        closes = flat_then(closes)
        rider, orders = synth_drive(closes)
        sells = [i for i, os in orders.items() for o in os if o["side"] == "sell"]
        self.assertTrue(sells, "trailing stop must exit after the pullback")

    def test_momentum_fallback(self):
        # No dip: flat, then a steady +100bps/30m climb with ret240 >= 0.
        closes = [60000] * 240 + [60000 + i * 20 for i in range(60)]
        closes = flat_then(closes)
        _, orders = synth_drive(closes)
        buys = [(i, o) for i, os in orders.items() for o in os if o["side"] == "buy"]
        self.assertTrue(buys, "momentum fallback must buy before any trip")
        self.assertEqual(buys[0][1]["notional_quote_units"], 1_000_000_000)

    def test_last_resort(self):
        closes = flat_then([60000] * 1400)
        _, orders = synth_drive(closes)
        buys = [(i, o) for i, os in orders.items() for o in os if o["side"] == "buy"]
        self.assertTrue(buys, "last resort must buy by bar 1380")
        self.assertGreaterEqual(buys[0][0], 1380)

    def test_max_slippage_sane(self):
        closes = flat_then([60000] * 200)
        _, orders = synth_drive(closes)
        for os in orders.values():
            for o in os:
                self.assertTrue(0 <= o["max_slippage_bps"] <= 10000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
