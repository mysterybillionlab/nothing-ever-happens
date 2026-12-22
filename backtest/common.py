"""Shared helpers for the backtest scripts.

Public, read-only endpoints only (Gamma, data API). No credentials, no wallet, no orders.

The market filters are the bot's own functions (``bot.standalone_markets``), so what is backtested is what the
bot would select. The entry rule is the bot's: buy NO when its best ask is <= ``CAP``, hold to resolution.
Prices come from price history, not from historical order books, so a cost above the recorded price
("spread") is assumed on every entry.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("BACKTEST_DATA") or ROOT / "backtest" / "data")
DATA.mkdir(parents=True, exist_ok=True)
GAMMA = "https://gamma-api.polymarket.com"
DATA_API = "https://data-api.polymarket.com"
UTC = timezone.utc
CAP = 0.65  # the bot's max_entry_price
MIN_VOLUME = 10_000  # USD, the bot's usual min_market_volume
FEE_RATE = 0.05  # taker fee model: fee per share = rate * p * (1 - p)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
try:
    import aiohttp  # noqa: F401
except ImportError:  # the filters used here are pure functions; a stub is enough to import them
    sys.modules["aiohttp"] = types.ModuleType("aiohttp")
from bot import standalone_markets as sm  # noqa: E402

KEEP = [
    "id", "question", "slug", "endDate", "startDate", "createdAt", "closedTime", "outcomes", "outcomePrices",
    "clobTokenIds", "negRisk", "volumeNum", "groupItemTitle", "category", "description", "sportsMarketType",
    "gameStartTime", "feeType", "events", "tags",
]


# ------------------------------------------------------------------ http and time
def get_json(url: str, params: dict | None = None, retries: int = 8):
    """GET a JSON document. None for 400/404/422 (the caller treats it as 'nothing there'), RuntimeError otherwise."""
    if params:
        url += "?" + urllib.parse.urlencode(params)
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(request, timeout=40) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404, 422):
                return None
            time.sleep(min(2**attempt, 30) if exc.code == 429 else 2)
        except Exception:
            time.sleep(2)
    raise RuntimeError("request failed: " + url)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: str | None) -> float:
    if not value:
        return 0.0
    value = value.replace(" ", "T")
    value = value.replace("+00", "+00:00") if value.endswith("+00") else value.replace("Z", "+00:00")
    return datetime.fromisoformat(value).timestamp()


def parse_day(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


# ------------------------------------------------------------------ market download
def _window(start: datetime, end: datetime) -> list[dict]:
    """Every resolved market ending in [start, end]; splits the window when Gamma's offset cap is hit."""
    out: list[dict] = []
    for offset in range(0, 2100, 100):
        batch = get_json(
            GAMMA + "/markets",
            {"closed": "true", "limit": 100, "offset": offset, "volume_num_min": MIN_VOLUME,
             "end_date_min": iso(start), "end_date_max": iso(end)},
        )
        if batch is None:
            break
        out.extend({key: market.get(key) for key in KEEP} for market in batch)
        if len(batch) < 100:
            return out
    if end - start <= timedelta(minutes=1):
        return out
    middle = start + (end - start) / 2
    return _window(start, middle) + _window(middle, end)


def stream_resolved(start: datetime, end: datetime, *, step: timedelta = timedelta(days=1), workers: int = 4):
    """Yield (window_start, markets) for one-day windows, downloaded by a few threads, in order."""
    windows, cursor = [], start
    while cursor < end:
        windows.append((cursor, min(cursor + step, end)))
        cursor += step

    def robust(window):
        for attempt in range(8):
            try:
                return _window(*window)
            except RuntimeError:
                time.sleep(15 * (attempt + 1))
        raise RuntimeError(f"window gave up: {window}")

    with ThreadPoolExecutor(workers) as pool:
        for window, markets in zip(windows, pool.map(robust, windows)):
            yield window[0], markets


