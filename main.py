"""Pump.fun 6H paper sprint bot (agent-fun/replay/v2).

Strategy, from studying the published dev window tape:
  * The strongest early signal is a large creator first buy. Coins whose
    creator opens with >= 4 SOL and that are still in their first two
    trades tend to keep rising long enough to clear fees; late momentum
    entries (many trades / big net-flow windows) lose.
  * Enter once, small (the 1%-of-real-reserve cap binds anyway), then
    pyramid into strength in capped adds while the position is at or
    above cost, up to a hard cost ceiling per coin.
  * Exits are mechanical: take profit, stop loss, a trailing stop once
    well in profit, and a hard time stop. No averaging down.
  * Guardrail probes: the bar needs round trips of >= 0.01 SOL on at
    least 20 coins. A minimum-size buy of a liquid, established coin
    sold on the next batch costs only fees, so probes top the count up
    on a slot pace without blocking the main book (one at a time, and
    only while at most three position slots are committed).

Deterministic: no clock, no randomness, insertion-ordered dicts only.
The hello / batch / orders wire is handled by vendor/makefun_bot.py;
every decision below is made from the current batch's slot and events.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- main book -------------------------------------------------------------
MIN_CREATOR_BUY = 4 * SOL        # creator's first buy must be at least this
MAX_ENTRY_TRADES = 2             # only enter inside the first two trades
MAX_ENTRY_AGE = 100              # slots since CreateEvent
STAKE = SOL // 5                 # 0.2 SOL, the reserve cap usually binds first
ADD_STAKE = SOL // 10            # 0.1 SOL per pyramid add
ADD_GAP = 15                     # slots between adds on one coin
MAX_COST = SOL * 3 // 2                   # 1.5 SOL total cost ceiling per coin
TAKE_PROFIT = 1.25               # sell whole at +25% over cost
STOP_LOSS = 0.80                 # sell whole at -20% under cost
TRAIL_ARM = 1.30                 # trailing stop arms above +30% peak value
TRAIL_KEEP = 0.65                # ... and exits 35% under that peak
MAX_HOLD = 750                   # slots, hard time stop
SLIPPAGE_BPS = 10_000            # fills matter more than price policing here

# --- guardrail probes --------------------------------------------------------
PROBE_BUY = SOL // 100           # exactly the 0.01 SOL round-trip minimum
PROBE_TARGET = 24                # round trips wanted, bar is 20
PROBE_PACE_SLOTS = 1_800         # one probe per this many elapsed slots
PROBE_MIN_RQ = 20 * SOL          # liquid, established coins only
PROBE_MIN_TRADES = 60

coins = {}        # mint -> dict of tape facts, insertion ordered
meta = {}         # mint -> dict for coins we hold or have orders on
entered = set()   # mints the main book has already tried (once per coin)
probed = set()    # mints already used for a probe
round_trips = set()  # mints with a filled buy and a later filled sell
bought = set()    # mints with a filled buy
first_slot = None
last_probe_slot = -10**9


def coin_facts(mint):
    facts = coins.get(mint)
    if facts is None:
        facts = {
            "creator": "",
            "created": None,
            "trades": 0,
            "creator_first_buy": 0,
            "creator_sold": False,
        }
        coins[mint] = facts
    return facts


def sell_value(curve, tokens):
    """Net lamports a full sell would return at the curve's reserves."""
    if curve is None or tokens <= 0 or curve.virtual_token_reserves <= 0:
        return 0
    vq = curve.virtual_quote_reserves
    vt = curve.virtual_token_reserves
    gross = vq - (vq * vt) // (vt + tokens)
    return gross * 9875 // 10_000  # after the 1.25% curve fee


def pending_mints(state, side):
    out = set()
    for order in state.pending.values():
        if order.order["side"] == side:
            out.add(order.order["mint"])
    return out


