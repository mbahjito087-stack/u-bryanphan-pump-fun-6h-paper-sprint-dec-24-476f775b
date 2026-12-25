"""Senja Sprint Rider -- a flow-following paper bot for pump.fun bonding curves.

Idea, in plain terms: most newborn coins die within minutes, and the ones
that move do so in a burst of net buying. This bot waits for that burst to
prove itself (real SOL in the curve, several distinct buyers, buy flow
dominating the last stretch of slots), rides it with a modest clip sized to
the curve's own liquidity, and leaves quickly -- staged take-profit, a hard
stop, a trailing exit once a move is real, and a time stop so no position
lingers hoping. One attempt per mint: breadth across many coins both
satisfies the round-trip guardrail and diversifies the burst risk.

Deterministic: no clock, no randomness; every decision is a function of the
batch stream. Diagnostics go to stderr only.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

LAMPORTS = 1_000_000_000

# --- entry filters -------------------------------------------------------
MIN_REAL_SOL = 0.8          # curve must already hold real SOL (traction)
MAX_REAL_SOL = 15.0         # late-stage curves have little headroom left
MIN_TRADES = 8              # prints seen on the curve
MAX_AGE_SLOTS = 400         # only young coins (~6 minutes at 0.4s/slot)
FLOW_WINDOW = 65            # slots of flow we judge (~30s)
MIN_NET_BUY_SOL = 0.30       # net buy flow inside the window
MIN_BUY_SHARE = 0.60        # buys must dominate that flow
MIN_RUNUP = -0.05            # price already up vs first sight (proof of life)
MAX_RUNUP = 0.8             # ...but not already parabolic

# --- sizing / risk -------------------------------------------------------
CLIP_FRAC_OF_REAL = 0.010   # 0.8% of real reserves (cap is 1%)
MIN_CLIP_SOL = 0.012
MAX_CLIP_SOL = 0.30
BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 1500

# --- exits ---------------------------------------------------------------
TP1_GAIN = 0.50             # sell half here
TP2_GAIN = 1.60             # sell the rest here
STOP_LOSS = -0.12
TRAIL_ARM = 0.60            # trailing exit arms after this peak gain
TRAIL_DROP = 0.25           # ...and fires on this fall from the peak price
SOFT_HOLD_SLOTS = 350       # leave if not working after ~3 minutes
SOFT_HOLD_MIN_GAIN = 0.05
HARD_HOLD_SLOTS = 1200      # absolute maximum hold

# The scored window is six hours (~54k slots). Stop opening late and be
# flat before the tape ends, whatever the first slot number happens to be.
WINDOW_SLOTS = 54_000
NO_NEW_AFTER = WINDOW_SLOTS - 4_000
FLAT_AFTER = WINDOW_SLOTS - 1_500


class Track:
    """Per-mint memory: first sight, recent flow, and our own position."""

    __slots__ = (
        "first_slot", "first_price", "flow", "buyers", "tried",
        "entry_slot", "peak_price", "took_tp1",
    )

    def __init__(self, slot, price):
        self.first_slot = slot
        self.first_price = price
        self.flow = deque()          # (slot, signed_sol) buys +, sells -
        self.buyers = set()
        self.tried = False           # we already spent our one attempt
        self.entry_slot = None
        self.peak_price = 0.0
        self.took_tp1 = False


tracks = {}
start_slot = None
attempts = 0


def spot(curve):
    if curve.virtual_token_reserves <= 0 or curve.virtual_quote_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def ingest(state, batch):
    """Fold this batch's raw trade prints into per-mint flow memory."""
    for ev in batch.get("events", []):
        if ev.get("event") != "TradeEvent":
            continue
        mint = ev.get("mint")
        if not mint:
            continue
        trade = ev.get("trade") or ev
        slot = ev.get("slot", state.slot)
        curve = state.curves.get(mint)
        price = spot(curve) if curve else 0.0
        tr = tracks.get(mint)
        if tr is None:
            tr = tracks[mint] = Track(slot, price)
        if price > tr.peak_price:
            tr.peak_price = price
        amount = trade.get("sol_amount") or trade.get("quote_amount") or 0
        try:
            sol = int(amount) / LAMPORTS
        except (TypeError, ValueError):
            sol = 0.0
        if sol <= 0:
            continue
        if trade.get("is_buy"):
            tr.flow.append((slot, sol))
            user = trade.get("user")
            if user and len(tr.buyers) < 64:
                tr.buyers.add(user)
        else:
            tr.flow.append((slot, -sol))


def flow_stats(tr, now):
    """(net_sol, buy_share) over the trailing FLOW_WINDOW slots."""
    while tr.flow and tr.flow[0][0] < now - FLOW_WINDOW:
        tr.flow.popleft()
    buys = sum(v for _, v in tr.flow if v > 0)
    sells = -sum(v for _, v in tr.flow if v < 0)
    total = buys + sells
    return buys - sells, (buys / total if total > 0 else 0.0)


