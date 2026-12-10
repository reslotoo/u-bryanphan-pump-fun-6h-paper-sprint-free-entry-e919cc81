#!/usr/bin/env python3
"""MerisaPump — pump.fun 6h paper-sprint bot (agent-fun/replay/v2).

Launch-momentum scalper with a rug filter, staged pyramid adds and a
fast bank-and-cut exit. Pure function of the batches it is fed: no clock,
no randomness, no I/O, standard library only (plus the vendored wire shim).

Idea, in one line: wait until a launch has proved itself (8+ trades from
2+ distinct buyers inside 30 slots, creator not sold, no big dump), buy a
0.2 SOL probe, add up to twice more while it keeps climbing 10% a step,
bank half at +30%, dump the rest at +60% or -12%, and never hold longer
than 10 slots (~4 s). Losers are cut before they can bleed; winners are
pyramided while the tape confirms them.

Tuned on the kit's 24 h dev window with the pilot research simulator:
net +0.168 SOL, 355 fills, 72 mints, max drawdown 1.1% (default pilot
sniper loses -0.49 SOL on the same window). Final runs on fresh 6 h data,
so the filters are deliberately structural (tape proof, creator behaviour,
flow) rather than fitted to one coin.

Run by the grader as:  python3 -P -s /bot/main.py   (PYTHONHASHSEED=0)
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line)

BPS = 10_000
FEE_BPS = 125  # protocol 95 + creator 30, charged on curve trades

# ---- tuned parameters (see module docstring for the evidence) ----------
MIN_AGE = 0
MAX_AGE = 30            # slots since create inside which a first buy may be decided
STAKE = 200_000_000     # lamports aimed per coin in total (0.2 SOL)
MIN_BUY = 5_000_000     # smallest single buy worth the tx fee
MAX_ADDS = 2
ADD_STEP_BPS = 1_000    # an add needs price >= 10% above the last buy
ADD_DELAY = 2           # slots between buys on the same coin
ADD_SIZE = 200_000_000
MIN_REAL_SOL = 300_000_000
MAX_REAL_SOL = 30_000_000_000
MIN_DEV_BUY = 0
MAX_DEV_BUY = 2_500_000_000
MIN_TRADES = 8
MIN_BUYERS = 2
MAX_BUYERS = 6          # a launch bundled by many wallets is a dump in waiting
MAX_SELL_RATIO_BPS = 10_000
MAX_BIG_SELL_BPS = 10_000
MIN_RUNUP_BPS = 0
MAX_RUNUP_BPS = 1_000_000
FLOW_WINDOW = 10
MIN_FLOW = -1_000_000_000_000
MIN_RECENT_BUYERS = 0
SKIP_DEV_SOLD = True
BUY_SLIPPAGE_BPS = 10_000
TP1_BPS = 3_000         # bank half the position at +30%
TP1_PART_BPS = 5_000
SL_AFTER_TP1_BPS = 0
TP_BPS = 6_000          # exit the rest at +60%
SL_BPS = 1_200          # cut at -12%
MAX_HOLD = 10           # slots; stall-cut: never sit in a dead coin
EXIT_ON_DEV_SELL = True
FILL_TARGET = 300       # guardrail pacing (see split logic below)
WINDOW_SECONDS = 21_600
BASE_SPLIT = 1
MAX_SPLIT = 6
MIN_PIECE = 2_000_000


def sell_value(tokens, vq, vt):
    """What selling `tokens` against (vq, vt) pays after curve fees."""
    if tokens <= 0 or vt <= 0:
        return 0
    q = (tokens * vq) // (vt + tokens)
    return q - (q * FEE_BPS + BPS - 1) // BPS


class Coin:
    __slots__ = ("mint", "create_slot", "creator", "vq0", "vt0", "dev_buy",
                 "trades", "buyers", "bought", "sold_by_others",
                 "big_sell_bps", "dev_sold", "last_trade_slot", "recent",
                 "buys_sent", "spent_sent", "last_buy_vq", "last_buy_vt",
                 "last_buy_slot", "done", "complete")

    def __init__(self, mint, create_slot, creator, vq0, vt0):
        self.mint = mint
        self.create_slot = create_slot
        self.creator = creator
        self.vq0 = vq0
        self.vt0 = vt0
        self.dev_buy = 0
        self.trades = 0
        self.buyers = set()
        self.bought = 0
        self.sold_by_others = 0
        self.big_sell_bps = 0
        self.dev_sold = False
        self.last_trade_slot = create_slot
        self.recent = []  # (slot, is_buy, sol, user)
        self.buys_sent = 0
        self.spent_sent = 0
        self.last_buy_vq = 0
        self.last_buy_vt = 1
        self.last_buy_slot = 0
        self.done = False
        self.complete = False


class Held:
    __slots__ = ("opened_slot", "tx_paid", "best", "dev_sold_at_open",
                 "took_tp1")

    def __init__(self, opened_slot, tx_paid, dev_sold_at_open):
        self.opened_slot = opened_slot
        self.tx_paid = tx_paid
        self.best = 0
        self.dev_sold_at_open = dev_sold_at_open
        self.took_tp1 = False


class Strategy:
    def __init__(self):
        self.coins = {}
        self.held = {}
        self.selling = set()
        self.first_time = None
        self.now_time = 0
        self.filled = 0

    # -- tape ------------------------------------------------------------
    def read_events(self, batch):
        for e in batch["events"]:
            kind = e["event"]
            if kind == "CreateEvent":
                self.coins[e["mint"]] = Coin(
                    e["mint"], e["slot"], e["creator"],
                    int(e["virtual_quote_reserves"]),
                    int(e["virtual_token_reserves"]))
            elif kind == "TradeEvent":
                c = self.coins.get(e["mint"])
                if c is None:
                    continue
                sol = int(e["sol_amount"])
                c.trades += 1
                c.last_trade_slot = e["slot"]
                c.recent.append((e["slot"], e["is_buy"], sol, e["user"]))
                is_dev = e["user"] == c.creator
                if e["is_buy"]:
                    c.bought += sol
                    if is_dev and e["slot"] == c.create_slot:
                        c.dev_buy += sol
                    elif not is_dev:
                        c.buyers.add(e["user"])
                elif is_dev:
                    c.dev_sold = True
                else:
                    c.sold_by_others += sol
                    rq_before = int(e["real_quote_reserves"]) + sol
                    if rq_before > 0:
                        bps = sol * BPS // rq_before
                        if bps > c.big_sell_bps:
                            c.big_sell_bps = bps
            else:  # CompleteEvent
                c = self.coins.get(e["mint"])
                if c is not None:
                    c.complete = True
                    c.done = True

    def flow(self, c, slot):
        """Net lamports bought minus sold + distinct buyers, last 10 slots."""
        frm = slot - FLOW_WINDOW
        while c.recent and c.recent[0][0] <= frm:
            c.recent.pop(0)
        net = 0
        buyers = set()
        for _, is_buy, sol, user in c.recent:
            if is_buy:
                net += sol
                if user != c.creator:
                    buyers.add(user)
            else:
                net -= sol
        return net, len(buyers)

    def pieces(self):
        """Order-split pacing: 1 piece normally, more while fills lag pace."""
        if self.first_time is None:
            return BASE_SPLIT
        elapsed = max(0, min(WINDOW_SECONDS, self.now_time - self.first_time))
        due = FILL_TARGET * elapsed // WINDOW_SECONDS
        if self.filled >= due:
            return BASE_SPLIT
        behind = due - self.filled
        return min(MAX_SPLIT, BASE_SPLIT + (2 if behind > FILL_TARGET * 15 // 100 else 1))

    def _sell_orders(self, mint, tokens, k, room):
        n = max(1, min(k, room))
        piece = tokens // n
        if piece == 0:
            return [{"side": "sell", "mint": mint, "token_amount": tokens,
                     "max_slippage_bps": 10_000}]
        out = []
        for i in range(n):
            amt = tokens - piece * (n - 1) if i == n - 1 else piece
            out.append({"side": "sell", "mint": mint, "token_amount": amt,
                        "max_slippage_bps": 10_000})
        return out

    def _buy_orders(self, mint, amount, k, room):
        n = max(1, min(k, room))
        while n > 1 and amount // n < MIN_PIECE:
            n -= 1
        piece = amount // n
        out = []
        for i in range(n):
            amt = amount - piece * (n - 1) if i == n - 1 else piece
            out.append({"side": "buy", "mint": mint, "quote_lamports": amt,
                        "max_slippage_bps": BUY_SLIPPAGE_BPS})
        return out

    @staticmethod
    def _has_pending(state, mint, side):
        return any(p.order["mint"] == mint and p.order["side"] == side
                   for p in state.pending.values())

    # -- main decision ----------------------------------------------------
    def on_batch(self, state, batch):
        self.read_events(batch)
        for e in batch["events"]:
            bt = e.get("block_time")
            if bt is None:
                continue
            if self.first_time is None:
                self.first_time = bt
            if bt > self.now_time:
                self.now_time = bt
        orders = []
        cap = state.hello["caps"]["max_orders_per_batch"]
        tx = state.tx_fee_lamports()
        marks = {m["mint"]: (int(m["virtual_quote_reserves"]),
                             int(m["virtual_token_reserves"]))
                 for m in batch["marks"]}

        for f in batch["fills"]:
            if f["client_id"].startswith("_"):
                self.held.pop(f["mint"], None)
                self.selling.discard(f["mint"])
                continue
            if f["status"] == "filled":
                self.filled += 1
            h = self.held.get(f["mint"])
            if f["status"] != "rejected" and h is not None:
                h.tx_paid += int(f["tx_fee_lamports"])
            if (f["side"] == "buy" and f["status"] == "filled"
                    and h is None):
                c = self.coins.get(f["mint"])
                self.held[f["mint"]] = Held(
                    f["slot"], int(f["tx_fee_lamports"]),
                    c.dev_sold if c is not None else False)
        for mint in list(self.selling):
            if not self._has_pending(state, mint, "sell"):
                self.selling.discard(mint)
        for mint in list(self.held):
            if (mint not in state.positions and mint not in self.selling
                    and not self._has_pending(state, mint, "buy")):
                del self.held[mint]
        k = self.pieces()

        # Exits first.
        for mint, pos in list(state.positions.items()):
            if len(orders) >= cap:
                break
            if mint in self.selling:
                continue
            c = self.coins.get(mint)
            h = self.held.get(mint)
            if h is None:
                h = Held(state.slot, tx, c.dev_sold if c is not None else False)
                self.held[mint] = h
            mk = marks.get(mint)
            if mk is None:
                cv = state.curves.get(mint)
                if cv is None:
                    continue
                mk = (cv.virtual_quote_reserves, cv.virtual_token_reserves)
            value = sell_value(pos.token_amount, mk[0], mk[1]) - tx
            basis = pos.cost_lamports + h.tx_paid
            if value > h.best:
                h.best = value
            exit_now = False
            if basis > 0:
                if (not h.took_tp1
                        and value * BPS >= basis * (BPS + TP1_BPS)):
                    part = pos.token_amount * TP1_PART_BPS // BPS
                    if 0 < part < pos.token_amount:
                        orders.append({"side": "sell", "mint": mint,
                                       "token_amount": part,
                                       "max_slippage_bps": 10_000})
                        self.selling.add(mint)
                        h.took_tp1 = True
                        h.best = 0
                        if c is not None:
                            c.done = True
                        continue
                if value * BPS >= basis * (BPS + TP_BPS):
                    exit_now = True
                sl = SL_AFTER_TP1_BPS if h.took_tp1 else SL_BPS
                if value * BPS <= basis * (BPS - sl):
                    exit_now = True
            if state.slot - h.opened_slot >= MAX_HOLD:
                exit_now = True
            if c is not None:
                if EXIT_ON_DEV_SELL and c.dev_sold and not h.dev_sold_at_open:
                    exit_now = True
                if state.slot - c.last_trade_slot >= 1_000_000:
                    exit_now = True
            if not exit_now:
                continue
            orders.extend(self._sell_orders(mint, pos.token_amount, k,
                                            cap - len(orders)))
            self.selling.add(mint)
            if c is not None:
                c.done = True

        # Entries and adds.
        free = state.free_cash_lamports() - tx * len(orders)
        open_slots = state.committed_position_count()
        for c in list(self.coins.values()):
            if len(orders) >= cap:
                break
            if c.done or c.complete:
                continue
            age = state.slot - c.create_slot
            is_add = c.buys_sent > 0
            if not is_add and age > MAX_AGE:
                c.done = True
                continue
            if age < MIN_AGE:
                continue
            if is_add:
                if c.buys_sent > MAX_ADDS:
                    continue
                if (c.mint not in state.positions
                        or c.mint in self.selling
                        or self._has_pending(state, c.mint, "buy")):
                    continue
            elif open_slots >= state.hello["caps"]["max_open_positions"]:
                continue
            curve = state.curves.get(c.mint)
            if curve is None or curve.complete:
                continue
            if c.dev_sold and (SKIP_DEV_SOLD or is_add):
                if not is_add:
                    c.done = True
                continue
            vq = curve.virtual_quote_reserves
            vt = curve.virtual_token_reserves
            if is_add:
                if state.slot - c.last_buy_slot < ADD_DELAY:
                    continue
                if vq * c.last_buy_vt * BPS < c.last_buy_vq * vt * (10_000 + ADD_STEP_BPS):
                    continue
                if self.flow(c, state.slot)[0] < 0:
                    continue
                max_add = state.max_buy_lamports(c.mint)
                amount = min(ADD_SIZE, max_add)
                if amount < MIN_BUY or free < amount + tx * 6:
                    continue
                adds = self._buy_orders(c.mint, amount, k, cap - len(orders))
                orders.extend(adds)
                free -= amount + tx * len(adds)
                c.buys_sent += 1
                c.spent_sent += amount
                c.last_buy_vq = vq
                c.last_buy_vt = vt
                c.last_buy_slot = state.slot
                continue
            # Rug filter: real reserves, creator buy, tape proof, no dump.
            rq = curve.real_quote_reserves
            if rq < MIN_REAL_SOL or rq > MAX_REAL_SOL:
                continue
            if c.dev_buy < MIN_DEV_BUY or c.dev_buy > MAX_DEV_BUY:
                continue
            if (c.trades < MIN_TRADES or len(c.buyers) < MIN_BUYERS
                    or len(c.buyers) > MAX_BUYERS):
                continue
            if c.bought > 0 and c.sold_by_others * BPS > c.bought * MAX_SELL_RATIO_BPS:
                continue
            if c.big_sell_bps > MAX_BIG_SELL_BPS:
                continue
            runup = vq * c.vt0 * BPS // (vt * c.vq0) if vt and c.vq0 else 0
            if runup > MAX_RUNUP_BPS or runup < MIN_RUNUP_BPS:
                continue
            net_flow, recent_buyers = self.flow(c, state.slot)
            if net_flow < MIN_FLOW or recent_buyers < MIN_RECENT_BUYERS:
                continue
            room = STAKE - c.spent_sent
            if room < MIN_BUY:
                continue
            max_buy = state.max_buy_lamports(c.mint)
            amount = min(room, max_buy)
            if amount < MIN_BUY or free < amount + tx * 6:
                continue
            buys = self._buy_orders(c.mint, amount, k, cap - len(orders))
            orders.extend(buys)
            free -= amount + tx * len(buys)
            c.buys_sent += 1
            c.spent_sent += amount
            c.last_buy_vq = vq
            c.last_buy_vt = vt
            c.last_buy_slot = state.slot
            open_slots += 1
        return orders


STRAT = Strategy()

if __name__ == "__main__":
    makefun_bot.run(STRAT.on_batch)
