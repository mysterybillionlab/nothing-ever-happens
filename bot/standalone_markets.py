"""Standalone yes/no market discovery shared by scripts and live runtime."""

from __future__ import annotations

import asyncio
import ctypes
import gc
import json
import logging
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import aiohttp

from bot.config import SPORTS_FUTURES_MODES

logger = logging.getLogger(__name__)
try:
    _LIBC = ctypes.CDLL("libc.so.6")
except OSError:
    _LIBC = None

GAMMA_API = "https://gamma-api.polymarket.com"
PAGE_LIMIT = 100
DEFAULT_MAX_END_DATE_MONTHS = 3
PAGE_DELAY_SEC = 0.1
PAGE_BURST_SIZE = 20
PAGE_BURST_PAUSE_SEC = 2.0
PAGE_MAX_RETRIES = 8
PAGE_RETRY_BASE_DELAY_SEC = 1.0
PAGE_RETRY_MAX_DELAY_SEC = 30.0
GC_COLLECT_INTERVAL_PAGES = 20
GAMMA_MAX_OFFSET = 2000  # Gamma answers HTTP 422 for offset > 2000
NEAR_WINDOW_STEP = timedelta(days=7)
FAR_WINDOW_STEP = timedelta(days=180)
MIN_WINDOW = timedelta(minutes=1)

CRYPTO_KEYWORDS = {
    # Crypto
    "crypto",
    "cryptocurrency",
    "bitcoin",
    "ethereum",
    "defi",
    "nft",
    "solana",
    "polygon",
    "blockchain",
    "token launch",
    "launch a token",
    "airdrop",
    "stablecoin",
    "memecoin",
    "altcoin",
    "btc ",
    "xrp",
    "bnb",
    " sol ",
    "cardano",
    "dogecoin",
    "doge",
}

FINANCE_KEYWORDS = {
    # Finance
    "finance",
    "stocks",
    "forex",
    "commodities",
    "fed rate",
    "fed funds",
    "interest rate",
    "treasury",
    "inflation",
    "gdp",
    "earnings",
    "ipo",
    "etf",
    "s&p 500",
    "s&p500",
    "nasdaq",
    "dow jones",
    "ftse",
    "bond yield",
    "market cap",
    "trading volume",
}

UP_OR_DOWN_KEYWORD = "up or down"

SPORTS_KEYWORDS = {
    # Sports
    "mlb",
    "nba",
    "nfl",
    "nhl",
    "baseball",
    "basketball",
    "football",
    "hockey",
    "soccer",
    "mls",
    "premier league",
    "la liga",
    "serie a",
    "bundesliga",
    "ligue 1",
    "champions league",
    "uefa",
    "fifa",
    "tennis",
    "golf",
    "pga",
    "ufc",
    "mma",
    "boxing",
    "f1",
    "formula 1",
    "nascar",
    "cricket",
    "ipl",
    "rugby",
    "olympics",
    "world series",
    "super bowl",
    "march madness",
    "stanley cup",
    "world cup",
    "ncaab",
    "ncaa",
    "college basketball",
    "college football",
    "table tennis",
    "chess",
    "pickleball",
    "esports",
    "e-sports",
}

EXCLUDED_KEYWORDS = CRYPTO_KEYWORDS | FINANCE_KEYWORDS | {UP_OR_DOWN_KEYWORD} | SPORTS_KEYWORDS

EXCLUDED_TITLE_PHRASES = {
    "nothing ever happens",
}


class GammaMarketFetchError(RuntimeError):
    pass


@dataclass(frozen=True)
class StandaloneMarket:
    question: str
    slug: str
    condition_id: str
    yes_token_id: str
    no_token_id: str
    yes_price: float
    no_price: float
    volume: float
    liquidity: float
    min_order_size: float
    end_date: str
    end_ts: float
    category: str
    event_slug: str
    neg_risk: bool = False
    # "standalone" (the original universe) or "sports_future" (opt-in, paper mode only)
    segment: str = "standalone"
    # When Gamma says the market was created (startDate, else createdAt); 0 when unknown.
    created_ts: float = 0.0


