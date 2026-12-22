import json

import pytest

from bot.exchange.paper_live import (
    LiveBookPaperExchangeClient,
    PaperRejection,
    resolve_market_outcome,
    taker_fee_per_share,
)
from bot.models import MarketOrderIntent, Side
from bot.strategy.nothing_happens import _is_definitive_no_fill_error

TOKEN = "tok-no"


def _book(asks, bids=(), min_size="5"):
    return {
        "asks": [{"price": str(p), "size": str(s)} for p, s in asks],
        "bids": [{"price": str(p), "size": str(s)} for p, s in bids],
        "tick_size": "0.01",
        "min_order_size": min_size,
        "timestamp": "1700000000000",
    }


def _market(*, fee_rate=0.0, closed=False, prices=("0.4", "0.6"), status=None):
    market = {
        "slug": "will-it-rain",
        "question": "Will it rain?",
        "conditionId": "0xcond",
        "endDate": "2027-01-01T00:00:00Z",
        "clobTokenIds": json.dumps(["tok-yes", TOKEN]),
        "outcomePrices": json.dumps(list(prices)),
        "closed": closed,
        "umaResolutionStatus": status,
        "feesEnabled": fee_rate > 0,
    }
    if fee_rate > 0:
        market["feeSchedule"] = {"exponent": 1, "rate": fee_rate, "takerOnly": True}
    return market


class Router:
    """Fake fetch_json: routes by URL fragment."""

    def __init__(self, *, book, market, mid=0.55):
        self.book, self.market, self.mid = book, market, mid
        self.urls = []
        self.market_rows = [market]

    def __call__(self, url):
        self.urls.append(url)
        if "/book" in url:
            return self.book
        if "/midpoint" in url:
            return {"mid": str(self.mid)}
        if "/markets" in url:
            return self.market_rows
        raise AssertionError(url)


def _client(tmp_path, router, **kwargs):
    return LiveBookPaperExchangeClient(
        state_path=tmp_path / "paper.json",
        initial_balance=1000.0,
        fetch_json=router,
        clock=lambda: 1_700_000_000.0,
        **kwargs,
    )


def _buy(amount=10.0, cap=0.65):
    return MarketOrderIntent(token_id=TOKEN, side=Side.BUY, amount=amount, reference_price=0.5, price_cap=cap)


def test_fill_walks_real_asks_up_to_cap(tmp_path) -> None:
    router = Router(book=_book([(0.50, 10), (0.60, 10), (0.70, 100)]), market=_market())
    client = _client(tmp_path, router)

    result = client.place_market_order(_buy(10.0))

    # $5 buys 10 shares at 0.50, the remaining $5 buys 8.33 shares at 0.60; 0.70 is above the cap.
    assert float(result.raw["takingAmount"]) == pytest.approx(10 + 5 / 0.6)
    assert float(result.raw["makingAmount"]) == pytest.approx(10.0)
    assert result.raw["_fill_price"] == pytest.approx(10.0 / (10 + 5 / 0.6))
    assert client.get_collateral_balance() == pytest.approx(990.0)
    assert client.get_conditional_balance(TOKEN) == pytest.approx(10 + 5 / 0.6)


def test_taker_fee_is_charged_on_top_of_notional(tmp_path) -> None:
    router = Router(book=_book([(0.50, 1000)]), market=_market(fee_rate=0.05))
    client = _client(tmp_path, router)

    result = client.place_market_order(_buy(10.0))

    fee_per_share = taker_fee_per_share(0.50, 0.05, 1.0)
    assert fee_per_share == pytest.approx(0.05 * 0.25)
    shares = float(result.raw["takingAmount"])
    assert shares == pytest.approx(10.0 / (0.50 + fee_per_share))
    assert float(result.raw["makingAmount"]) == pytest.approx(10.0)  # budget includes fees


def test_fee_override_wins_over_gamma_schedule(tmp_path) -> None:
    router = Router(book=_book([(0.50, 1000)]), market=_market(fee_rate=0.05))
    client = _client(tmp_path, router, fee_rate_override=0.0)

    result = client.place_market_order(_buy(10.0))

    assert float(result.raw["takingAmount"]) == pytest.approx(20.0)


