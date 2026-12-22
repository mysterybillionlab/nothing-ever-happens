"""Gamma answers HTTP 422 for offset > 2000; windowed discovery must never ask for it."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import aiohttp
import pytest

from bot import standalone_markets
from bot.standalone_markets import GAMMA_MAX_OFFSET, _iter_windowed_market_batches, fetch_candidate_markets


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _market(idx: int, end: datetime, *, event: str | None = None) -> dict:
    return {
        "id": str(idx),
        "question": f"Will thing {idx} happen?",
        "slug": f"thing-{idx}",
        "conditionId": f"cond-{idx}",
        "outcomes": '["Yes", "No"]',
        "clobTokenIds": f'["yes-{idx}", "no-{idx}"]',
        "outcomePrices": "[0.3, 0.7]",
        "volume": "20000",
        "liquidity": "5000",
        "orderMinSize": "5",
        "endDate": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "events": [{"slug": event or f"event-{idx}"}],
    }


class _Response:
    def __init__(self, payload, status=200):
        self._payload, self.status = payload, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=SimpleNamespace(real_url="https://gamma-api.polymarket.com/markets"),
                history=(),
                status=self.status,
                message="Unprocessable",
            )

    async def json(self):
        return self._payload


class FakeGamma:
    """Mimics /markets: filters by end date + volume, pages with limit/offset, 422 beyond the cap."""

    def __init__(self, markets):
        self.markets = markets
        self.max_offset_seen = 0
        self.calls = 0

    def get(self, url, params=None, headers=None):
        self.calls += 1
        offset = int(params["offset"])
        self.max_offset_seen = max(self.max_offset_seen, offset)
        if offset > GAMMA_MAX_OFFSET:
            return _Response({"error": "offset too large"}, status=422)
        lo, hi = _parse(params["end_date_min"]), _parse(params["end_date_max"])
        floor = float(params.get("volume_num_min", 0))
        hits = [
            m for m in self.markets
            if lo <= _parse(m["endDate"]) <= hi and float(m["volume"]) >= floor
        ]
        hits.sort(key=lambda m: int(m["id"]))
        limit = int(params["limit"])
        return _Response(hits[offset : offset + limit])


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(standalone_markets.asyncio, "sleep", instant)


@pytest.mark.asyncio
async def test_crowded_window_is_split_instead_of_hitting_the_offset_cap() -> None:
    now = datetime.now(timezone.utc)
    # 2600 markets ending within the same ~day: one 7-day window would be truncated at 2100.
    markets = [_market(i, now + timedelta(hours=1, seconds=i * 20)) for i in range(2600)]
    gamma = FakeGamma(markets)

    seen = []
    async for batch in _iter_windowed_market_batches(gamma, max_end_date_months=1):
        seen.extend(m["id"] for m in batch)

    assert gamma.max_offset_seen <= GAMMA_MAX_OFFSET
    assert len(seen) == len(set(seen)) == 2600


@pytest.mark.asyncio
async def test_candidates_exclude_events_with_a_sibling_beyond_the_horizon() -> None:
    now = datetime.now(timezone.utc)
    markets = [
        _market(1, now + timedelta(days=10), event="shared"),   # sibling ends in 400 days -> not standalone
        _market(2, now + timedelta(days=400), event="shared"),
        _market(3, now + timedelta(days=20), event="alone"),    # genuinely standalone
    ]

    candidates = await fetch_candidate_markets(FakeGamma(markets), windowed=True, min_volume=1000.0)

    assert [m.slug for m in candidates] == ["thing-3"]


@pytest.mark.asyncio
async def test_min_volume_is_sent_to_gamma() -> None:
    now = datetime.now(timezone.utc)
    cheap = _market(1, now + timedelta(days=5))
    cheap["volume"] = "10"
    big = _market(2, now + timedelta(days=5))

    candidates = await fetch_candidate_markets(FakeGamma([cheap, big]), windowed=True, min_volume=1000.0)

    assert [m.slug for m in candidates] == ["thing-2"]