# Opt-in segment: sports futures / awards ("will X win the title", MVP, Heisman ...). "negrisk" keeps only
# the multi-candidate (mutually exclusive) markets, "all" also admits other sports-keyword markets.
SPORTS_FUTURES_OFF = "off"


def _get_event_slug(market: dict) -> str:
    events = market.get("events") or []
    if events and isinstance(events, list):
        return events[0].get("slug", "") if isinstance(events[0], dict) else ""
    return ""


def _load_json_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _parse_iso_ts(value: str) -> float:
    if not value:
        return 0.0
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return 0.0
    return dt.timestamp()


def _matches_keywords(market: dict, keywords) -> bool:
    tags = market.get("tags") or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except (json.JSONDecodeError, TypeError):
            tags = [tags]
    for tag in tags:
        label = (
            (tag.get("label") or tag.get("name") or "").lower()
            if isinstance(tag, dict)
            else str(tag).lower()
        )
        for keyword in keywords:
            if keyword in label:
                return True

    for field in ("groupItemTitle", "category", "question", "description"):
        value = (market.get(field) or "").lower()
        for keyword in keywords:
            if keyword in value:
                return True
    return False


def _is_excluded_category(market: dict) -> bool:
    return _matches_keywords(market, EXCLUDED_KEYWORDS)


def _is_sports_future(market: dict) -> bool:
    """A sports futures/awards market: a sports market that is not a single game or a series market.

    Single games and series markets (sportsMarketType, gameStartTime, seriesSlug), "up or down" micro
    markets and anything matching crypto or finance keywords are out. What is left counts as sports when
    Gamma stamps it with a sports fee type or when a sports keyword appears in its text. The fee type
    alone must not exclude a market: today's season futures carry one, older ones do not.
    """
    if _is_game_or_series_market(market):
        return False
    if UP_OR_DOWN_KEYWORD in str(market.get("question") or "").lower():
        return False
    if _matches_keywords(market, CRYPTO_KEYWORDS) or _matches_keywords(market, FINANCE_KEYWORDS):
        return False
    return _has_sports_fee_type(market) or _matches_keywords(market, SPORTS_KEYWORDS)


def _is_binary_yes_no(market: dict) -> bool:
    outcomes = _load_json_list(market.get("outcomes"))
    if len(outcomes) != 2:
        return False
    labels = {str(outcome).strip().lower() for outcome in outcomes}
    return labels == {"yes", "no"}


def _has_excluded_title_phrase(market: dict) -> bool:
    for field in ("question", "groupItemTitle"):
        value = str(market.get(field) or "").lower()
        if any(phrase in value for phrase in EXCLUDED_TITLE_PHRASES):
            return True
    return False


def _ends_within_window(market: dict, *, max_end_date_months: int) -> bool:
    end_dt = _parse_iso_ts(market.get("endDate") or market.get("endDateIso") or "")
    if end_dt <= 0:
        return False
    now = datetime.now(timezone.utc)
    cutoff = now + timedelta(days=max_end_date_months * 30)
    end = datetime.fromtimestamp(end_dt, tz=timezone.utc)
    return now <= end <= cutoff


def _is_standalone(market: dict, event_counts: Counter) -> bool:
    if market.get("negRisk"):
        return False
    event_slug = _get_event_slug(market)
    if event_slug and event_counts.get(event_slug, 0) > 1:
        return False
    return True


def _is_game_or_series_market(market: dict) -> bool:
    """A single game or a recurring series market (weekly price ladders, ...)."""
    if market.get("sportsMarketType"):
        return True
    if market.get("gameStartTime"):
        return True
    events = market.get("events") or []
    if isinstance(events, list):
        for event in events:
            if isinstance(event, dict) and event.get("seriesSlug"):
                return True
    return False


def _has_sports_fee_type(market: dict) -> bool:
    return str(market.get("feeType") or "").startswith("sports")


def _is_sports_market(market: dict) -> bool:
    return _is_game_or_series_market(market) or _has_sports_fee_type(market)


def _passes_candidate_filters(market: dict, *, max_end_date_months: int) -> bool:
    if not _is_binary_yes_no(market):
        return False
    if _is_sports_market(market):
        return False
    if _has_excluded_title_phrase(market):
        return False
    if _is_excluded_category(market):
        return False
    if not _ends_within_window(market, max_end_date_months=max_end_date_months):
        return False
    return True


