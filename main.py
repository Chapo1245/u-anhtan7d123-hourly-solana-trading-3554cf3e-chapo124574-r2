#!/usr/bin/env python3
"""Hourly Solana trading bot: slow momentum rotation with a cash gate.

Strategy (designed for a 72-hour final window, 7 assets, 25% max weight,
10 bps fee + 5 bps slippage, fills at the next bar's open):

1. Start equal-weight across the whole universe so an immediate rally is
   never missed while indicators warm up.
2. Every 12 bars, score each asset by blended 18h/36h momentum with a
   penalty for trading below its 18-bar mean. Hold only the top four
   positive scores. Total exposure scales with breadth (the share of
   assets scoring positive): broad strength stays fully invested, mixed
   tape holds about 60%, and a broad downtrend goes mostly or fully to
   cash -- cash is what beats buy-and-hold when the market falls.
3. Between rebalances, an hourly stop exits any position trading 6%
   below its average entry cost, cutting losers before they compound.
4. Turnover is kept low on purpose: a 12-bar cadence and a minimum
   trade size of 2.5% of equity avoid paying fees to whipsaw noise.
   On the dev window this cadence beat faster rotations (3-6 bars)
   by a wide margin in every 72-bar slice tested.
"""

import json
import sys

REBALANCE_EVERY = 12
TOP_N = 4
STOP_LOSS = 0.94
MIN_TRADE_FRAC = 0.025
MAX_WEIGHT = 0.245  # buffer under the 25% cap for next-open price moves
MAX_SLIPPAGE_BPS = 200  # meme pairs can gap between decision and fill


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.price_scale = {s["symbol"]: s["price_scale"] for s in hello["symbols"]}
        self.qty_scale = {s["symbol"]: s["qty_scale"] for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars") or 0)
        self.closes = {s: [] for s in self.symbols}
        self.started = False
        self.bars_seen = 0

    def momentum(self, symbol, lookback):
        hist = self.closes[symbol]
        if len(hist) < 2:
            return 0.0
        past = hist[-1 - lookback] if len(hist) > lookback else hist[0]
        if past <= 0:
            return 0.0
        return hist[-1] / past - 1.0

    def score(self, symbol):
        value = 0.5 * self.momentum(symbol, 18) + 0.5 * self.momentum(symbol, 36)
        hist = self.closes[symbol][-18:]
        if hist and hist[-1] < sum(hist) / len(hist):
            value -= 0.01
        return value

    def target_weights(self):
        scores = {s: self.score(s) for s in self.symbols}
        ranked = sorted(self.symbols, key=lambda s: -scores[s])
        breadth = sum(1 for s in self.symbols if scores[s] > 0) / len(self.symbols)
        mean_score = sum(scores.values()) / len(self.symbols)
        if mean_score < -0.015 and breadth < 0.3:
            return {s: 0.0 for s in self.symbols}
        top = [s for s in ranked if scores[s] > 0][:TOP_N]
        if not top:
            return {s: 0.0 for s in self.symbols}
        if breadth >= 0.55:
            exposure = 1.0
        elif breadth >= 0.35:
            exposure = 0.6
        else:
            exposure = 0.35
        per_asset = min(MAX_WEIGHT, exposure / len(top))
        return {s: (per_asset if s in top else 0.0) for s in self.symbols}

    def orders_for_targets(self, seq, targets, account):
        equity = int(account["equity_quote_units"])
        cash = int(account["cash_quote_units"])
        if equity <= 0:
            return []
        positions = {p["symbol"]: p for p in account["positions"]}
        sells = []
        buys = []
        expected_proceeds = 0
        for symbol in self.symbols:
            price = self.closes[symbol][-1] if self.closes[symbol] else 0.0
            pos = positions.get(symbol)
            qty_raw = int(pos["qty"]) if pos else 0
            qty_units = qty_raw / (10 ** self.qty_scale[symbol])
            current_value = qty_units * price * (10 ** self.quote_scale)
            target_value = targets.get(symbol, 0.0) * equity
            diff = target_value - current_value
            if abs(diff) < MIN_TRADE_FRAC * equity:
                continue
            if diff < 0 and qty_raw > 0:
                if target_value <= 0:
                    sell_qty = qty_raw
                else:
                    sell_frac = min(1.0, -diff / current_value) if current_value > 0 else 1.0
                    sell_qty = int(qty_raw * sell_frac)
                if sell_qty > 0:
                    sells.append({
                        "side": "sell",
                        "client_id": f"s{seq}-{symbol}",
                        "symbol": symbol,
                        "qty": str(sell_qty),
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                    expected_proceeds += int(-diff * 0.98)
            elif diff > 0:
                buys.append((symbol, int(diff)))
        # Buys are funded by cash on hand plus most of the expected sell
        # proceeds (sells are listed first); scale down if still short so
        # orders are not rejected for insufficient cash.
        budget = cash + expected_proceeds
        total_buy = sum(amount for _, amount in buys)
        orders = list(sells)
        for symbol, amount in buys:
            if total_buy > budget and total_buy > 0:
                amount = int(amount * budget / total_buy)
            if amount >= 1_000_000:  # min notional: 1 USDC
                orders.append({
                    "side": "buy",
                    "client_id": f"b{seq}-{symbol}",
                    "symbol": symbol,
                    "notional_quote_units": str(amount),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
        return orders[:16]

    def stop_orders(self, seq, account):
        orders = []
        for pos in account["positions"]:
            symbol = pos["symbol"]
            qty_raw = int(pos["qty"])
            cost = int(pos["cost_quote_units"])
            if qty_raw <= 0 or cost <= 0 or not self.closes.get(symbol):
                continue
            qty_units = qty_raw / (10 ** self.qty_scale[symbol])
            entry_price = (cost / (10 ** self.quote_scale)) / qty_units
            if self.closes[symbol][-1] < entry_price * STOP_LOSS:
                orders.append({
                    "side": "sell",
                    "client_id": f"x{seq}-{symbol}",
                    "symbol": symbol,
                    "qty": str(qty_raw),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
        return orders

    def on_batch(self, msg):
        seq = msg["seq"]
        for bar in msg["bars"]:
            symbol = bar["symbol"]
            if symbol in self.closes:
                self.closes[symbol].append(
                    int(bar["c"]) / (10 ** self.price_scale[symbol])
                )
        self.bars_seen += 1
        account = msg["account"]
        if seq < self.warmup:
            return []
        if not self.started:
            self.started = True
            equal = {s: min(MAX_WEIGHT, 1.0 / len(self.symbols)) for s in self.symbols}
            return self.orders_for_targets(seq, equal, account)
        elapsed = self.bars_seen - 1 - self.warmup
        if elapsed > 0 and elapsed % REBALANCE_EVERY == 0:
            return self.orders_for_targets(seq, self.target_weights(), account)
        return self.stop_orders(seq, account)


def main():
    bot = None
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
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            try:
                orders = bot.on_batch(msg)
            except Exception:
                orders = []
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders}
            ) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
