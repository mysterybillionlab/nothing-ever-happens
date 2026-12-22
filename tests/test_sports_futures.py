"""Opt-in sports-futures segment: classification, discovery modes, and the paper-only guard."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from bot import standalone_markets
from bot.config import ExchangeConfig, NothingHappensConfig
from bot.main import _ensure_paper_only_options
from bot.standalone_markets import (
    CRYPTO_KEYWORDS,
    EXCLUDED_KEYWORDS,
    FINANCE_KEYWORDS,
    SPORTS_KEYWORDS,
    UP_OR_DOWN_KEYWORD,
    _is_sports_future,
    fetch_candidate_markets,
)


def _market(idx: int, end: datetime, *, event: str, question: str, neg_risk: bool = False, **extra) -> dict:
    market = {
        "id": str(idx),
        "question": question,
        "slug": f"market-{idx}",
        "conditionId": f"cond-{idx}",
        "outcomes": '["Yes", "No"]',
        "clobTokenIds": f'["yes-{idx}", "no-{idx}"]',
        "outcomePrices": "[0.4, 0.6]",
        "volume": "50000",
        "liquidity": "5000",
        "orderMinSize": "5",
        "endDate": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "negRisk": neg_risk,
        "events": [{"slug": event}],
    }
    market.update(extra)
    return market


class _Response:
    def __init__(self, payload):
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    async def json(self):
        return self._payload


class FakeGamma:
    def __init__(self, markets):
        self.markets = markets

    def get(self, url, params=None, headers=None):
        parse = lambda v: datetime.fromisoformat(v.replace("Z", "+00:00"))
        lo, hi = parse(params["end_date_min"]), parse(params["end_date_max"])
        floor = float(params.get("volume_num_min", 0))
        hits = [m for m in self.markets if lo <= parse(m["endDate"]) <= hi and float(m["volume"]) >= floor]
        if "start_date_min" in params:  # markets without a start date never match, as on Gamma
            since = parse(params["start_date_min"])
            hits = [m for m in hits if m.get("startDate") and parse(m["startDate"]) >= since]
        hits.sort(key=lambda m: int(m["id"]))
        offset, limit = int(params["offset"]), int(params["limit"])
        return _Response(hits[offset : offset + limit])


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(standalone_markets.asyncio, "sleep", instant)


def test_keyword_groups_still_add_up_to_the_original_exclusion_list() -> None:
    assert EXCLUDED_KEYWORDS == CRYPTO_KEYWORDS | FINANCE_KEYWORDS | {UP_OR_DOWN_KEYWORD} | SPORTS_KEYWORDS
    assert {"bitcoin", "xrp"} <= CRYPTO_KEYWORDS and {"inflation", "nasdaq"} <= FINANCE_KEYWORDS
    assert {"nba", "super bowl"} <= SPORTS_KEYWORDS
    assert not (CRYPTO_KEYWORDS & SPORTS_KEYWORDS) and not (FINANCE_KEYWORDS & SPORTS_KEYWORDS)


@pytest.mark.parametrize(
    ("market", "expected"),
    [
        ({"question": "Will the Celtics win the title?", "description": "Resolves per the NBA Finals."}, True),
        ({"question": "Will Oregon win the college football championship?"}, True),
        ({"question": "Will the Celtics win?", "sportsMarketType": "moneyline", "description": "NBA"}, False),
        ({"question": "Will the Celtics win?", "gameStartTime": "2027-01-05T00:00:00Z", "description": "NBA"}, False),
        # A sports fee type alone does not make a game: today's season futures carry one.
        ({"question": "Will the Celtics win the title?", "feeType": "sports_fees_v3", "description": "NBA"}, True),
        ({"question": "Will Bilibili Gaming win Worlds 2026?", "feeType": "sports_fees_v3"}, True),
        ({"question": "Will team A win tonight?", "feeType": "sports_fees_v3", "sportsMarketType": "moneyline"}, False),
        ({"question": "Will the highest temperature in Tokyo be 30C?", "feeType": "weather_fees"}, False),
        ({"question": "Will the Celtics win?", "events": [{"slug": "x", "seriesSlug": "nba"}], "description": "NBA"}, False),
        ({"question": "Will bitcoin hit 200k before the Super Bowl?"}, False),
        ({"question": "Will inflation top 4% before the NFL draft?"}, False),
        ({"question": "Will the NASDAQ be up or down on Friday?", "description": "NBA"}, False),
        ({"question": "Will it rain in Paris?", "description": "weather"}, False),
    ],
)
def test_sports_future_classification(market, expected) -> None:
    assert _is_sports_future(market) is expected


def _universe(now: datetime) -> list[dict]:
    soon = now + timedelta(days=30)
    return [
        _market(1, soon, event="alone", question="Will a treaty be signed?"),  # original universe
        _market(2, soon, event="title", question="Will team A win the NBA title?", neg_risk=True),
        _market(3, soon, event="title", question="Will team B win the NBA title?", neg_risk=True),
        _market(4, soon, event="props", question="Will the NFL draft have 2 QBs in the top 3?"),  # sibling below
        _market(5, soon, event="props", question="Will the NFL draft have 3 QBs in the top 3?"),
        _market(6, soon, event="game", question="Will team A win tonight?", sportsMarketType="moneyline"),
        _market(7, soon, event="coin", question="Will bitcoin beat the NBA finals ratings?", neg_risk=True),
        _market(8, soon, event="worlds", question="Will Bilibili Gaming win Worlds 2026?", neg_risk=True, feeType="sports_fees_v3"),
    ]


async def _slugs(mode: str) -> dict[str, tuple[str, bool]]:
    now = datetime.now(timezone.utc)
    found = await fetch_candidate_markets(
        FakeGamma(_universe(now)), windowed=True, min_volume=1000.0, sports_futures=mode
    )
    return {m.slug: (m.segment, m.neg_risk) for m in found}


@pytest.mark.asyncio
async def test_off_keeps_the_original_universe_only() -> None:
    assert await _slugs("off") == {"market-1": ("standalone", False)}


@pytest.mark.asyncio
async def test_negrisk_mode_adds_only_multi_candidate_sports_futures() -> None:
    assert await _slugs("negrisk") == {
        "market-1": ("standalone", False),
        "market-2": ("sports_future", True),
        "market-3": ("sports_future", True),
        "market-8": ("sports_future", True),  # stamped with a sports fee type, still a future
    }


@pytest.mark.asyncio
async def test_all_mode_also_admits_other_sports_keyword_markets_but_never_games_or_crypto() -> None:
    found = await _slugs("all")
    assert set(found) == {"market-1", "market-2", "market-3", "market-4", "market-5", "market-8"}
    assert found["market-4"] == ("sports_future", False)  # market-6 (game) and market-7 (crypto) stay out


@pytest.mark.asyncio
async def test_min_days_to_end_drops_only_the_sports_futures_that_end_too_soon() -> None:
    now = datetime.now(timezone.utc)
    markets = [
        _market(1, now + timedelta(days=20), event="alone", question="Will a treaty be signed?"),  # standalone
        _market(2, now + timedelta(days=20), event="a", question="Will team A win the NBA title?", neg_risk=True),
        _market(3, now + timedelta(days=60), event="b", question="Will team B win the NBA title?", neg_risk=True),
    ]
    kept = lambda found: {m.slug for m in found}

    everything = await fetch_candidate_markets(FakeGamma(markets), windowed=True, sports_futures="negrisk")
    assert kept(everything) == {"market-1", "market-2", "market-3"}

    late_only = await fetch_candidate_markets(
        FakeGamma(markets), windowed=True, sports_futures="negrisk", sports_futures_min_days_to_end=45
    )
    # The standalone market (20 days) is untouched; only the sports future ending in 20 days is dropped.
    assert kept(late_only) == {"market-1", "market-3"}


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.asyncio
async def test_max_age_keeps_recent_futures_and_finds_new_ones_below_the_volume_floor() -> None:
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=60)
    markets = [
        _market(1, end, event="alone", question="Will a treaty be signed?"),  # standalone, no start date
        _market(2, end, event="old", question="Will team A win the NBA title?", neg_risk=True,
                startDate=_stamp(now - timedelta(days=30))),
        _market(3, end, event="new", question="Will team B win the NBA title?", neg_risk=True,
                startDate=_stamp(now - timedelta(hours=10))),
        _market(4, end, event="newthin", question="Will team C win the NBA title?", neg_risk=True,
                startDate=_stamp(now - timedelta(hours=5)), volume="40"),  # created today, almost no volume
        _market(5, end, event="nodate", question="Will team D win the NBA title?", neg_risk=True),
    ]
    kept = lambda found: {m.slug for m in found}

    # Off by default: the volume floor hides the thin new market, nothing is filtered by age.
    plain = await fetch_candidate_markets(FakeGamma(markets), windowed=True, min_volume=1000.0, sports_futures="negrisk")
    assert kept(plain) == {"market-1", "market-2", "market-3", "market-5"}

    recent = await fetch_candidate_markets(
        FakeGamma(markets), windowed=True, min_volume=1000.0, sports_futures="negrisk",
        sports_futures_max_age_days=2,
    )
    # The old and undated futures are dropped; the new thin one is found by the extra pass with no volume floor.
    assert kept(recent) == {"market-1", "market-3", "market-4"}
    created = {m.slug: m.created_ts for m in recent}
    assert created["market-3"] == pytest.approx((now - timedelta(hours=10)).timestamp(), abs=2)
    assert created["market-1"] == 0.0  # the standalone market is untouched, even though it has no start date


@pytest.mark.asyncio
async def test_max_age_never_lets_the_volume_free_pass_admit_other_segments() -> None:
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=60)
    fresh = _stamp(now - timedelta(hours=3))
    markets = [
        _market(1, end, event="thin-standalone", question="Will a treaty be signed?", volume="40", startDate=fresh),
        _market(2, end, event="game", question="Will team A win tonight?", sportsMarketType="moneyline",
                volume="40", startDate=fresh),
        _market(3, end, event="btc", question="Will bitcoin beat the NBA ratings?", neg_risk=True,
                volume="40", startDate=fresh),
    ]
    found = await fetch_candidate_markets(
        FakeGamma(markets), windowed=True, min_volume=1000.0, sports_futures="negrisk", sports_futures_max_age_days=2
    )
    assert found == []


@pytest.mark.asyncio
async def test_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="sports_futures"):
        await fetch_candidate_markets(FakeGamma([]), windowed=True, sports_futures="everything")


def _exchange(live: bool) -> ExchangeConfig:
    return ExchangeConfig(
        host="https://clob.polymarket.com",
        chain_id=137,
        signature_type=2,
        private_key=None,
        funder_address=None,
        live_send_enabled=live,
    )


@pytest.mark.parametrize("mode", ["negrisk", "all"])
def test_sports_futures_refuses_to_start_with_live_orders(mode) -> None:
    with pytest.raises(RuntimeError, match="paper-only"):
        _ensure_paper_only_options(_exchange(True), NothingHappensConfig(sports_futures=mode))


def test_paper_only_guard_lets_everything_else_through() -> None:
    _ensure_paper_only_options(_exchange(False), NothingHappensConfig(sports_futures="all"))
    _ensure_paper_only_options(_exchange(True), NothingHappensConfig(sports_futures="off"))
    _ensure_paper_only_options(SimpleNamespace(live_send_enabled=True), NothingHappensConfig())