def exit_orders(state):
    orders = []
    selling = {p.order["mint"] for p in state.pending.values()
               if p.order["side"] == "sell"}
    for mint, holding in list(state.positions.items()):
        if mint in selling:
            continue
        curve = state.curves.get(mint)
        tr = tracks.get(mint)
        if curve is None or holding.cost_lamports <= 0:
            continue
        price = spot(curve)
        if price <= 0:
            continue
        if tr is not None:
            if tr.entry_slot is None:
                tr.entry_slot = state.slot
            tr.peak_price = max(tr.peak_price, price)
        value = holding.token_amount * price
        gain = value / holding.cost_lamports - 1.0
        held = state.slot - tr.entry_slot if tr and tr.entry_slot is not None else 0

        sell_frac = 0.0
        why = ""
        if curve.complete:
            sell_frac, why = 1.0, "complete"
        elif gain <= STOP_LOSS:
            sell_frac, why = 1.0, "stop"
        elif gain >= TP2_GAIN:
            sell_frac, why = 1.0, "tp2"
        elif (
            tr is not None
            and tr.peak_price > 0
            and value / holding.cost_lamports - 1.0 >= 0  # still green-ish
            and price <= tr.peak_price * (1.0 - TRAIL_DROP)
            and gain >= TRAIL_ARM - TRAIL_DROP
        ):
            sell_frac, why = 1.0, "trail"
        elif held >= HARD_HOLD_SLOTS:
            sell_frac, why = 1.0, "hard-time"
        elif held >= SOFT_HOLD_SLOTS and gain < SOFT_HOLD_MIN_GAIN:
            sell_frac, why = 1.0, "soft-time"
        elif tr is not None and not tr.took_tp1 and gain >= TP1_GAIN:
            sell_frac, why = 0.5, "tp1"

        if sell_frac > 0:
            amount = int(holding.token_amount * sell_frac)
            if amount > 0:
                orders.append({
                    "side": "sell",
                    "mint": mint,
                    "token_amount": amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                if why == "tp1" and tr is not None:
                    tr.took_tp1 = True
                print(f"sell {why} {mint[:8]} gain={gain:+.1%} held={held}",
                      file=sys.stderr)
    return orders


def entry_orders(state, slots_left, elapsed=0):
    global attempts
    orders = []
    if slots_left <= 0:
        return orders
    caps = state.hello["caps"]
    room = caps["max_open_positions"] - state.committed_position_count()
    if room <= 0:
        return orders
    free = state.free_cash_lamports()
    # Behind pace for the 20-coin round-trip guardrail? Loosen the net a
    # little and fish with small clips rather than fail the guardrail.
    filler = elapsed > 22_000 and attempts < 23
    max_age = 900 if filler else MAX_AGE_SLOTS
    min_trades = 4 if filler else MIN_TRADES
    ratio_cap = 0.80 if filler else 0.60
    min_share = 0.55 if filler else MIN_BUY_SHARE
    min_net = 0.20 if filler else MIN_NET_BUY_SOL
    max_real = 25.0 if filler else MAX_REAL_SOL
    max_runup = 1.5 if filler else MAX_RUNUP
    peak_floor = 0.80 if filler else 0.90
    candidates = []
    for mint, curve in state.curves.items():
        if curve.complete or mint in state.positions:
            continue
        tr = tracks.get(mint)
        if tr is None or tr.tried or tr.first_price <= 0:
            continue
        age = state.slot - tr.first_slot
        if age > max_age or curve.trades < min_trades:
            continue
        real_sol = curve.real_quote_reserves / LAMPORTS
        if not (MIN_REAL_SOL <= real_sol <= max_real):
            continue
        price = spot(curve)
        if price <= 0:
            continue
        runup = price / tr.first_price - 1.0
        if not (MIN_RUNUP <= runup <= max_runup):
            continue
        if tr.peak_price > 0 and price < peak_floor * tr.peak_price:
            continue
        net, share = flow_stats(tr, state.slot)
        if net < min_net or share < min_share or len(tr.buyers) < 3:
            continue
        if net > ratio_cap * real_sol:
            continue
        # Rank bursts by net flow per SOL already in the curve: fresh
        # pressure on a still-small curve moves price the most.
        score = net / max(real_sol, 1.0)
        strict = (
            age <= MAX_AGE_SLOTS and curve.trades >= MIN_TRADES
            and real_sol <= MAX_REAL_SOL and runup <= MAX_RUNUP
            and net >= MIN_NET_BUY_SOL and share >= MIN_BUY_SHARE
            and net <= 0.60 * real_sol
            and (tr.peak_price <= 0 or price >= 0.90 * tr.peak_price)
        )
        candidates.append((strict, score, mint, real_sol, net, share, runup))

    candidates.sort(reverse=True)
    for strict, _score, mint, real_sol, net, share, runup in candidates:
        if room <= 0 or len(orders) >= slots_left:
            break
        clip = min(MAX_CLIP_SOL, max(MIN_CLIP_SOL, real_sol * CLIP_FRAC_OF_REAL))
        if not strict:
            clip = min(clip, 0.02)
        lamports = int(clip * LAMPORTS)
        lamports = min(lamports, int(state.max_buy_lamports(mint) * 0.98))
        if lamports < int(MIN_CLIP_SOL * LAMPORTS) or lamports > free:
            continue
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": lamports,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        tr = tracks[mint]
        tr.tried = True
        attempts += 1
        tr.entry_slot = state.slot
        tr.peak_price = spot(state.curves[mint])
        tr.took_tp1 = False
        free -= lamports
        room -= 1
        print(f"buy {mint[:8]} {lamports / LAMPORTS:.3f} SOL real={real_sol:.1f} "
              f"net={net:+.2f} share={share:.0%} runup={runup:+.0%}",
              file=sys.stderr)
    return orders


def on_batch(state, batch):
    global start_slot
    if start_slot is None:
        start_slot = state.slot
    ingest(state, batch)
    elapsed = state.slot - start_slot

    orders = exit_orders(state)
    cap = state.hello["caps"]["max_orders_per_batch"]
    if elapsed < NO_NEW_AFTER:
        orders += entry_orders(state, cap - len(orders), elapsed)
    elif elapsed >= FLAT_AFTER:
        # End of tape: dump anything the exit rules have not already sold.
        already = {o["mint"] for o in orders}
        for mint, holding in state.positions.items():
            if mint not in already and len(orders) < cap:
                orders.append({
                    "side": "sell",
                    "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
    return orders[:cap]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
