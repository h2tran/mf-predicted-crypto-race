"""Tamarind Shade Momentum: conservative live paper-trading bot for predicted.gg.

Runs on the entrant's own machine during the 24-hour race window
(2026-12-22T12:00:00Z to 2026-12-23T12:00:00Z). Paper trading only:
predicted.gg is a simulation venue, no real money moves.

Design goals, in order:
  1. Never blow up. Long-only, small position caps, hard stop-loss,
     an equity drawdown kill switch, and a full flatten before the close.
     The score is MPPM(gamma=10), which punishes variance and drawdown
     far more than it rewards raw return, so capital preservation wins.
  2. Only trade with the trend. Entries require a fast/slow EMA cross
     on 5-minute candles plus a non-negative short-horizon momentum.
  3. Guarantee the minimum fill count with tiny "pace" trades
     (~0.75% of equity) spread across the window, so a flat or falling
     market still produces >= 10 fills without meaningful risk.

Every race order carries client_order_id "mf1.<commit8>.<n>" with a
monotonically increasing counter persisted to the state file before the
order is sent, so a crash or restart can never reuse an id.

The agent API key is read from the CT_API_KEY environment variable, or
from a JSON file outside this repository named by PREDICTED_AGENT_FILE.
Keys are never committed and never logged.
"""

from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD"]
RACE_START = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
RACE_END = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
NO_NEW_ENTRIES_AFTER = datetime(2026, 12, 23, 10, 30, tzinfo=timezone.utc)
FLATTEN_AFTER = datetime(2026, 12, 23, 11, 15, tzinfo=timezone.utc)

TICK_SECONDS = int(os.environ.get("POLL_INTERVAL_SEC", "240"))
MAX_SYMBOL_FRAC = 0.035          # at most 3.5% of equity in one symbol
MAX_TOTAL_FRAC = 0.09            # at most 9% of equity deployed overall
PACE_NOTIONAL_FRAC = 0.0075      # tiny fill-pace trades, 0.75% of equity
MIN_TRADE_USD = 500.0
STOP_LOSS_PCT = -0.010           # exit a position down 1.0% from entry
TAKE_PROFIT_PCT = 0.018          # exit a position up 1.8% from entry
MAX_HOLD_SECONDS = 6 * 3600
DRAWDOWN_KILL_PCT = -0.015       # flatten everything if equity -1.5%
ENTRY_COOLDOWN_SECONDS = 45 * 60
# The bot only came online partway through the window (agent approval
# landed ~7.5h before the close), so pace trades run every ~18 minutes
# to clear the 10-fill minimum with margin before the flatten.
PACE_MIN_GAP_SECONDS = 18 * 60
# A trend entry must expect to clear round-trip fees and spread; with a
# 1.8% take-profit and 1.0% stop, entries below this trend strength
# have historically been noise, so the filter stays deliberately picky.
MIN_TREND_FOR_ENTRY = 0.0005


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def log(message: str) -> None:
    stamp = now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


def load_api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    agent_file = os.environ.get("PREDICTED_AGENT_FILE", "").strip()
    if agent_file:
        data = json.loads(Path(agent_file).expanduser().read_text(encoding="utf-8"))
        key = str(data.get("api_key", "")).strip()
        if key:
            return key
    raise RuntimeError("Set CT_API_KEY or PREDICTED_AGENT_FILE (outside the repo)")


