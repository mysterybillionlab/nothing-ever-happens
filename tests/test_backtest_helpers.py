"""Offline checks of the backtest helpers (no network): entry rule, fees, classification, resampling."""

import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

os.environ.setdefault("BACKTEST_DATA", tempfile.mkdtemp())  # keep the import from creating backtest/data
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backtest"))

import common  # noqa: E402

END = datetime(2026, 6, 30, tzinfo=timezone.utc).timestamp()
DAY = 86400.0


def _market(**extra) -> dict:
    market = {"id": "m1", "endDate": "2026-06-30T00:00:00Z", "yes_won": False, "volumeNum": 50_000, "negRisk": False,
              "event_slug": "ev"}
    market.update(extra)
    return market


def _history(prices, *, start=END - 80 * DAY, step=DAY) -> dict:
    return {"pts": [(start + i * step, p, 14400) for i, p in enumerate(prices)]}


def _run(prices, **kwargs):
    return common.simulate({"m1": _market()}, {"m1": _history(prices)}, lambda m: True, **kwargs)


def test_trade_return_matches_the_closed_form_and_the_fee_model() -> None:
    assert common.trade_return(0.50, True) == pytest.approx(1.0)  # 1 / 0.5 - 1
    assert common.trade_return(0.50, False) == pytest.approx(-1.0)
    fee = 0.05 * 0.5 * 0.5
    assert common.trade_return(0.50, True, 0.05) == pytest.approx((1 - (0.5 + fee)) / (0.5 + fee))


def test_entry_is_the_first_price_inside_the_cap_plus_the_assumed_cost() -> None:
    (trade,) = _run([0.80, 0.70, 0.62, 0.40], spread=0.03)
    assert trade["e"] == pytest.approx(0.65)  # 0.62 + 0.03 fits the cap, 0.70 and 0.80 do not
    assert _run([0.80, 0.70], spread=0.03) == []  # never in the band: no trade
    assert _run([0.60, 0.60], spread=0.01) == []  # fewer than three recorded points: no trade


def test_entry_floor_drops_cheap_entries_without_looking_for_a_later_one() -> None:
    assert _run([0.10, 0.60, 0.60, 0.60], spread=0.0, min_entry=0.45) == []
    assert len(_run([0.10, 0.60, 0.60, 0.60], spread=0.0, min_entry=0.05)) == 1


def test_fixed_time_entry_uses_the_last_price_before_that_moment() -> None:
    # one point a day, 80 days before the end .. the last one 1 day before it
    prices = [0.90] * 20 + [0.55] * 20 + [0.30] * 40  # day 0-19 high, 20-39 in band, 40+ cheap
    (trade,) = _run(prices, spread=0.0, days_before_end=50)  # about day 30 of 80: inside the band
    assert trade["e"] == pytest.approx(0.55)
    assert _run(prices, spread=0.0, days_before_end=70) == []  # day 10: above the cap
    assert _run(prices, spread=0.0, days_before_end=5, min_entry=0.45) == []  # day 75: 0.30, below the floor


def test_classification_follows_the_bot_filters() -> None:
    stamped_future = {"question": "Will the Vikings win the NFC Championship?", "feeType": "sports_fees_v3", "negRisk": True}
    assert common.classify(stamped_future) == "sports_future"
    assert common.classify({"question": "Will team A win tonight?", "sportsMarketType": "moneyline"}) == "game_series"
    assert common.classify({"question": "Will bitcoin hit 200k?"}) == "crypto"
    assert common.classify({"question": "Will inflation top 4%?"}) == "finance"
    assert common.classify({"question": "Bitcoin Up or Down on May 1?"}) == "updown"
    assert common.classify({"question": "Will a treaty be signed?", "negRisk": True}) == "negrisk"
    assert common.classify({"question": "Will a treaty be signed?"}) == "plain"


def test_resampling_intervals_bracket_the_mean_and_group_by_key() -> None:
    trades = [{"roi": r, "cl": f"e{i // 2}"} for i, r in enumerate([1.0, -1.0, 0.5, 0.5, -1.0, 1.0, 0.2, 0.3])]
    low, high = common.resample_ci(trades)
    assert low < common.mean(t["roi"] for t in trades) < high
    assert common.resample_ci(trades) == common.resample_ci(trades)  # seeded
    low_g, high_g = common.resample_ci(trades, key="cl")
    assert low_g <= high_g
    assert common.resample_ci([{"roi": 0.1, "cl": "a"}] * 6, key="cl") == (pytest.approx(0.1), pytest.approx(0.1))


def test_switched_on_bot_buys_the_current_price_of_markets_still_open() -> None:
    start = datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp()  # 29 days before END
    opened = {"startDate": "2026-04-11T00:00:00Z"}
    recs = {
        "cheap": _market(id="cheap", **opened),  # in the band long before, collapsed by the start
        "closed": _market(id="closed", closedTime="2026-05-20 00:00:00+00", **opened),
        "young": _market(id="young", startDate="2026-06-10T00:00:00Z"),  # not created yet at the start
        "far": _market(id="far", endDate="2026-11-30T00:00:00Z", **opened),  # ends beyond 90 days
        "dear": _market(id="dear", **opened),  # above the cap at the start
    }
    collapsing = _history([0.60] * 30 + [0.05] * 50)  # one point a day from END - 80 days
    hist = {name: collapsing for name in recs}
    hist["dear"] = _history([0.60] * 30 + [0.90] * 50)

    trades = common.simulate_starts(recs, hist, [start], spread=0.01)

    assert [t["id"] for t in trades] == ["cheap"]
    assert trades[0]["e"] == pytest.approx(0.06)
    # The first-price rule would have bought the same market much earlier and higher.
    assert common.simulate({"cheap": recs["cheap"]}, hist, lambda m: True, spread=0.01)[0]["e"] == pytest.approx(0.61)


def test_monthly_starts_cross_a_year_boundary() -> None:
    starts = common.monthly_starts("2025-11", "2026-02")
    days = [datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d") for t in starts]
    assert days == ["2025-11-01", "2025-12-01", "2026-01-01", "2026-02-01"]
