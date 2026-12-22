"""Paper exchange that trades against Polymarket's *real* public order books.

``PaperExchangeClient`` fills everything at a fixed 0.50 and never settles anything, which makes a
paper run meaningless as a profitability test. This client keeps the same interface but:

* reads the real CLOB order book (public, no credentials) and fills BUY orders by walking the real
  asks up to the order's price cap, so slippage and thin books show up;
* charges the taker fee advertised by Gamma for the market (``feeSchedule``);
* persists cash and positions to a JSON file, so a restart neither forgets positions nor buys the
  same market twice;
* settles positions when Gamma reports the market closed with a clean outcome, crediting
  ``shares * final_price`` to cash and recording realised P&L.

No private key, wallet or on-chain call is involved.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from bot.exchange.paper import PaperExchangeClient
from bot.models import (
    MarketOrderIntent,
    MarketRules,
    OrderBookLevel,
    OrderBookSnapshot,
    OrderReadiness,
    OrderResult,
    Side,
)

logger = logging.getLogger(__name__)

CLOB_HOST = "https://clob.polymarket.com"
GAMMA_HOST = "https://gamma-api.polymarket.com"
STATE_VERSION = 1
HTTP_TIMEOUT_SEC = 15.0

# The strategy treats these message fragments as a clean "nothing was bought" rejection
# (see DEFINITIVE_NO_FILL_FRAGMENTS in bot.strategy.nothing_happens).
REJECT_PREFIX = "no orders found to match"
REJECT_MIN_SIZE = "lower than the minimum"


class PaperRejection(RuntimeError):
    """Order not filled. The message always carries a fragment the strategy treats as definitive."""


def _http_json(url: str, timeout: float = HTTP_TIMEOUT_SEC) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "nothing-happens-paper/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _json_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def taker_fee_per_share(price: float, rate: float, exponent: float) -> float:
    """Polymarket taker fee per share: rate * (p * (1 - p)) ** exponent (zero when rate is zero)."""
    if rate <= 0 or price <= 0 or price >= 1:
        return 0.0
    return rate * (price * (1.0 - price)) ** exponent


def resolve_market_outcome(market: dict, token_id: str) -> float | None:
    """Final price (0..1) of ``token_id`` if the Gamma market record is cleanly resolved, else None."""
    if not market.get("closed"):
        return None
    status = market.get("umaResolutionStatus")
    if status not in (None, "", "resolved"):
        return None
    tokens = [str(t) for t in _json_list(market.get("clobTokenIds"))]
    prices = [_f(p, -1.0) for p in _json_list(market.get("outcomePrices"))]
    if token_id not in tokens or len(prices) != len(tokens) or not prices:
        return None
    if any(p < 0.0 or p > 1.0 for p in prices) or abs(sum(prices) - 1.0) > 0.02:
        return None
    return prices[tokens.index(token_id)]


class LiveBookPaperExchangeClient(PaperExchangeClient):
    def __init__(
        self,
        *,
        state_path: str | os.PathLike = "paper_state.json",
        initial_balance: float = 1000.0,
        clob_host: str = CLOB_HOST,
        gamma_host: str = GAMMA_HOST,
        fee_rate_override: float | None = None,
        mark_ttl_sec: float = 300.0,
        fetch_json: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(initial_collateral_balance=initial_balance)
        self._clob = clob_host.rstrip("/")
        self._gamma = gamma_host.rstrip("/")
        self._fee_override = fee_rate_override
        self._mark_ttl = float(mark_ttl_sec)
        self._fetch = fetch_json or _http_json
        self._now = clock
        self._lock = threading.RLock()
        self._path = Path(state_path)
        self._meta_cache: dict[str, dict] = {}
        self._state = self._load_state(float(initial_balance))

    # ------------------------------------------------------------------ persistence
    def _load_state(self, initial_balance: float) -> dict:
        if self._path.exists():
            with self._path.open() as handle:
                state = json.load(handle)
            if state.get("version") != STATE_VERSION:
                raise RuntimeError(f"unsupported paper state version in {self._path}")
            logger.info(
                "paper_state_loaded",
                extra={
                    "path": str(self._path),
                    "cash": state.get("cash"),
                    "open_positions": len(state.get("positions", {})),
                    "closed_positions": len(state.get("closed", [])),
                },
            )
            return state
        return {
            "version": STATE_VERSION,
            "created_at": self._now(),
            "initial_balance": initial_balance,
            "cash": initial_balance,
            "counter": 0,
            "positions": {},
            "closed": [],
        }

    def _save(self) -> None:
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        with tmp.open("w") as handle:
            json.dump(self._state, handle, indent=1)
        os.replace(tmp, self._path)

    # ------------------------------------------------------------------ market data
    def get_order_book(self, token_id: str) -> OrderBookSnapshot:
        payload = self._fetch(f"{self._clob}/book?{urllib.parse.urlencode({'token_id': token_id})}")

        def levels(rows: Any) -> tuple[OrderBookLevel, ...]:
            out = []
            for row in rows or []:
                price, size = _f(row.get("price")), _f(row.get("size"))
                if price > 0 and size > 0:
                    out.append(OrderBookLevel(price=price, size=size))
            return tuple(out)

        return OrderBookSnapshot(
            token_id=token_id,
            bids=levels(payload.get("bids")),
            asks=levels(payload.get("asks")),
            tick_size=_f(payload.get("tick_size"), 0.01),
            min_order_size=_f(payload.get("min_order_size"), 1.0),
            timestamp=int(_f(payload.get("timestamp"), self._now() * 1000)),
        )

    def get_mid_price(self, token_id: str) -> float:
        payload = self._fetch(f"{self._clob}/midpoint?{urllib.parse.urlencode({'token_id': token_id})}")
        return _f(payload.get("mid"))

    def get_market_rules(self, token_id: str) -> MarketRules:
        book = self.get_order_book(token_id)
        return MarketRules(tick_size=book.tick_size, min_order_size=book.min_order_size)

    def _gamma_markets(self, **params: str) -> list[dict]:
        data = self._fetch(f"{self._gamma}/markets?{urllib.parse.urlencode(params)}")
        return [m for m in data if isinstance(m, dict)] if isinstance(data, list) else []

    def _market_meta(self, token_id: str) -> dict:
        cached = self._meta_cache.get(token_id)
        if cached is not None:
            return cached
        rows = self._gamma_markets(clob_token_ids=token_id)
        if not rows:
            raise PaperRejection(f"{REJECT_PREFIX} (paper: market metadata not found for token)")
        market = rows[0]
        schedule = market.get("feeSchedule") if market.get("feesEnabled") else None
        schedule = schedule if isinstance(schedule, dict) else {}
        rate = _f(schedule.get("rate")) if schedule else 0.0  # the bot always takes liquidity
        meta = {
            "slug": str(market.get("slug") or ""),
            "question": str(market.get("question") or ""),
            "condition_id": str(market.get("conditionId") or ""),
            "end_date": str(market.get("endDate") or ""),
            "neg_risk": bool(market.get("negRisk")),
            "fee_rate": rate,
            "fee_exponent": _f(schedule.get("exponent"), 1.0) or 1.0,
        }
        if not meta["slug"]:
            raise PaperRejection(f"{REJECT_PREFIX} (paper: market has no slug)")
        self._meta_cache[token_id] = meta
        return meta

    def warm_token_cache(self, token_id: str) -> None:
        try:
            self._market_meta(token_id)
        except Exception as exc:  # warm-up only; place_market_order reports real failures
            logger.debug("paper_warm_failed token=%s err=%s", token_id, exc)

    # ------------------------------------------------------------------ trading
    def place_market_order(self, order: MarketOrderIntent) -> OrderResult:
        if order.side != Side.BUY:
            raise NotImplementedError("paper exchange only simulates BUY orders (the strategy never sells)")

        book = self.get_order_book(order.token_id)
        meta = self._market_meta(order.token_id)
        fee_rate = self._fee_override if self._fee_override is not None else meta["fee_rate"]
        exponent = meta["fee_exponent"]
        cap = float(order.price_cap) if order.price_cap else 0.99

        with self._lock:
            budget = min(float(order.amount), float(self._state["cash"]))
            if budget < 0.01:
                raise PaperRejection(f"{REJECT_PREFIX} (paper: not enough balance)")

            remaining = budget
            shares = notional = fees = 0.0
            for level in sorted(book.asks, key=lambda lv: lv.price):
                if level.price > cap + 1e-9 or remaining <= 1e-9:
                    break
                unit = level.price + taker_fee_per_share(level.price, fee_rate, exponent)
                take = min(level.size, remaining / unit)
                if take <= 0:
                    break
                shares += take
                notional += take * level.price
                fees += take * taker_fee_per_share(level.price, fee_rate, exponent)
                remaining -= take * unit

            if shares <= 0:
                raise PaperRejection(f"{REJECT_PREFIX} (paper: no ask within cap {cap:.3f})")
            if shares + 1e-9 < book.min_order_size:
                raise PaperRejection(
                    f"order size {shares:.2f} {REJECT_MIN_SIZE} {book.min_order_size:g} shares"
                )

            spent = notional + fees
            vwap = notional / shares
            now = self._now()
            self._state["counter"] += 1
            order_id = f"paper-{int(now)}-{self._state['counter']}"
            self._state["cash"] = float(self._state["cash"]) - spent

            position = self._state["positions"].setdefault(
                order.token_id,
                {
                    "token_id": order.token_id,
                    "slug": meta["slug"],
                    "question": meta["question"],
                    "condition_id": meta["condition_id"],
                    "end_date": meta["end_date"],
                    "neg_risk": meta["neg_risk"],
                    "opened_at": now,
                    "shares": 0.0,
                    "cost": 0.0,
                    "notional": 0.0,
                    "fees": 0.0,
                    "fills": [],
                },
            )
            position["shares"] += shares
            position["cost"] += spent
            position["notional"] += notional
            position["fees"] += fees
            position["fills"].append(
                {
                    "ts": now,
                    "price": vwap,
                    "best_ask": min(lv.price for lv in book.asks),
                    "shares": shares,
                    "notional": notional,
                    "fee": fees,
                }
            )
            self._save()

        logger.info(
            "paper_fill slug=%s shares=%.4f vwap=%.4f spent=%.4f fees=%.4f cash_left=%.2f",
            meta["slug"], shares, vwap, spent, fees, self._state["cash"],
        )
        return OrderResult(
            order_id=order_id,
            status="matched",
            raw={
                "order": order,
                "_market_price": min(lv.price for lv in book.asks),
                "_fill_price": vwap,
                "makingAmount": str(spent),
                "takingAmount": str(shares),
            },
        )

    def check_order_readiness(self, order) -> OrderReadiness:
        return OrderReadiness(ready=True, reason="paper_live_books", balance=self.get_collateral_balance())

    # ------------------------------------------------------------------ balances / positions
    def get_collateral_balance(self) -> float:
        with self._lock:
            return float(self._state["cash"])

    def get_conditional_balance(self, token_id: str) -> float:
        with self._lock:
            return float(self._state["positions"].get(token_id, {}).get("shares", 0.0))

    def _mark(self, position: dict) -> tuple[float, bool]:
        """Midpoint mark for a position copy. Returns (price, refreshed_from_network)."""
        now = self._now()
        if position.get("last_mark") is not None and now - position.get("last_mark_ts", 0.0) < self._mark_ttl:
            return float(position["last_mark"]), False
        try:
            mid = self.get_mid_price(position["token_id"])
            if mid > 0:
                position["last_mark"], position["last_mark_ts"] = mid, now
                return mid, True
        except Exception as exc:
            logger.debug("paper_mark_failed slug=%s err=%s", position.get("slug"), exc)
        return float(position.get("last_mark") or position["cost"] / max(position["shares"], 1e-9)), False

    def list_positions(self) -> list[dict]:
        """Open positions in the legacy Data API v1 shape the strategy consumes."""
        with self._lock:
            copies = [dict(p) for p in self._state["positions"].values() if float(p["shares"]) > 1e-9]

        # Midpoint lookups are network calls: keep them outside the lock so orders are never blocked.
        out: list[dict] = []
        fresh_marks: dict[str, tuple[float, float]] = {}
        for position in copies:
            shares, cost = float(position["shares"]), float(position["cost"])
            mark, refreshed = self._mark(position)
            if refreshed:
                fresh_marks[position["token_id"]] = (position["last_mark"], position["last_mark_ts"])
            value = shares * mark
            out.append(
                {
                    "slug": position["slug"],
                    "title": position["question"],
                    "outcome": "No",
                    "asset": position["token_id"],
                    "conditionId": position["condition_id"],
                    "size": shares,
                    "avgPrice": cost / shares,
                    "initialValue": cost,
                    "curPrice": mark,
                    "currentValue": value,
                    "cashPnl": value - cost,
                    "percentPnl": (value - cost) / cost * 100.0 if cost > 0 else 0.0,
                    "endDate": position["end_date"],
                    "redeemable": False,
                }
            )
        if fresh_marks:
            with self._lock:
                for token_id, (mark, ts) in fresh_marks.items():
                    live = self._state["positions"].get(token_id)
                    if live is not None:
                        live["last_mark"], live["last_mark_ts"] = mark, ts
                self._save()
        return out

    # ------------------------------------------------------------------ settlement
    def settle_resolved(self) -> list[dict]:
        """Settle every position whose market Gamma reports as closed with a clean outcome."""
        with self._lock:
            tokens = list(self._state["positions"])
        settled: list[dict] = []
        for token_id in tokens:
            try:
                rows = self._gamma_markets(clob_token_ids=token_id, closed="true")
            except Exception as exc:
                logger.warning("paper_settle_lookup_failed token=%s err=%s", token_id[:12], exc)
                continue
            final_price = next((p for p in (resolve_market_outcome(m, token_id) for m in rows) if p is not None), None)
            if final_price is None:
                continue
            with self._lock:
                position = self._state["positions"].pop(token_id, None)
                if position is None:
                    continue
                payout = float(position["shares"]) * final_price
                cost = float(position["cost"])
                record = {
                    "slug": position["slug"],
                    "question": position["question"],
                    "neg_risk": bool(position.get("neg_risk", False)),
                    "token_id": token_id,
                    "opened_at": position["opened_at"],
                    "closed_at": self._now(),
                    "shares": position["shares"],
                    "avg_price": position["notional"] / position["shares"] if position["shares"] else 0.0,
                    "cost": cost,
                    "fees": position["fees"],
                    "final_price": final_price,
                    "payout": payout,
                    "pnl": payout - cost,
                    "roi": (payout - cost) / cost if cost > 0 else 0.0,
                    "won": final_price >= 0.5,
                    "hold_days": (self._now() - position["opened_at"]) / 86400.0,
                }
                self._state["cash"] = float(self._state["cash"]) + payout
                self._state["closed"].append(record)
                self._save()
            settled.append(record)
            logger.info(
                "paper_settled slug=%s final=%.2f cost=%.2f payout=%.2f pnl=%+.2f",
                record["slug"], final_price, cost, payout, record["pnl"],
            )
        return settled

    def snapshot(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._state))