def _created_ts(market: dict) -> float:
    return _parse_iso_ts(market.get("startDate") or "") or _parse_iso_ts(market.get("createdAt") or "")


def _age_days(market: dict) -> float | None:
    created = _created_ts(market)
    return (datetime.now(timezone.utc).timestamp() - created) / 86400.0 if created > 0 else None


def _days_to_end(market: dict) -> float:
    end_ts = _parse_iso_ts(market.get("endDate") or market.get("endDateIso") or "")
    return (end_ts - datetime.now(timezone.utc).timestamp()) / 86400.0 if end_ts > 0 else 0.0


def _passes_sports_futures_filters(
    market: dict,
    *,
    mode: str,
    max_end_date_months: int,
    min_days_to_end: float = 0.0,
    max_age_days: float = 0.0,
) -> bool:
    if mode == SPORTS_FUTURES_OFF:
        return False
    if not _is_binary_yes_no(market):
        return False
    if _has_excluded_title_phrase(market):
        return False
    if mode == "negrisk" and not market.get("negRisk"):
        return False
    if not _is_sports_future(market):
        return False
    if min_days_to_end > 0 and _days_to_end(market) <= min_days_to_end:
        return False
    if max_age_days > 0:
        age = _age_days(market)
        if age is None or age > max_age_days:  # unknown creation date: cannot show it is new
            return False
    return _ends_within_window(market, max_end_date_months=max_end_date_months)


def _parse_probability_pair(value) -> tuple[float, float]:
    prices = _load_json_list(value)
    if len(prices) < 2:
        return 0.0, 0.0
    try:
        return float(prices[0]), float(prices[1])
    except (TypeError, ValueError):
        return 0.0, 0.0


def _parse_token_pair(market: dict) -> tuple[str, str]:
    token_ids = _load_json_list(market.get("clobTokenIds"))
    outcomes = _load_json_list(market.get("outcomes"))
    if len(token_ids) < 2 or len(outcomes) < 2:
        return "", ""
    yes_token = ""
    no_token = ""
    for index, outcome in enumerate(outcomes):
        label = str(outcome).strip().lower()
        if label == "yes":
            yes_token = str(token_ids[index])
        elif label == "no":
            no_token = str(token_ids[index])
    return yes_token, no_token


def build_standalone_market(market: dict, *, segment: str = "standalone") -> StandaloneMarket | None:
    yes_token_id, no_token_id = _parse_token_pair(market)
    if not yes_token_id or not no_token_id:
        return None
    yes_price, no_price = _parse_probability_pair(market.get("outcomePrices"))
    end_date = str(market.get("endDate") or market.get("endDateIso") or "")
    return StandaloneMarket(
        question=str(market.get("question") or ""),
        slug=str(market.get("slug") or ""),
        condition_id=str(market.get("conditionId") or ""),
        yes_token_id=yes_token_id,
        no_token_id=no_token_id,
        yes_price=yes_price,
        no_price=no_price,
        volume=float(market.get("volume") or 0.0),
        liquidity=float(market.get("liquidity") or 0.0),
        min_order_size=float(market.get("orderMinSize") or 0.0),
        end_date=end_date,
        end_ts=_parse_iso_ts(end_date),
        category=str(market.get("groupItemTitle") or market.get("category") or ""),
        event_slug=_get_event_slug(market),
        neg_risk=bool(market.get("negRisk")),
        segment=segment,
        created_ts=_created_ts(market),
    )


async def fetch_all_open_markets(session: aiohttp.ClientSession) -> list[dict]:
    all_markets: list[dict] = []
    pages_processed = 0
    async for batch in _iter_open_market_batches(session):
        all_markets.extend(batch)
        pages_processed += 1
        _maybe_collect_gc(pages_processed)
    return all_markets


def _parse_retry_after_seconds(headers) -> float | None:
    if not headers:
        return None
    try:
        raw = headers.get("Retry-After")
    except AttributeError:
        raw = None
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return None