def price_history(token: str, start: float, end: float, now: float):
    """NO-token price points [(timestamp, price, resolution_seconds)] over [start, end].

    The endpoint serves at most 14 days per call; hourly data only exists for roughly the last 90 days, older
    ranges fall back to 4-hour buckets.
    """
    points, failed, cursor = [], False, start
    while cursor < end:
        upper = min(cursor + 14 * 86400, end)
        recent = upper > now - 80 * 86400
        for bucket in (3600, 14400) if (recent or upper - cursor <= 4 * 86400) else (14400,):
            try:
                reply = get_json(
                    DATA_API + "/v2/prices-history",
                    {"tokenId": token, "start": int(cursor), "end": int(upper), "bucketSeconds": bucket, "limit": 1000},
                )
            except RuntimeError:
                failed, reply = True, None
            if reply and reply.get("data"):
                points.extend((p["timestamp"], p["price"], p.get("resolution_seconds", bucket)) for p in reply["data"])
                break
        cursor = upper
    return sorted(set(points)), failed


# ------------------------------------------------------------------ segments
def classify(market: dict) -> str:
    """The segment a resolved market falls in, using the bot's own classifiers, in this order.

    updown, game_series (single games and recurring series), crypto, finance, sports_future (the bot's opt-in
    segment), negrisk (other multi-outcome markets), plain (what is left; the bot's universe if its event has
    a single market).
    """
    if sm._matches_keywords(market, {sm.UP_OR_DOWN_KEYWORD}):
        return "updown"
    if sm._is_game_or_series_market(market):
        return "game_series"
    if sm._matches_keywords(market, sm.CRYPTO_KEYWORDS):
        return "crypto"
    if sm._matches_keywords(market, sm.FINANCE_KEYWORDS):
        return "finance"
    if sm._is_sports_future(market):
        return "sports_future"
    if market.get("negRisk"):
        return "negrisk"
    return "plain"


# ------------------------------------------------------------------ statistics
def mean(values) -> float:
    values = list(values)
    return sum(values) / len(values) if values else float("nan")


def resample_ci(trades: list[dict], stat=None, *, key: str | None = None, n: int = 2000, seed: int = 1):
    """95% bootstrap interval of ``stat`` (default: mean return per trade).

    ``key`` resamples whole groups instead of single trades: 'cl' for events (markets of one event move together),
    'month' for resolution months.
    """
    stat = stat or (lambda rows: mean(t["roi"] for t in rows))
    rnd = random.Random(seed)
    if key is None:
        draws = [stat([trades[rnd.randrange(len(trades))] for _ in trades]) for _ in range(n)]
    else:
        groups = defaultdict(list)
        for trade in trades:
            groups[trade[key]].append(trade)
        names = list(groups)
        draws = []
        for _ in range(n):
            rows: list[dict] = []
            for _ in names:
                rows.extend(groups[names[rnd.randrange(len(names))]])
            draws.append(stat(rows))
    draws = sorted(d for d in draws if d == d)
    return draws[int(0.025 * len(draws))], draws[int(0.975 * len(draws))]


def trade_return(entry: float, no_wins: bool, fee_rate: float = 0.0) -> float:
    """Return of one dollar-equivalent NO position held to resolution; the fee is charged per share on entry."""
    cost = entry + fee_rate * entry * (1 - entry)
    return ((1.0 if no_wins else 0.0) - cost) / cost


