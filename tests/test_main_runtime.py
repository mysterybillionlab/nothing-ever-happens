from unittest.mock import patch

import pytest

from bot.config import ExchangeConfig
from bot.exchange.paper import PaperExchangeClient
from bot.main import _build_exchange, _resolve_live_wallet_address, _validate_live_runtime


def test_validate_live_runtime_requires_database_url():
    exchange = ExchangeConfig(
        host="https://clob.polymarket.com",
        chain_id=137,
        signature_type=2,
        private_key="0xabc",
        funder_address="0xfunder",
        live_send_enabled=True,
    )
    with pytest.raises(ValueError, match="DATABASE_URL"):
        _validate_live_runtime(exchange, None)


def test_build_exchange_uses_paper_client_when_live_send_disabled():
    exchange = ExchangeConfig(
        host="https://clob.polymarket.com",
        chain_id=137,
        signature_type=2,
        private_key=None,
        funder_address=None,
        live_send_enabled=False,
    )
    built = _build_exchange(exchange)
    assert isinstance(built, PaperExchangeClient)


def test_build_exchange_uses_live_client_when_enabled():
    exchange = ExchangeConfig(
        host="https://clob.polymarket.com",
        chain_id=137,
        signature_type=0,
        private_key="0xabc",
        funder_address=None,
        live_send_enabled=True,
    )
    sentinel = object()
    with patch("bot.exchange.polymarket_clob.PolymarketClobExchangeClient", return_value=sentinel) as factory:
        built = _build_exchange(exchange)
    assert built is sentinel
    factory.assert_called_once_with(exchange, allow_trading=True)


def test_signal_handlers_fall_back_to_signal_module_on_windows_loops():
    from bot.main import _install_signal_handlers

    class WindowsLoop:
        def __init__(self):
            self.scheduled = []

        def add_signal_handler(self, *_args):
            raise NotImplementedError

        def call_soon_threadsafe(self, fn):
            self.scheduled.append(fn)

    loop, fired, installed = WindowsLoop(), [], {}
    with patch("bot.main.signal.signal", side_effect=lambda sig, handler: installed.setdefault(sig, handler)):
        _install_signal_handlers(loop, lambda: fired.append(True))

    assert len(installed) == 2  # SIGINT and SIGTERM
    next(iter(installed.values()))(2, None)  # what the OS would call in the main thread
    assert len(loop.scheduled) == 1
    loop.scheduled[0]()
    assert fired == [True]


def test_build_exchange_paper_mode_trades_real_books_unless_disabled(monkeypatch, tmp_path):
    from bot.exchange.paper_live import LiveBookPaperExchangeClient

    exchange = ExchangeConfig(
        host="https://clob.polymarket.com",
        chain_id=137,
        signature_type=2,
        private_key=None,
        funder_address=None,
        live_send_enabled=False,
    )
    monkeypatch.setenv("PAPER_STATE_PATH", str(tmp_path / "state.json"))
    assert isinstance(_build_exchange(exchange), LiveBookPaperExchangeClient)

    monkeypatch.setenv("PAPER_REAL_BOOKS", "0")
    built = _build_exchange(exchange)
    assert type(built) is PaperExchangeClient


def test_resolve_live_wallet_address_uses_signer_for_direct_eoa():
    exchange = ExchangeConfig(
        host="https://clob.polymarket.com",
        chain_id=137,
        signature_type=0,
        private_key="0xabc",
        funder_address=None,
        live_send_enabled=True,
    )
    signer = type("Signer", (), {"address": "0xsigner"})()
    with patch("eth_account.Account.from_key", return_value=signer) as from_key:
        wallet_address = _resolve_live_wallet_address(exchange)
    assert wallet_address == "0xsigner"
    from_key.assert_called_once_with("0xabc")