async def _iter_open_market_batches(session: aiohttp.ClientSession):
    offset = 0
    pages_in_burst = 0
    retries = 0
    while True:
        params = {
            "active": "true",
            "closed": "false",
            "limit": str(PAGE_LIMIT),
            "offset": str(offset),
        }
        try:
            async with session.get(
                f"{GAMMA_API}/markets",
                params=params,
                headers={"User-Agent": "polymarket-scanner/1.0"},
            ) as resp:
                resp.raise_for_status()
                batch = await resp.json()
        except aiohttp.ClientResponseError as exc:
            if exc.status == 429 and retries < PAGE_MAX_RETRIES:
                retry_after = _parse_retry_after_seconds(exc.headers)
                delay = retry_after if retry_after is not None else min(
                    PAGE_RETRY_BASE_DELAY_SEC * (2 ** retries),
                    PAGE_RETRY_MAX_DELAY_SEC,
                )
                retries += 1
                logger.warning(
                    "gamma_markets_rate_limited offset=%d retry=%d delay=%.2f",
                    offset,
                    retries,
                    delay,
                )
                await asyncio.sleep(delay)
                continue
            logger.warning(
                "gamma_markets_fetch_aborted offset=%d status=%s err=%s",
                offset,
                exc.status,
                exc,
            )
            raise GammaMarketFetchError(f"gamma_markets_fetch_aborted offset={offset} status={exc.status}") from exc
        except aiohttp.ClientError as exc:
            logger.warning("gamma_markets_fetch_failed offset=%d err=%s", offset, exc)
            raise GammaMarketFetchError(f"gamma_markets_fetch_failed offset={offset}") from exc

        retries = 0
        if not isinstance(batch, list) or not batch:
            return

        yield batch

        offset += len(batch)
        pages_in_burst += 1
        if len(batch) < PAGE_LIMIT:
            return
        await asyncio.sleep(PAGE_DELAY_SEC)
        if pages_in_burst >= PAGE_BURST_SIZE:
            await asyncio.sleep(PAGE_BURST_PAUSE_SEC)
            pages_in_burst = 0


async def _fetch_gamma_page(session: aiohttp.ClientSession, params: dict) -> list:
    """One Gamma /markets request with the same 429 back-off as the legacy iterator."""
    retries = 0
    while True:
        try:
            async with session.get(
                f"{GAMMA_API}/markets",
                params=params,
                headers={"User-Agent": "polymarket-scanner/1.0"},
            ) as resp:
                resp.raise_for_status()
                return await resp.json()
        except aiohttp.ClientResponseError as exc:
            if exc.status == 429 and retries < PAGE_MAX_RETRIES:
                retry_after = _parse_retry_after_seconds(exc.headers)
                delay = retry_after if retry_after is not None else min(
                    PAGE_RETRY_BASE_DELAY_SEC * (2 ** retries),
                    PAGE_RETRY_MAX_DELAY_SEC,
                )
                retries += 1
                logger.warning("gamma_markets_rate_limited retry=%d delay=%.2f", retries, delay)
                await asyncio.sleep(delay)
                continue
            raise GammaMarketFetchError(f"gamma_markets_fetch_aborted status={exc.status}") from exc
        except aiohttp.ClientError as exc:
            raise GammaMarketFetchError("gamma_markets_fetch_failed") from exc


def _iso_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _collect_window(
    session: aiohttp.ClientSession,
    start: datetime,
    end: datetime,
    *,
    min_volume: float,
    pacer: "_Pacer",
    start_date_min: datetime | None = None,
) -> tuple[list[dict], bool]:
    """Collect every market ending in [start, end]. Second value: True if the offset cap truncated it.

    ``start_date_min`` keeps only markets created (started) at or after that moment.
    """
    markets: list[dict] = []
    for offset in range(0, GAMMA_MAX_OFFSET + 1, PAGE_LIMIT):
        params = {
            "active": "true",
            "closed": "false",
            "limit": str(PAGE_LIMIT),
            "offset": str(offset),
            "end_date_min": _iso_z(start),
            "end_date_max": _iso_z(end),
        }
        if min_volume > 0:
            params["volume_num_min"] = str(min_volume)
        if start_date_min is not None:
            params["start_date_min"] = _iso_z(start_date_min)
        batch = await _fetch_gamma_page(session, params)
        if not isinstance(batch, list) or not batch:
            return markets, False
        markets.extend(batch)
        if len(batch) < PAGE_LIMIT:
            return markets, False
        await pacer.tick()
    return markets, True