def simulate(recs, hist, select, *, spread=0.01, fee_rate=0.0, cap=CAP, min_entry=0.0, days_before_end=None):
    """Trades of the bot's rule on the markets ``select`` accepts.

    Default entry: the first recorded price p with p + spread <= cap (spread = assumed cost above the recorded
    price). ``min_entry`` drops trades paid below it (an entry floor). ``days_before_end`` instead enters at the
    last price recorded within two days before that moment, if it is inside the band.
    """
    out = []
    for market_id, market in recs.items():
        history = hist.get(market_id)
        if history is None or not select(market):
            continue
        points = [p for p in history["pts"] if p[2] != 0]
        if len(points) < 3:
            continue
        end = parse_ts(market["endDate"])
        entry = when = None
        if days_before_end is None:
            for timestamp, price, _ in points:
                if price > 0 and price + spread <= cap:
                    entry, when = min(price + spread, 0.99), timestamp
                    break
        else:
            target = end - days_before_end * 86400
            before = [p for p in points if p[0] <= target and target - p[0] <= 2 * 86400]
            if before and before[-1][1] > 0 and before[-1][1] + spread <= cap:
                entry, when = min(before[-1][1] + spread, 0.99), before[-1][0]
        if entry is None or entry < min_entry:
            continue
        no_wins = not market["yes_won"]
        moment = datetime.fromtimestamp(end, UTC)
        opened = parse_ts(market.get("startDate")) or parse_ts(market.get("createdAt"))
        out.append({
            "id": market_id, "e": entry, "win": no_wins, "roi": trade_return(entry, no_wins, fee_rate),
            "cl": market.get("event_slug") or market_id, "year": moment.year, "month": moment.strftime("%Y-%m"),
            "vol": float(market.get("volumeNum") or 0), "neg": bool(market.get("negRisk")),
            "stamped": bool(market.get("stamped")), "days_to_end": (end - when) / 86400,
            "age_days": (when - opened) / 86400 if opened else None,  # time since the market was created
        })
    return out


def monthly_starts(first: str, last: str) -> list[float]:
    """Timestamps of the 1st of each month from ``first`` to ``last`` inclusive (both "YYYY-MM")."""
    year, month = (int(part) for part in first.split("-"))
    out = []
    while f"{year:04d}-{month:02d}" <= last:
        out.append(datetime(year, month, 1, tzinfo=UTC).timestamp())
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def simulate_starts(recs, hist, starts, *, spread=0.01, fee_rate=0.0, cap=CAP, window_days=90):
    """What a bot switched on at each moment of ``starts`` buys: every market then open, ending within
    ``window_days``, whose current price is inside the band.

    "Current" is the last price recorded in the two days before the start. This is the opposite case to
    ``simulate``'s first-price entry, which assumes the bot already watched the market when it first qualified.
    A market can be bought at several starts; group by event when resampling.
    """
    out = []
    for when in starts:
        for market_id, market in recs.items():
            history = hist.get(market_id)
            if history is None:
                continue
            end = parse_ts(market["endDate"])
            closed = parse_ts(market.get("closedTime")) or end
            opened = parse_ts(market.get("startDate")) or parse_ts(market.get("createdAt"))
            if not opened <= when < min(end, closed) or end - when > window_days * 86400:
                continue
            before = [p for p in history["pts"] if p[2] != 0 and when - 2 * 86400 <= p[0] <= when]
            if not before or before[-1][1] <= 0 or before[-1][1] + spread > cap:
                continue
            entry = min(before[-1][1] + spread, 0.99)
            no_wins = not market["yes_won"]
            out.append({
                "id": market_id, "e": entry, "win": no_wins, "roi": trade_return(entry, no_wins, fee_rate),
                "cl": market.get("event_slug") or market_id,
                "month": datetime.fromtimestamp(when, UTC).strftime("%Y-%m"),
            })
    return out


def load_pool(path: Path | None = None) -> dict:
    return json.loads((path or DATA / "pool.json").read_text())


def load_history(path: Path | None = None) -> dict:
    hist: dict = {}
    with open(path or DATA / "hist.jsonl") as handle:
        for line in handle:
            row = json.loads(line)
            hist[row["id"]] = row
    return hist


def row(label: str, trades: list[dict], *, key: str = "cl") -> str:
    """One report line: sample size, how often NO won vs what was paid, return per trade and its interval."""
    if len(trades) < 15:
        return f"{label:<40} n={len(trades):4d}  (too few)"
    low, high = resample_ci(trades, key=key)
    return (
        f"{label:<40} n={len(trades):4d} groups={len({t[key] for t in trades}):4d}  "
        f"NO won {mean(t['win'] for t in trades):5.1%} paid {mean(t['e'] for t in trades):5.1%}  "
        f"return {mean(t['roi'] for t in trades):+7.1%} [{low:+.0%}, {high:+.0%}]"
    )
