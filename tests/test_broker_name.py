"""Oro, argento e coppie si trovano anche se il broker li chiama in un altro modo."""
import fnmatch
from types import SimpleNamespace as S

import pytest

import data_mt5 as mt


def broker(monkeypatch, *symbols, price=3700.0):
    sym = {n: S(name=n, visible=v, currency_profit="USD") for n, v in symbols}
    monkeypatch.setattr(mt, "mt5", S(
        TIMEFRAME_D1=1440, symbol_info=sym.get, symbol_select=lambda n, on: n in sym,
        symbols_get=lambda group: [s for n, s in sym.items() if fnmatch.fnmatchcase(n, group)],
        copy_rates_from_pos=lambda *a: [{"close": price}]))
    monkeypatch.setattr(mt, "_names", {})
    monkeypatch.delenv("FONTE_DATI", raising=False)


@pytest.mark.parametrize("symbols, expected", [
    ([("XAUUSD.7d", False), ("XAUUSD", False)], "XAUUSD"),
    ([("XAUUSD.7d", False), ("XAUUSDm", False)], "XAUUSDm"),
    ([("XAUUSDm", False), ("XAUUSD.pro", True)], "XAUUSD.pro"),
    ([("GOLDMAN", True), ("GOLD.r", False)], "GOLD.r"),
    ([("GOLDMAN", True), ("EURUSD", True)], None),
])
def test_gold_is_found(monkeypatch, symbols, expected):
    broker(monkeypatch, *symbols)
    assert mt.broker_name("XAUUSD") == expected


def test_gold_mining_stock_is_not_gold(monkeypatch):
    broker(monkeypatch, ("GOLD", True), price=30.0)
    with pytest.raises(RuntimeError, match="XAUUSD non trovato"):
        mt.symbol_info("XAUUSD")


def test_silver_is_found_under_its_other_name(monkeypatch):
    broker(monkeypatch, ("SILVERCREST", True), ("SILVER", False), price=41.0)
    assert mt.broker_name("XAGUSD") == "SILVER"
