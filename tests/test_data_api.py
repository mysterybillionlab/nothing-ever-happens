from types import SimpleNamespace

import pytest

from bot.data_api import extract_page, fetch_positions, normalize_position, select_positions

# Shape captured from the live Data API v2 (https://data-api.polymarket.com/v2/positions).
V2_RECORD = {
    "proxy_wallet": "0xabc",
    "token_id": "tok-no",
    "condition_id": "0xcond",
    "current_size": 20.0,
    "avg_price": 0.5,
    "entry_cost_usdc": 10.0,
    "current_price": 0.6,
    "current_value": 12.0,
    "unrealized_pnl": 2.0,
    "percent_pnl": 20.0,
    "redeemable": False,
    "negative_risk": False,
    "title": "Will it rain?",
    "slug": "will-it-rain",
    "outcome": "No",
    "end_date": "2026-12-31",
}


class FakeResponse:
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


class FakeSession:
    def __init__(self, pages):
        self._pages = list(pages)
        self.requests = []

    def get(self, url, params=None, timeout=None):
        self.requests.append((url, dict(params or {})))
        return FakeResponse(self._pages.pop(0))


def test_normalize_position_maps_v2_to_legacy_keys() -> None:
    legacy = normalize_position(V2_RECORD)

    assert legacy["slug"] == "will-it-rain"
    assert legacy["asset"] == "tok-no"
    assert legacy["conditionId"] == "0xcond"
    assert legacy["size"] == 20.0
    assert legacy["avgPrice"] == 0.5
    assert legacy["initialValue"] == pytest.approx(10.0)
    assert legacy["curPrice"] == 0.6
    assert legacy["currentValue"] == 12.0
    assert legacy["cashPnl"] == pytest.approx(2.0)
    assert legacy["endDate"] == "2026-12-31"
    assert legacy["redeemable"] is False


def test_select_positions_filters_redeemable_and_empty_holdings() -> None:
    redeemable = {**V2_RECORD, "slug": "done", "redeemable": True}
    empty = {**V2_RECORD, "slug": "sold", "current_size": 0.0}
    records = [V2_RECORD, redeemable, empty]

    assert [p["slug"] for p in select_positions(records, redeemable=False)] == ["will-it-rain"]
    assert [p["slug"] for p in select_positions(records, redeemable=True)] == ["done"]
    assert [p["slug"] for p in select_positions(records, redeemable=None)] == ["will-it-rain", "done"]


def test_extract_page_returns_cursor_only_when_more_pages() -> None:
    assert extract_page({"data": [V2_RECORD], "pagination": {"has_more": True, "next_cursor": "abc"}}) == (
        [V2_RECORD],
        "abc",
    )
    assert extract_page({"data": [], "pagination": {"has_more": False, "next_cursor": None}}) == ([], None)
    with pytest.raises(ValueError):
        extract_page({"positions": []})
    with pytest.raises(ValueError):
        extract_page([])


@pytest.mark.asyncio
async def test_fetch_positions_follows_cursor_and_uses_v2_endpoint() -> None:
    second = {**V2_RECORD, "slug": "second", "token_id": "tok-2"}
    session = FakeSession(
        [
            {"data": [V2_RECORD], "pagination": {"has_more": True, "next_cursor": "c1"}},
            {"data": [second], "pagination": {"has_more": False, "next_cursor": None}},
        ]
    )

    positions = await fetch_positions(session, "0xwallet", redeemable=False)

    assert [p["slug"] for p in positions] == ["will-it-rain", "second"]
    assert session.requests[0][0].endswith("/v2/positions")
    assert "cursor" not in session.requests[0][1]
    assert session.requests[1][1]["cursor"] == "c1"
    assert all("offset" not in params for _, params in session.requests)