def test_rejections_are_definitive_no_fill_errors(tmp_path) -> None:
    no_liquidity = Router(book=_book([(0.80, 100)]), market=_market())
    client = _client(tmp_path, no_liquidity)
    with pytest.raises(PaperRejection) as caught:
        client.place_market_order(_buy(10.0))
    assert _is_definitive_no_fill_error(caught.value)

    too_small = Router(book=_book([(0.50, 2)], min_size="5"), market=_market())
    client = _client(tmp_path, too_small)
    with pytest.raises(PaperRejection) as caught:
        client.place_market_order(_buy(10.0))
    assert _is_definitive_no_fill_error(caught.value)
    assert client.get_collateral_balance() == pytest.approx(1000.0)


def test_state_survives_restart_and_feeds_positions(tmp_path) -> None:
    router = Router(book=_book([(0.50, 1000)]), market=_market(), mid=0.62)
    client = _client(tmp_path, router)
    client.place_market_order(_buy(10.0))

    reborn = _client(tmp_path, router)
    positions = reborn.list_positions()

    assert reborn.get_collateral_balance() == pytest.approx(990.0)
    assert len(positions) == 1
    position = positions[0]
    assert position["slug"] == "will-it-rain"
    assert position["outcome"] == "No"
    assert position["asset"] == TOKEN
    assert position["size"] == pytest.approx(20.0)
    assert position["initialValue"] == pytest.approx(10.0)
    assert position["curPrice"] == pytest.approx(0.62)
    assert position["currentValue"] == pytest.approx(12.4)
    assert position["cashPnl"] == pytest.approx(2.4)


def test_settle_pays_winning_no_and_zeroes_losing_no(tmp_path) -> None:
    router = Router(book=_book([(0.50, 1000)]), market=_market())
    client = _client(tmp_path, router)
    client.place_market_order(_buy(10.0))
    assert client.settle_resolved() == []  # market still open -> nothing happens

    router.market_rows = [_market(closed=True, prices=("0", "1"), status="resolved")]
    settled = client.settle_resolved()

    assert len(settled) == 1
    assert settled[0]["won"] is True
    assert settled[0]["pnl"] == pytest.approx(10.0)  # 20 shares pay $20 for a $10 cost
    assert client.get_collateral_balance() == pytest.approx(1010.0)
    assert client.list_positions() == []

    router.market_rows = [_market()]
    client.place_market_order(_buy(10.0))
    router.market_rows = [_market(closed=True, prices=("1", "0"), status="resolved")]
    settled = client.settle_resolved()

    assert settled[0]["won"] is False
    assert settled[0]["pnl"] == pytest.approx(-10.0)
    assert client.get_collateral_balance() == pytest.approx(1000.0)
    assert len(client.snapshot()["closed"]) == 2


def test_neg_risk_flag_is_recorded_on_positions_and_settled_trades(tmp_path) -> None:
    multi_candidate = _market()
    multi_candidate["negRisk"] = True
    router = Router(book=_book([(0.50, 1000)]), market=multi_candidate)
    client = _client(tmp_path, router)
    client.place_market_order(_buy(10.0))
    assert client.snapshot()["positions"][TOKEN]["neg_risk"] is True

    router.market_rows = [dict(multi_candidate, closed=True, outcomePrices=json.dumps(["0", "1"]), umaResolutionStatus="resolved")]
    settled = client.settle_resolved()

    assert settled[0]["neg_risk"] is True and settled[0]["won"] is True

    (tmp_path / "other").mkdir()
    other = _client(tmp_path / "other", Router(book=_book([(0.50, 1000)]), market=_market()))
    other.place_market_order(_buy(10.0))
    assert other.snapshot()["positions"][TOKEN]["neg_risk"] is False


def test_resolve_market_outcome_requires_clean_closed_market() -> None:
    assert resolve_market_outcome(_market(closed=False), TOKEN) is None
    assert resolve_market_outcome(_market(closed=True, status="proposed"), TOKEN) is None
    assert resolve_market_outcome(_market(closed=True, prices=("0.3", "0.3")), TOKEN) is None
    assert resolve_market_outcome(_market(closed=True, prices=("0", "1"), status="resolved"), TOKEN) == 1.0
    assert resolve_market_outcome(_market(closed=True, prices=("1", "0")), TOKEN) == 0.0
    assert resolve_market_outcome(_market(closed=True, prices=("0.5", "0.5")), TOKEN) == 0.5
    assert resolve_market_outcome(_market(closed=True, prices=("0", "1")), "other-token") is None
