#!/usr/bin/env python3
"""BTC breakout-rider bot for make.fun's btc-race-24h-20261201-1800.

Idea: the dev window falls early, then trends up for hours with a choppy
top. This bot sits in cash through the chop and only risks money on a
confirmed breakout, then rides it with a trailing exit.

Entry (flat only): once the close has climbed at least 70 bps above the
lowest close of the last 120 bars AND the close is a fresh 30-bar high on
an up tick, buy a $500 leg. Pyramid: while holding, every fresh 30-bar
high adds another leg of up to $500, up to $1,000 total exposure. Exit:
sell everything once the close has given back 90 bps from the highest
close seen since entry. After an exit the same entry rule applies again,
but the fresh-30-bar-high requirement stops the bot re-entering inside the
same chop that just stopped it out.

Everything is integer arithmetic on the closes the harness sends in each
batch. No clock, no environment, no randomness, no network: two runs over
the same bars produce byte-identical orders. Orders decided on the batch
of the bar closing at minute t fill at the next bar's open.

Protocol: agent-fun/bars-replay/v1, spoken through the kit's Python shim
(vendor/makefun_bars.py, copied byte for byte from the kit).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- parameters (basis points unless noted) ---
LOW_LOOKBACK = 120       # entry rise measured against the low of the last 120 closes
RISE_BPS = 70            # enter once close is this far above that low
HIGH_LOOKBACK = 30       # a "fresh high" beats the highest of the last 30 closes
TRAIL_BPS = 150          # exit once close gives back this far from the peak
LEG_USDC = 500_000_000   # $500 per buy leg (quote units: 1 USDC = 1,000,000)
MAX_EXPOSURE = 1_000_000_000  # never hold more than $1,000 of the asset
MIN_LEG = 50_000_000     # $50: never send a dust leg
MAX_SLIPPAGE_BPS = 100   # 1% past the close the order was decided on
SYMBOL = "CBBTC"


class BreakoutRider:
    """State for one symbol, one window."""

    def __init__(self):
        self.closes = []        # closes of every CBBTC bar seen, oldest first
        self.peak = 0           # highest close since the current entry
        self.in_position = False

    def _low_before(self, n):
        """Lowest of the n closes before the latest one."""
        window = self.closes[-1 - n:-1]
        return min(window) if window else None

    def _high_before(self, n):
        """Highest of the n closes before the latest one."""
        window = self.closes[-1 - n:-1]
        return max(window) if window else None

    def _fresh_high(self, n):
        """True when the latest close beats every one of the n closes before it."""
        high = self._high_before(n)
        return high is not None and self.closes[-1] > high

    def _buy_leg(self, state, notional):
        return {
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": notional,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
            "client_id": state.client_id(),
        }

    def _sell_all(self, state, qty):
        return {
            "side": "sell",
            "symbol": SYMBOL,
            "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
            "client_id": state.client_id(),
        }

    def on_batch(self, state, batch):
        bar = None
        for candidate in batch.get("bars", []):
            if candidate.get("symbol") == SYMBOL:
                bar = candidate
                break
        if bar is None:
            return []  # no bar for our symbol this minute: nothing to decide
        self.closes.append(int(bar["c"]))
        if state.warming_up:
            return []  # warm-up bars build history; orders on them are rejected
        close = self.closes[-1]
        held = state.positions.get(SYMBOL)

        if held is None:
            self.in_position = False
            self.peak = 0
            if len(self.closes) <= LOW_LOOKBACK:
                return []  # not enough history to measure a recovery
            low = self._low_before(LOW_LOOKBACK)
            if low is None:
                return []
            risen_bps = (close - low) * 10000 // low
            up_tick = close > self.closes[-2]
            if risen_bps >= RISE_BPS and up_tick and self._fresh_high(HIGH_LOOKBACK):
                leg = min(LEG_USDC, state.cash)
                if leg >= MIN_LEG:
                    return [self._buy_leg(state, leg)]
            return []

        if not self.in_position:
            # First bar on which the filled position is visible: start the
            # peak tracker at this close.
            self.in_position = True
            self.peak = close
        if close > self.peak:
            self.peak = close
        giveback_bps = (self.peak - close) * 10000 // self.peak
        if giveback_bps >= TRAIL_BPS:
            self.in_position = False
            self.peak = 0
            return [self._sell_all(state, held.qty)]
        if self._fresh_high(HIGH_LOOKBACK):
            room = MAX_EXPOSURE - state.value(SYMBOL, held.qty)
            leg = min(LEG_USDC, state.cash, room)
            if leg >= MIN_LEG:
                return [self._buy_leg(state, leg)]
        return []


BOT = BreakoutRider()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


makefun_bars.run(on_batch)
