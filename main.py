"""Staged Dip Rider v2 — long-only BTC bot for make.fun's
"Race a BTC trading bot live for 24 hours" (btc-race-24h-20261201-1800).

Idea (derived from the dev window's own structure, 1440 1-minute bars):
the window opens with a -180 bps slide into a V-bottom, then grinds +6% to a
top, then chops in a ~2% range with one more dip-and-rebound. The bot buys
drawdowns from the recent high in two legs, rides a trend with a wide
take-profit, and takes small quick profits on later chop dips.

Rules, all in integer math (deterministic, no clock, no randomness):
- Entry: drawdown from the highest close of the last 120 bars >= dip
  threshold. Leg 1 buys 50% of cash; leg 2 buys the rest if the price falls
  another 30 bps below leg 1's fill. The first trip of the window uses a
  shallower threshold (120 bps) to catch the opening dip; later trips need
  a deeper one (150 bps) so chop does not trigger a buy mid-fall.
  Fallback (only before the first trip): 30-minute momentum of 40-150 bps
  with a non-negative 240-minute return buys all cash.
- Exit: the trip's regime is fixed AT ENTRY from its 480-minute return
  (no 480 bars yet, or >= +100 bps: trend; below: chop).
  Trend trip: sell everything at +550 bps from the average fill, or on a
  -150 bps pullback from the peak close since entry.
  Chop trip: sell everything at +80 bps, on a -120 bps pullback from the
  peak, or on a "fade" (gain >= +40 bps and the 30-minute return <= -20 bps).
- At most 3 trips; no new entry after bar 1300. Last resort: if no trade
  has happened by bar 1380, buy all cash once, so the entry still meets
  the race's >= 1 trade guardrail (the flatten at the close sells it).

Pure Python standard library. The bars-replay wire is handled by the
kit's official shim (vendor/makefun_bars.py).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

BPS = 10000

# Entry
DD_W = 120            # drawdown measured against the highest close of this many bars
DIP_T1 = 120          # first trip: dip threshold in bps
DIP_T2 = 150          # later trips: dip threshold in bps
LEG1_FRAC = 50        # percent of cash leg 1 buys
LEG2_DROP_BPS = 30    # leg 2 buys if the price falls this far below leg 1's fill
MOM_W = 30            # momentum fallback window (bars)
MOM_LO = 40           # momentum fallback: 30-minute return must be in [40, 150] bps
MOM_HI = 150
# Exit
TREND_MIN_BPS = 100   # 480-minute return at entry >= this -> trend trip
TP_BIG = 550          # trend trip take-profit (bps from average fill)
TP_SMALL = 80         # chop trip take-profit (bps)
TRAIL_BIG = 150       # trend trip trailing stop (bps below peak close)
TRAIL_SMALL = 120     # chop trip trailing stop (bps below peak close)
FADE_ARM = 40         # chop fade exit arms once the gain reaches this (bps)
FADE_T = 20           # chop fade exit: 30-minute return at or below -20 bps
# Limits
MAX_TRIPS = 3
LAST_ENTRY_BAR = 1300
LAST_RESORT_BAR = 1380
MAX_SLIP_BPS = 300


class Rider:
    """One symbol, one position at a time. All state is integers."""

    def __init__(self, symbol):
        self.symbol = symbol
        self.closes = []        # close per bar, index = batch seq
        self.seen_fills = set()  # client_ids already folded in
        self.entry_px = None    # volume-weighted average fill price of this trip
        self.entry_qty = 0
        self.peak = 0           # highest close since entry
        self.legs = 0
        self.trips = 0
        self.tr_entry = None    # 480-minute return (bps) at entry; None early
        self.ever_traded = False

    def _ret_bps(self, bars_back):
        """(close now / close bars_back ago - 1) in bps, or None if too early."""
        n = len(self.closes)
        if n <= bars_back:
            return None
        return self.closes[-1] * BPS // self.closes[-1 - bars_back] - BPS

    def _dd_high_bps(self, window):
        """(highest close of the last `window` bars / close now - 1) in bps."""
        lo = len(self.closes) - window
        if lo < 0:
            lo = 0
        hi = max(self.closes[lo:])
        return hi * BPS // self.closes[-1] - BPS

    def _fold_fills(self, fills):
        for f in fills:
            cid = f.get("client_id")
            if cid in self.seen_fills:
                continue
            self.seen_fills.add(cid)
            if f.get("status") != "filled" or f.get("symbol") != self.symbol:
                continue
            if "price" not in f or "qty" not in f:
                continue
            price = int(f["price"])
            qty = int(f["qty"])
            if f["side"] == "buy":
                if self.entry_qty == 0:
                    self.entry_px = price
                    self.tr_entry = self._ret_bps(480)
                else:
                    self.entry_px = (self.entry_px * self.entry_qty + price * qty) // (self.entry_qty + qty)
                self.entry_qty += qty
                self.legs += 1
                self.ever_traded = True
            elif f["side"] == "sell":
                self.entry_qty -= qty
                if self.entry_qty <= 0:
                    self.entry_qty = 0
                    self.entry_px = None
                    self.peak = 0
                    self.legs = 0
                    self.tr_entry = None
                    self.trips += 1

    def decide(self, state, batch):
        """The orders for this batch (at most one). `state` is the shim's BarsState."""
        bars = [b for b in batch.get("bars", []) if b.get("symbol") == self.symbol]
        if not bars:
            return []
        close = int(bars[0]["c"])
        self.closes.append(close)
        # Fold this batch's fills after appending the close, so the entry
        # regime (480-minute return at entry) sees the fill bar's close.
        self._fold_fills(batch.get("fills", []))
        seq = state.seq
        if state.warming_up or seq >= 1439:
            return []
        held = state.positions.get(self.symbol)
        qty = held.qty if held else 0
        cash = state.cash

        if qty == 0:
            if self.trips >= MAX_TRIPS or seq > LAST_ENTRY_BAR:
                return self._last_resort(state, seq, cash)
            dip_t = DIP_T1 if self.trips == 0 else DIP_T2
            if len(self.closes) >= DD_W and self._dd_high_bps(DD_W) >= dip_t:
                return [self._buy(cash * LEG1_FRAC // 100)]
            if self.trips == 0:
                mom = self._ret_bps(MOM_W)
                tr240 = self._ret_bps(240)
                if (mom is not None and tr240 is not None
                        and MOM_LO <= mom <= MOM_HI and tr240 >= 0):
                    return [self._buy(cash)]
            return self._last_resort(state, seq, cash)

        # Holding a position.
        if self.entry_px is None:
            return []
        if close > self.peak:
            self.peak = close
        gain = close * BPS // self.entry_px - BPS
        dd_peak = self.peak * BPS // close - BPS if self.peak else 0
        trend = self.tr_entry is None or self.tr_entry >= TREND_MIN_BPS
        tp = TP_BIG if trend else TP_SMALL
        trail = TRAIL_BIG if trend else TRAIL_SMALL
        if gain >= tp or dd_peak >= trail:
            return [self._sell(qty)]
        if not trend:
            r30 = self._ret_bps(30)
            if gain >= FADE_ARM and r30 is not None and r30 <= -FADE_T:
                return [self._sell(qty)]
        if self.legs == 1 and cash > 0:
            if close <= self.entry_px * (BPS - LEG2_DROP_BPS) // BPS:
                return [self._buy(cash)]
        return []

    def _last_resort(self, state, seq, cash):
        if not self.ever_traded and seq >= LAST_RESORT_BAR and cash > 0:
            return [self._buy(cash)]
        return []

    def _buy(self, amount):
        return {"side": "buy", "symbol": self.symbol,
                "notional_quote_units": int(amount), "max_slippage_bps": MAX_SLIP_BPS}

    def _sell(self, qty):
        return {"side": "sell", "symbol": self.symbol,
                "qty": int(qty), "max_slippage_bps": MAX_SLIP_BPS}


def on_batch(state, batch):
    return rider.decide(state, batch)


rider = None


def main():
    global rider
    hello_holder = {}

    def on_hello(state):
        global rider
        hello_holder["state"] = state
        rider = Rider(state.hello["symbols"][0]["symbol"])

    makefun_bars.run(on_batch, on_hello=on_hello)


if __name__ == "__main__":
    main()