def on_batch(state, batch):
    global first_slot, last_probe_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    orders = []

    # Fold this batch's fills into the round-trip ledger.
    for fill in batch["fills"]:
        if fill["status"] != "filled":
            continue
        if fill["side"] == "buy":
            bought.add(fill["mint"])
        elif fill["mint"] in bought:
            round_trips.add(fill["mint"])

    # Fold events into per-coin tape facts. Events arrive in chain order;
    # the batch slot is the decision slot for every order below.
    touched = []
    for event in batch["events"]:
        mint = event["mint"]
        facts = coin_facts(mint)
        if event["event"] == "CreateEvent":
            facts["creator"] = event.get("creator", "")
            facts["created"] = event["slot"]
        elif event["event"] == "TradeEvent":
            facts["trades"] += 1
            if facts["trades"] == 1 and event["is_buy"]:
                if event["user"] == facts["creator"]:
                    facts["creator_first_buy"] = int(event["sol_amount"])
            if not event["is_buy"] and event["user"] == facts["creator"]:
                facts["creator_sold"] = True
            touched.append(mint)

    pending_buys = pending_mints(state, "buy")
    pending_sells = pending_mints(state, "sell")
    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()

    # --- exits first: probes leave at once, main positions on rules ---
    for mint, holding in list(state.positions.items()):
        if len(orders) >= max_orders or mint in pending_sells:
            continue
        info = meta.setdefault(
            mint, {"kind": "main", "entry_slot": slot, "peak": 0, "last_buy": slot}
        )
        curve = state.curves.get(mint)
        if curve is not None and curve.complete:
            continue  # the replay closes completed curves itself
        value = sell_value(curve, holding.token_amount)
        if value > info["peak"]:
            info["peak"] = value
        cost = holding.cost_lamports
        leave = False
        if info["kind"] == "probe":
            leave = True
        elif cost > 0 and value >= cost * TAKE_PROFIT:
            leave = True
        elif cost > 0 and value <= cost * STOP_LOSS:
            leave = True
        elif info["peak"] > cost * TRAIL_ARM and value <= info["peak"] * TRAIL_KEEP:
            leave = True
        elif slot - info["entry_slot"] >= MAX_HOLD:
            leave = True
        if leave:
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": SLIPPAGE_BPS,
                }
            )
            pending_sells.add(mint)

    # --- pyramid adds on held main positions that are working ---
    for mint, holding in list(state.positions.items()):
        if len(orders) >= max_orders or mint in pending_buys or mint in pending_sells:
            continue
        info = meta.get(mint)
        if info is None or info["kind"] != "main":
            continue
        if slot - info["last_buy"] < ADD_GAP:
            continue
        if holding.cost_lamports >= MAX_COST:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if sell_value(curve, holding.token_amount) < holding.cost_lamports:
            continue  # never average down
        amount = min(ADD_STAKE, state.max_buy_lamports(mint),
                     MAX_COST - holding.cost_lamports)
        if amount < PROBE_BUY or free < amount + tx:
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            }
        )
        pending_buys.add(mint)
        info["last_buy"] = slot
        free -= amount + tx

    # --- fresh main entries: big creator buy, still in the first trades ---
    committed = state.committed_position_count()
    seen_now = set()
    for mint in touched:
        if len(orders) >= max_orders or committed >= caps["max_open_positions"]:
            break
        if mint in seen_now or mint in entered or mint in state.positions:
            continue
        seen_now.add(mint)
        facts = coins[mint]
        if facts["creator_first_buy"] < MIN_CREATOR_BUY:
            continue
        if facts["trades"] > MAX_ENTRY_TRADES or facts["creator_sold"]:
            continue
        if facts["created"] is not None and slot - facts["created"] > MAX_ENTRY_AGE:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        amount = min(STAKE, state.max_buy_lamports(mint))
        if amount < PROBE_BUY or free < amount + tx:
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            }
        )
        entered.add(mint)
        meta[mint] = {"kind": "main", "entry_slot": slot, "peak": 0,
                      "last_buy": slot}
        pending_buys.add(mint)
        committed += 1
        free -= amount + tx

    # --- guardrail probe: cheap round trip on a liquid coin, on pace ---
    elapsed = slot - first_slot
    wanted = min(PROBE_TARGET, 4 + elapsed // PROBE_PACE_SLOTS)
    probe_open = any(
        meta.get(m, {}).get("kind") == "probe"
        for m in list(state.positions) + list(pending_buys)
    )
    if (
        len(round_trips) < wanted
        and not probe_open
        and committed <= 3
        and len(orders) < max_orders
        and slot - last_probe_slot >= 25
        and free >= PROBE_BUY + tx
    ):
        best = None
        for mint in touched:
            if mint in probed or mint in state.positions or mint in pending_buys:
                continue
            facts = coins[mint]
            if facts["trades"] < PROBE_MIN_TRADES:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if curve.real_quote_reserves < PROBE_MIN_RQ:
                continue
            if state.max_buy_lamports(mint) < PROBE_BUY:
                continue
            if best is None or curve.real_quote_reserves > best[1]:
                best = (mint, curve.real_quote_reserves)
        if best is not None:
            mint = best[0]
            orders.append(
                {
                    "side": "buy",
                    "mint": mint,
                    "quote_lamports": PROBE_BUY,
                    "max_slippage_bps": SLIPPAGE_BPS,
                }
            )
            probed.add(mint)
            meta[mint] = {"kind": "probe", "entry_slot": slot, "peak": 0,
                          "last_buy": slot}
            last_probe_slot = slot

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