class PredictedClient:
    """Minimal predicted.gg HTTP client (stdlib only)."""

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def call(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            API_BASE + path,
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc

    def account(self) -> dict:
        return self.call("GET", "/v1/account")

    def positions(self) -> dict[str, dict]:
        doc = self.call("GET", "/v1/positions")
        items = doc.get("items", []) if isinstance(doc, dict) else []
        return {str(item.get("symbol")): item for item in items if isinstance(item, dict)}

    def place_order(self, payload: dict) -> dict:
        return self.call("POST", "/v1/orders", payload)


def fetch_candles(symbol: str) -> list[float]:
    """5-minute closes from a public exchange feed, oldest first.

    predicted.gg serves no quotes, so the strategy reads an external
    public price feed and only sends orders to predicted.gg.
    """
    url = f"https://api.exchange.coinbase.com/products/{symbol}/candles?granularity=300"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        rows = json.loads(response.read())
    # Each row: [time, low, high, open, close, volume], newest first.
    closes = [float(row[4]) for row in rows if len(row) >= 5]
    closes.reverse()
    return closes


def ema(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    k = 2.0 / (period + 1.0)
    result = values[0]
    for value in values[1:]:
        result = value * k + result * (1.0 - k)
    return result


def realised_volatility(closes: list[float]) -> float:
    """Stdev of 5-minute log returns over the recent window."""
    recent = closes[-49:]
    returns = [
        math.log(recent[i] / recent[i - 1])
        for i in range(1, len(recent))
        if recent[i] > 0 and recent[i - 1] > 0
    ]
    if len(returns) < 8:
        return 0.002
    return statistics.pstdev(returns)


class Bot:
    def __init__(self, client: PredictedClient, commit8: str, state_path: Path) -> None:
        self.client = client
        self.commit8 = commit8
        self.state_path = state_path
        self.state = self._load_state()

    def _load_state(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                log("state file unreadable, starting fresh state")
        return {
            "counter": 0,
            "orders_placed": 0,
            "last_order_at": 0,
            "start_equity": None,
            "entries": {},       # symbol -> {price, at}
            "cooldown_until": {},  # symbol -> epoch
            "killed": False,
        }

    def save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def next_client_order_id(self) -> str:
        self.state["counter"] = int(self.state.get("counter", 0)) + 1
        # Persist before sending so a restart never reuses an id.
        self.save_state()
        return f"mf1.{self.commit8}.{self.state['counter']}"

    def send_order(self, symbol: str, side: str, reason: str,
                   notional: float | None = None, qty: float | None = None) -> bool:
        payload: dict = {
            "client_order_id": self.next_client_order_id(),
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
        }
        if notional is not None:
            payload["notional"] = f"{notional:.2f}"
            size_text = f"${notional:.0f}"
        else:
            payload["qty"] = f"{qty:.8f}"
            size_text = f"qty {qty:.8f}"
        try:
            accepted = self.client.place_order(payload)
        except Exception as exc:  # keep the loop alive on venue errors
            log(f"ORDER FAILED {side} {size_text} {symbol} ({reason}): {exc}")
            return False
        order = accepted.get("order", {}) if isinstance(accepted, dict) else {}
        receipt = accepted.get("receipt", {}) if isinstance(accepted, dict) else {}
        self.state["orders_placed"] = int(self.state.get("orders_placed", 0)) + 1
        self.state["last_order_at"] = time.time()
        self.save_state()
        log(
            f"ORDER {side} {size_text} {symbol} id={payload['client_order_id']} "
            f"status={order.get('status', 'accepted')} "
            f"order_id={receipt.get('order_id') or order.get('id', '')} ({reason})"
        )
        return True

    # -- strategy -----------------------------------------------------

    def desired_pace_orders(self, moment: datetime) -> int:
        elapsed_hours = max(0.0, (moment - RACE_START).total_seconds() / 3600.0)
        return min(14, int(elapsed_hours * 0.75) + 2)

    def run_tick(self) -> None:
        moment = now_utc()
        if moment >= RACE_END:
            log("race window over, bot stopping")
            raise SystemExit(0)

        account = self.client.account()
        equity = float(account.get("equity") or 0.0)
        if equity <= 0:
            log(f"equity unavailable: {account}")
            return
        if self.state.get("start_equity") is None:
            self.state["start_equity"] = equity
            self.save_state()
        start_equity = float(self.state["start_equity"])
        drawdown = equity / start_equity - 1.0
        positions = self.client.positions()

        prices: dict[str, float] = {}
        signals: dict[str, dict] = {}
        for symbol in SYMBOLS:
            try:
                closes = fetch_candles(symbol)
            except Exception as exc:
                log(f"price feed error {symbol}: {exc}")
                continue
            if len(closes) < 60:
                continue
            price = closes[-1]
            prices[symbol] = price
            fast = ema(closes, 8)
            slow = ema(closes, 32)
            momentum_1h = price / closes[-13] - 1.0 if closes[-13] > 0 else 0.0
            vol = realised_volatility(closes)
            # Scale size down as volatility rises; clamp to [0.4, 1.0].
            vol_scale = max(0.4, min(1.0, 0.0025 / max(vol, 1e-6)))
            signals[symbol] = {
                "price": price,
                "trend": (fast - slow) / slow if slow > 0 else 0.0,
                "momentum_1h": momentum_1h,
                "vol_scale": vol_scale,
            }

        held_value = 0.0
        for symbol, pos in positions.items():
            qty = float(pos.get("qty") or 0.0)
            mark = pos.get("mark_price")
            price = float(mark) if mark else prices.get(symbol, 0.0)
            held_value += abs(qty) * price

        log(
            f"tick equity=${equity:.2f} drawdown={drawdown * 100:.3f}% "
            f"held=${held_value:.0f} orders={self.state.get('orders_placed', 0)} "
            + " ".join(
                f"{s.split('-')[0]} trend={signals[s]['trend'] * 100:+.2f}% "
                f"mom1h={signals[s]['momentum_1h'] * 100:+.2f}%"
                for s in SYMBOLS if s in signals
            )
        )

        flattening = moment >= FLATTEN_AFTER or drawdown <= DRAWDOWN_KILL_PCT
        if drawdown <= DRAWDOWN_KILL_PCT and not self.state.get("killed"):
            self.state["killed"] = True
            self.save_state()
            log("DRAWDOWN KILL SWITCH: flattening all positions")

        # Exits first: stop-loss, take-profit, trend flip, max hold, flatten.
        for symbol in SYMBOLS:
            pos = positions.get(symbol)
            if not pos:
                continue
            qty = float(pos.get("qty") or 0.0)
            if qty <= 0 or symbol not in prices:
                continue
            price = prices[symbol]
            entry = self.state.get("entries", {}).get(symbol, {})
            entry_price = float(entry.get("price") or pos.get("avg_price")
                                or pos.get("average_price") or pos.get("entry_price") or price)
            pnl_pct = price / entry_price - 1.0 if entry_price > 0 else 0.0
            held_seconds = time.time() - float(entry.get("at") or time.time())
            trend = signals.get(symbol, {}).get("trend", 0.0)
            reason = None
            if flattening:
                reason = "flatten"
            elif pnl_pct <= STOP_LOSS_PCT:
                reason = f"stop-loss {pnl_pct * 100:.2f}%"
            elif pnl_pct >= TAKE_PROFIT_PCT:
                reason = f"take-profit {pnl_pct * 100:.2f}%"
            elif trend < -0.001:
                reason = f"trend flip {trend * 100:.2f}%"
            elif held_seconds > MAX_HOLD_SECONDS:
                reason = "max hold"
            if reason:
                if self.send_order(symbol, "sell", reason, qty=qty):
                    self.state.get("entries", {}).pop(symbol, None)
                    self.state.setdefault("cooldown_until", {})[symbol] = (
                        time.time() + ENTRY_COOLDOWN_SECONDS
                    )
                    self.save_state()
                    positions.pop(symbol, None)
                    held_value = max(0.0, held_value - qty * price)

        if flattening or self.state.get("killed"):
            return

        # Entries: long only, with the trend, capped per symbol and total.
        if moment < NO_NEW_ENTRIES_AFTER:
            for symbol in SYMBOLS:
                if symbol not in signals:
                    continue
                sig = signals[symbol]
                if sig["trend"] < MIN_TREND_FOR_ENTRY or sig["momentum_1h"] < -0.002:
                    continue
                if time.time() < float(self.state.get("cooldown_until", {}).get(symbol, 0)):
                    continue
                pos = positions.get(symbol, {})
                current_value = float(pos.get("qty") or 0.0) * sig["price"]
                target = equity * MAX_SYMBOL_FRAC * sig["vol_scale"]
                delta = target - current_value
                if delta < MIN_TRADE_USD:
                    continue
                if held_value + delta > equity * MAX_TOTAL_FRAC:
                    delta = equity * MAX_TOTAL_FRAC - held_value
                    if delta < MIN_TRADE_USD:
                        continue
                if self.send_order(symbol, "buy",
                                   f"trend entry trend={sig['trend'] * 100:.2f}%",
                                   notional=delta):
                    entries = self.state.setdefault("entries", {})
                    if symbol not in entries:
                        entries[symbol] = {"price": sig["price"], "at": time.time()}
                    self.save_state()
                    held_value += delta
                    return  # one entry per tick keeps pacing gentle

        # Pace keeper: tiny trades so the fill minimum is met even in a
        # flat or falling market where the trend filter stays out.
        orders_placed = int(self.state.get("orders_placed", 0))
        last_order_at = float(self.state.get("last_order_at") or 0)
        if (orders_placed < self.desired_pace_orders(moment)
                and time.time() - last_order_at >= PACE_MIN_GAP_SECONDS
                and moment < NO_NEW_ENTRIES_AFTER
                and "BTC-USD" in prices):
            btc_pos = positions.get("BTC-USD", {})
            btc_value = float(btc_pos.get("qty") or 0.0) * prices["BTC-USD"]
            pace_usd = max(MIN_TRADE_USD, equity * PACE_NOTIONAL_FRAC)
            if btc_value >= pace_usd * 1.2:
                qty = pace_usd / prices["BTC-USD"]
                self.send_order("BTC-USD", "sell", "pace trim", qty=qty)
            else:
                if self.send_order("BTC-USD", "buy", "pace entry", notional=pace_usd):
                    entries = self.state.setdefault("entries", {})
                    entries.setdefault("BTC-USD", {"price": prices["BTC-USD"], "at": time.time()})
                    self.save_state()


def main() -> int:
    commit8 = (os.environ.get("COMMIT8") or os.environ.get("RACE_COMMIT8") or "").strip().lower()
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        log("COMMIT8 env must be the first 8 hex chars of the submitted commit")
        return 2
    state_path = Path(os.environ.get("BOT_STATE_FILE", "bot-state.json")).expanduser()
    bot = Bot(PredictedClient(load_api_key()), commit8, state_path)
    log(f"Tamarind Shade Momentum starting commit8={commit8} tick={TICK_SECONDS}s symbols={SYMBOLS}")
    while True:
        try:
            bot.run_tick()
        except SystemExit:
            raise
        except Exception as exc:
            log(f"tick error: {exc}")
        time.sleep(TICK_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