class _Pacer:
    def __init__(self) -> None:
        self.pages = 0

    async def tick(self) -> None:
        self.pages += 1
        await asyncio.sleep(PAGE_DELAY_SEC)
        if self.pages % PAGE_BURST_SIZE == 0:
            await asyncio.sleep(PAGE_BURST_PAUSE_SEC)


async def _iter_windowed_market_batches(
    session: aiohttp.ClientSession,
    *,
    max_end_date_months: int,
    min_volume: float = 0.0,
    start_date_min: datetime | None = None,
    include_far: bool = True,
):
    """Yield open markets in batches, walking end-date windows.

    Gamma rejects offsets above 2000 (HTTP 422), so a single un-windowed scan can see at most 2100
    markets. Each window is paged up to that cap and split in half when it is hit.

    The near horizon (what the strategy can trade) is scanned in 7-day windows. A second, coarser
    pass covers markets ending up to 5 years out: they are never candidates, but they are needed so
    that events with a later-dated sibling market are still recognised as non-standalone.
    """
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(days=max_end_date_months * 30)
    far = now + timedelta(days=5 * 365)
    pending: deque[tuple[datetime, datetime]] = deque()
    spans = [(now, horizon, NEAR_WINDOW_STEP)]
    if include_far:
        spans.append((horizon, far, FAR_WINDOW_STEP))
    for lo, hi, step in spans:
        cursor = lo
        while cursor < hi:
            pending.append((cursor, min(cursor + step, hi)))
            cursor += step

    pacer = _Pacer()
    seen: set[str] = set()
    while pending:
        start, end = pending.popleft()
        markets, capped = await _collect_window(
            session, start, end, min_volume=min_volume, pacer=pacer, start_date_min=start_date_min
        )
        if capped and (end - start) > MIN_WINDOW:
            mid = start + (end - start) / 2
            pending.appendleft((mid, end))
            pending.appendleft((start, mid))
            continue
        fresh = []
        for market in markets:
            key = str(market.get("id") or market.get("conditionId") or market.get("slug") or "")
            if key and key in seen:
                continue  # window boundaries are inclusive: avoid double counting event siblings
            if key:
                seen.add(key)
            fresh.append(market)
        for i in range(0, len(fresh), PAGE_LIMIT):
            yield fresh[i : i + PAGE_LIMIT]
        await pacer.tick()


def _maybe_collect_gc(pages_processed: int) -> None:
    if pages_processed > 0 and pages_processed % GC_COLLECT_INTERVAL_PAGES == 0:
        gc.collect()
        _trim_process_memory()


def _trim_process_memory() -> None:
    if _LIBC is None:
        return
    try:
        _LIBC.malloc_trim(0)
    except AttributeError:
        return


def filter_standalone_markets(
    raw_markets: list[dict],
    *,
    max_end_date_months: int = DEFAULT_MAX_END_DATE_MONTHS,
) -> list[dict]:
    event_counts: Counter = Counter()
    for market in raw_markets:
        slug = _get_event_slug(market)
        if slug:
            event_counts[slug] += 1
    return filter_standalone_markets_with_event_counts(
        raw_markets,
        event_counts=event_counts,
        max_end_date_months=max_end_date_months,
    )


def filter_standalone_markets_with_event_counts(
    raw_markets: list[dict],
    *,
    event_counts: Counter,
    max_end_date_months: int = DEFAULT_MAX_END_DATE_MONTHS,
) -> list[dict]:
    kept: list[dict] = []
    for market in raw_markets:
        if not _passes_candidate_filters(market, max_end_date_months=max_end_date_months):
            continue
        if not _is_standalone(market, event_counts):
            continue
        kept.append(market)
    return kept


