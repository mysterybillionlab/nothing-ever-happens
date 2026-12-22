import json

import pytest

from bot.config import load_nothing_happens_config


def _write_config(tmp_path, payload) -> str:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(payload))
    return str(path)


def _base_config(*, connection=None, strategy_cfg=None):
    payload = {
        "connection": {
            "host": "https://clob.polymarket.com",
            "chain_id": 137,
            "signature_type": 2,
        },
        "strategies": {
            "nothing_happens": strategy_cfg or {},
        },
    }
    if connection:
        payload["connection"].update(connection)
    return payload


def test_load_nothing_happens_config_fails_without_config_file(monkeypatch) -> None:
    monkeypatch.setenv("CONFIG_PATH", "/nonexistent/config.json")
    with pytest.raises(FileNotFoundError, match="Config file not found"):
        load_nothing_happens_config()


def test_load_nothing_happens_config_requires_strategy_section(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, {"connection": {}}))
    with pytest.raises(ValueError, match="Missing strategies.nothing_happens"):
        load_nothing_happens_config()


def test_load_nothing_happens_config_rejects_unsupported_strategy_selector(
    tmp_path,
    monkeypatch,
) -> None:
    payload = _base_config()
    payload["strategy"] = "instant_gap"
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    with pytest.raises(ValueError, match="Unsupported runtime strategy"):
        load_nothing_happens_config()


def test_load_nothing_happens_config_defaults(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, _base_config()))
    exchange, strategy = load_nothing_happens_config()

    assert exchange.host == "https://clob.polymarket.com"
    assert exchange.chain_id == 137
    assert strategy.market_refresh_interval_sec == 600
    assert strategy.cash_pct_per_trade == 0.02
    assert strategy.fixed_trade_amount == 0.0
    assert strategy.max_entry_price == 0.65
    assert strategy.min_entry_price == 0.0  # the entry floor is off unless asked for
    assert strategy.max_new_positions == -1


def test_min_entry_price_comes_from_config_or_env(tmp_path, monkeypatch) -> None:
    payload = _base_config(strategy_cfg={"min_entry_price": 0.15})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    assert load_nothing_happens_config()[1].min_entry_price == 0.15

    monkeypatch.setenv("PM_NH_MIN_ENTRY_PRICE", "0.25")
    assert load_nothing_happens_config()[1].min_entry_price == 0.25


def test_sports_futures_is_off_by_default_and_accepts_the_three_modes(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, _base_config()))
    assert load_nothing_happens_config()[1].sports_futures == "off"

    payload = _base_config(strategy_cfg={"sports_futures": "NegRisk"})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    assert load_nothing_happens_config()[1].sports_futures == "negrisk"  # case-insensitive

    monkeypatch.setenv("PM_NH_SPORTS_FUTURES", "all")  # the environment wins over the file
    assert load_nothing_happens_config()[1].sports_futures == "all"


def test_sports_futures_floor_defaults_to_the_backtested_band_and_is_configurable(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, _base_config()))
    assert load_nothing_happens_config()[1].sports_futures_min_entry_price == 0.45

    payload = _base_config(strategy_cfg={"sports_futures_min_entry_price": 0.0})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    assert load_nothing_happens_config()[1].sports_futures_min_entry_price == 0.0

    monkeypatch.setenv("PM_NH_SPORTS_FUTURES_MIN_ENTRY_PRICE", "0.5")
    assert load_nothing_happens_config()[1].sports_futures_min_entry_price == 0.5


@pytest.mark.parametrize("bad", [-0.1, 0.65, 0.9])
def test_sports_futures_floor_must_sit_below_max_entry_price(tmp_path, monkeypatch, bad) -> None:
    payload = _base_config(strategy_cfg={"sports_futures_min_entry_price": bad})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    with pytest.raises(ValueError, match="sports_futures_min_entry_price"):
        load_nothing_happens_config()


def test_sports_futures_min_days_to_end_is_off_by_default_and_configurable(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, _base_config()))
    assert load_nothing_happens_config()[1].sports_futures_min_days_to_end == 0.0

    payload = _base_config(strategy_cfg={"sports_futures_min_days_to_end": 45})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    assert load_nothing_happens_config()[1].sports_futures_min_days_to_end == 45.0

    monkeypatch.setenv("PM_NH_SPORTS_FUTURES_MIN_DAYS_TO_END", "60")
    assert load_nothing_happens_config()[1].sports_futures_min_days_to_end == 60.0


