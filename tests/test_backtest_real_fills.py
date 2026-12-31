"""Offline checks of the trade-tape steps of the backtest: volume known at entry and real fills."""

import importlib
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

os.environ.setdefault("BACKTEST_DATA", tempfile.mkdtemp())
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backtest"))

fetch = importlib.import_module("06_fetch_trades")
report = importlib.import_module("07_report_real_fills")

START = datetime(2026, 5, 1, tzinfo=timezone.utc).timestamp()
HOUR = 3600
MARKET = {"m": {"id": "m", "startDate": "2026-05-01T00:00:00Z", "endDate": "2026-06-30T00:00:00Z", "yes_won": False,
                "event_slug": "ev"}}
# An empty book: the recorded price sits at 0.50 from the first hour, long before anybody trades.
HIST = {"m": {"pts": [(START + i * HOUR, 0.50, 3600) for i in range(200)]}}


def _tape(fills, complete=True) -> dict:
    return {"m": fetch.summarise(fills, complete, "m")}


def test_summary_records_when_volume_crossed_each_level_whatever_the_order() -> None:
    fills = [(START + 3 * HOUR, True, 0.60, 9_500.0), (START + HOUR, False, 0.90, 600.0)]
    summary = fetch.summarise(fills, True, "m")
    assert summary["shares"] == 10_100.0
    assert summary["first"] == START + HOUR
    assert summary["crossed"] == {"1000": START + 3 * HOUR, "10000": START + 3 * HOUR}
    assert summary["no_buys"] == [[START + 3 * HOUR, 0.60, 9_500.0]]  # the other fill took YES


def test_selling_yes_counts_as_taking_no_at_the_complement(monkeypatch) -> None:
    rows = [
        {"timestamp": 10, "side": "SELL", "outcome_index": 0, "price": 0.42, "size": 100},  # takes NO at 0.58
        {"timestamp": 20, "side": "BUY", "outcome_index": 1, "price": 0.61, "size": 100},  # takes NO at 0.61
        {"timestamp": 30, "side": "SELL", "outcome_index": 1, "price": 0.50, "size": 100},  # takes YES
        {"timestamp": 40, "side": "BUY", "outcome_index": 0, "price": 0.50, "size": 100},  # takes YES
    ]
    monkeypatch.setattr(fetch, "get_json", lambda url, params=None: {"data": rows, "pagination": {"next_cursor": None}})
    summary = fetch.fetch_one("m", "0xabc")
    assert summary["complete"] and summary["no_buys"] == [[10, 0.58, 100], [20, 0.61, 100]]


def test_recorded_price_of_an_untraded_market_is_not_a_real_fill() -> None:
    tape = _tape([(START + 100 * HOUR, True, 0.80, 50_000.0), (START + 120 * HOUR, True, 0.64, 500.0)])
    recorded = report.entries(MARKET, HIST, tape, real_fills=False, need_volume=False)
    assert recorded[0]["e"] == pytest.approx(0.535) and recorded[0]["when"] == START  # nobody had traded yet
    filled = report.entries(MARKET, HIST, tape, real_fills=True, need_volume=False)
    assert filled[0]["e"] == pytest.approx(0.64) and filled[0]["when"] == START + 120 * HOUR


def test_volume_rule_waits_until_the_volume_is_known_and_small_fills_are_skipped() -> None:
    tape = _tape([(START + HOUR, True, 0.55, 1_000.0), (START + 50 * HOUR, True, 0.70, 9_500.0),
                  (START + 60 * HOUR, True, 0.50, 10.0), (START + 70 * HOUR, True, 0.60, 100.0)])
    (early,) = report.entries(MARKET, HIST, tape, real_fills=True, need_volume=False)
    assert early["e"] == pytest.approx(0.55)
    (late,) = report.entries(MARKET, HIST, tape, real_fills=True, need_volume=True)
    assert late["e"] == pytest.approx(0.60)  # the $5 fill at 0.50 is below the bot's trade size
    (recorded,) = report.entries(MARKET, HIST, tape, real_fills=False, need_volume=True)
    assert recorded["when"] == START + 50 * HOUR


def test_floor_and_incomplete_tapes_are_left_out() -> None:
    fills = [(START + HOUR, True, 0.30, 1_000.0)]
    assert report.entries(MARKET, HIST, _tape(fills), real_fills=True, need_volume=False, floor=0.45) == []
    assert report.entries(MARKET, HIST, _tape(fills, complete=False), real_fills=True, need_volume=False) == []
    assert report.entries(MARKET, HIST, _tape(fills), real_fills=True, need_volume=True) == []  # never reached 10,000