async def fetch_candidate_markets(
    session: aiohttp.ClientSession,
    *,
    max_end_date_months: int = DEFAULT_MAX_END_DATE_MONTHS,
    min_volume: float = 0.0,
    windowed: bool = False,
    sports_futures: str = SPORTS_FUTURES_OFF,
    sports_futures_min_days_to_end: float = 0.0,
    sports_futures_max_age_days: float = 0.0,
) -> list[StandaloneMarket]:
    """Discover candidate markets.

    ``windowed=True`` walks end-date windows so Gamma's 2000-offset cap does not truncate the scan,
    and lets ``min_volume`` filter micro-markets server-side. The default keeps the legacy single
    offset scan (still used by tests and scripts).

    ``sports_futures`` ("off", "negrisk" or "all") additionally admits sports futures/awards
    markets. They live in multi-market events by nature, so the single-market-event rule does not
    apply to them; every other filter (binary, window, volume) does. ``sports_futures_min_days_to_end``
    additionally drops those ending sooner than that many days (0 keeps them all).
    ``sports_futures_max_age_days`` keeps only those created within that many days; a market that new
    has usually not reached the volume floor yet, so in windowed mode a second pass looks for recently
    created markets with no volume floor at all.
    """
    if sports_futures not in SPORTS_FUTURES_MODES:
        raise ValueError(f"sports_futures must be one of {SPORTS_FUTURES_MODES}, got {sports_futures!r}")
    markets: list[StandaloneMarket] = []
    sports_future_candidates: dict[str, StandaloneMarket] = {}
    standalone_candidates: dict[str, StandaloneMarket] = {}
    standalone_no_event: list[StandaloneMarket] = []
    event_counts: Counter = Counter()
    pages_processed = 0
    batches = (
        _iter_windowed_market_batches(
            session, max_end_date_months=max_end_date_months, min_volume=min_volume
        )
        if windowed
        else _iter_open_market_batches(session)
    )
    def admit_sports_future(raw_market: dict) -> bool:
        if sports_futures == SPORTS_FUTURES_OFF or not _passes_sports_futures_filters(
            raw_market,
            mode=sports_futures,
            max_end_date_months=max_end_date_months,
            min_days_to_end=sports_futures_min_days_to_end,
            max_age_days=sports_futures_max_age_days,
        ):
            return False
        future = build_standalone_market(raw_market, segment="sports_future")
        if future is not None:
            sports_future_candidates[future.condition_id or future.slug] = future
        return True

    async for batch in batches:
        for raw_market in batch:
            event_slug = _get_event_slug(raw_market)
            if event_slug:
                event_counts[event_slug] += 1
                if event_counts[event_slug] > 1:
                    # Any sibling market (even one that fails the candidate filters, e.g. it ends
                    # later) makes the event non-standalone and evicts a candidate kept earlier.
                    standalone_candidates.pop(event_slug, None)

            if admit_sports_future(raw_market):
                # Mutually exclusive with the standalone universe (its sports keywords are excluded there).
                continue

            if not _passes_candidate_filters(raw_market, max_end_date_months=max_end_date_months):
                continue
            if raw_market.get("negRisk"):
                continue

            market = build_standalone_market(raw_market)
            if market is None:
                continue

            if not event_slug:
                standalone_no_event.append(market)
                continue

            if event_counts[event_slug] == 1:
                standalone_candidates[event_slug] = market
                continue

            standalone_candidates.pop(event_slug, None)
        pages_processed += 1
        _maybe_collect_gc(pages_processed)
        del batch
    if windowed and sports_futures != SPORTS_FUTURES_OFF and sports_futures_max_age_days > 0:
        recent_since = datetime.now(timezone.utc) - timedelta(days=sports_futures_max_age_days)
        async for batch in _iter_windowed_market_batches(
            session,
            max_end_date_months=max_end_date_months,
            min_volume=0.0,
            start_date_min=recent_since,
            include_far=False,
        ):
            for raw_market in batch:
                admit_sports_future(raw_market)
            pages_processed += 1
            _maybe_collect_gc(pages_processed)
            del batch
    markets.extend(standalone_no_event)
    markets.extend(standalone_candidates.values())
    markets.extend(sports_future_candidates.values())
    markets.sort(key=lambda market: market.volume, reverse=True)
    gc.collect()
    _trim_process_memory()
    return markets