@pytest.mark.parametrize("bad", [-1, 90, 400])
def test_sports_futures_min_days_to_end_must_fit_the_discovery_window(tmp_path, monkeypatch, bad) -> None:
    payload = _base_config(strategy_cfg={"sports_futures_min_days_to_end": bad})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    with pytest.raises(ValueError, match="sports_futures_min_days_to_end"):
        load_nothing_happens_config()


def test_sports_futures_max_age_is_off_by_default_and_configurable(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, _base_config()))
    assert load_nothing_happens_config()[1].sports_futures_max_age_days == 0.0

    payload = _base_config(strategy_cfg={"sports_futures_max_age_days": 2})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    assert load_nothing_happens_config()[1].sports_futures_max_age_days == 2.0

    monkeypatch.setenv("PM_NH_SPORTS_FUTURES_MAX_AGE_DAYS", "1.5")
    assert load_nothing_happens_config()[1].sports_futures_max_age_days == 1.5


@pytest.mark.parametrize("bad", [-1, 91, 400])
def test_sports_futures_max_age_must_be_a_sane_number_of_days(tmp_path, monkeypatch, bad) -> None:
    payload = _base_config(strategy_cfg={"sports_futures_max_age_days": bad})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    with pytest.raises(ValueError, match="sports_futures_max_age_days"):
        load_nothing_happens_config()


def test_sports_futures_rejects_unknown_modes(tmp_path, monkeypatch) -> None:
    payload = _base_config(strategy_cfg={"sports_futures": "yes"})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    with pytest.raises(ValueError, match="sports_futures"):
        load_nothing_happens_config()


@pytest.mark.parametrize("bad_floor", [-0.01, 0.65, 0.9])
def test_min_entry_price_must_sit_below_max_entry_price(tmp_path, monkeypatch, bad_floor) -> None:
    payload = _base_config(strategy_cfg={"min_entry_price": bad_floor})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    with pytest.raises(ValueError, match="min_entry_price"):
        load_nothing_happens_config()


def test_load_nothing_happens_config_applies_env_overrides(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, _base_config()))
    monkeypatch.setenv("PM_NH_FIXED_TRADE_AMOUNT_USD", "5")
    monkeypatch.setenv("PM_NH_ORDER_DISPATCH_INTERVAL_SEC", "75")
    monkeypatch.setenv("PM_NH_MAX_NEW_POSITIONS", "2")
    monkeypatch.setenv("PM_NH_SHUTDOWN_ON_MAX_NEW_POSITIONS", "true")

    exchange, strategy = load_nothing_happens_config()

    assert exchange.host == "https://clob.polymarket.com"
    assert strategy.fixed_trade_amount == 5.0
    assert strategy.order_dispatch_interval_sec == 75
    assert strategy.max_new_positions == 2
    assert strategy.shutdown_on_max_new_positions is True


def test_load_nothing_happens_config_validates_bounds(tmp_path, monkeypatch) -> None:
    payload = _base_config(
        strategy_cfg={
            "cash_pct_per_trade": 0,
            "max_entry_price": 1.2,
        }
    )
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    with pytest.raises(ValueError, match="cash_pct_per_trade"):
        load_nothing_happens_config()


def test_load_nothing_happens_config_accepts_negative_one_for_unbounded_positions(
    tmp_path,
    monkeypatch,
) -> None:
    payload = _base_config(strategy_cfg={"max_new_positions": -1})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))

    _, strategy = load_nothing_happens_config()

    assert strategy.max_new_positions == -1


def test_load_nothing_happens_config_rejects_less_than_negative_one(
    tmp_path,
    monkeypatch,
) -> None:
    payload = _base_config(strategy_cfg={"max_new_positions": -2})
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, payload))
    with pytest.raises(ValueError, match="max_new_positions must be >= -1"):
        load_nothing_happens_config()


def test_load_nothing_happens_config_requires_private_key_when_live_send_enabled(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CONFIG_PATH", _write_config(tmp_path, _base_config()))
    monkeypatch.setenv("BOT_MODE", "live")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    monkeypatch.setenv("DRY_RUN", "false")
    with pytest.raises(ValueError, match="PRIVATE_KEY"):
        load_nothing_happens_config()


def test_load_nothing_happens_config_requires_funder_for_proxy_wallets(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "CONFIG_PATH",
        _write_config(tmp_path, _base_config(connection={"signature_type": 2})),
    )
    monkeypatch.setenv("BOT_MODE", "live")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("PRIVATE_KEY", "0xabc")
    with pytest.raises(ValueError, match="FUNDER_ADDRESS"):
        load_nothing_happens_config()
