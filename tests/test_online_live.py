"""Modalita' online (Mac): prezzi da Twelve Data con la stessa interfaccia di data_mt5."""
import pandas as pd
import pytest

import data_mt5
import data_online as do
import main


class FakeTD:
    """Twelve Data simulato: restituisce candele fino a `now` compresa quella in formazione."""
    def __init__(self):
        self.calls = []

    def __call__(self, url, timeout, params, headers):
        self.calls.append(params)
        step = do.TD_TF[{v[0]: k for k, v in do.TD_TF.items()}[params["interval"]]][1]
        n = params["outputsize"]
        end = do._now().floor(step)  # candela in formazione inclusa, come fa l'API
        times = [end - step * i for i in range(n)][::-1]
        values = [{"datetime": t.strftime("%Y-%m-%d %H:%M:%S"), "open": "100", "high": "101", "low": "99",
                   "close": f"{100 + i * 0.01:.2f}"} for i, t in enumerate(times)]
        return type("R", (), {"raise_for_status": lambda self: None,
                              "json": lambda self: {"status": "ok", "values": values}})()


@pytest.fixture
def td(monkeypatch):
    fake = FakeTD()
    monkeypatch.setattr(do.requests, "get", fake)
    monkeypatch.setattr(do, "_live", {})
    monkeypatch.setattr(do, "_fetched", {})
    monkeypatch.setattr(do, "_requests", [])
    clock = {"now": pd.Timestamp("2026-12-15 10:07", tz="UTC")}
    monkeypatch.setattr(do, "_now", lambda: clock["now"])
    return fake, clock


def test_only_closed_candles_and_one_download_per_new_candle(td):
    fake, clock = td
    df = do.live_candles("XAUUSD", "M15", 400)
    assert len(df) == 400 and df.time.iloc[-1] == pd.Timestamp("2026-12-15 09:45", tz="UTC")  # 10:00 in formazione
    assert fake.calls[0]["symbol"] == "XAU/USD" and fake.calls[0]["interval"] == "15min"
    clock["now"] = pd.Timestamp("2026-12-15 10:12", tz="UTC")
    do.live_candles("XAUUSD", "M15", 400)
    assert len(fake.calls) == 1  # nessuna nuova candela chiusa: niente download
    clock["now"] = pd.Timestamp("2026-12-15 10:16", tz="UTC")
    assert do.live_candles("XAUUSD", "M15", 400).time.iloc[-1] == pd.Timestamp("2026-12-15 10:00", tz="UTC")
    assert len(fake.calls) == 2


def test_closed_market_does_not_burn_the_quota(td, monkeypatch):
    fake, clock = td
    do.live_candles("XAUUSD", "M15", 400)
    stale = do._live[("XAUUSD", "M15")].iloc[:-8]  # come nel fine settimana: l'API non da' candele nuove
    do._live[("XAUUSD", "M15")] = stale
    for minute in (1, 5, 10):  # cicli ogni 5 minuti: al massimo un download ogni 15
        clock["now"] = pd.Timestamp("2026-12-15 10:07", tz="UTC") + pd.Timedelta(minutes=minute)
        do._live[("XAUUSD", "M15")] = stale
        do.live_candles("XAUUSD", "M15", 400)
    assert len(fake.calls) == 1


def test_tick_symbol_info_and_tracking_use_m15(td, monkeypatch):
    fake, _ = td
    t = do.live_tick("XAUUSD")
    assert t.ask - t.bid == pytest.approx(0.30)
    info = do.live_symbol_info("XAUUSD")
    assert (info.point, info.digits, info.trade_tick_value) == (0.01, 2, 1.0)  # 100 oz x 0.01 = 1 dollaro
    since = do.live_candles_since("XAUUSD", pd.Timestamp("2026-12-15 09:07", tz="UTC"))
    assert since.time.iloc[0] == pd.Timestamp("2026-12-15 09:00", tz="UTC") and len(fake.calls) == 1
    do.live_candles("USDJPY", "M15", 10)
    jpy = do.live_symbol_info("USDJPY")
    assert jpy.trade_tick_value == pytest.approx(100_000 * 0.001 / do._live[("USDJPY", "M15")].close.iloc[-1])
    monkeypatch.setenv("CAPITALE_CONTO", "10.000,50".replace(".", ""))
    assert do.live_equity() == 10000.5


def test_rate_limit_waits_before_the_ninth_request(td, monkeypatch):
    waits = []
    monkeypatch.setattr(do.time, "sleep", lambda s: waits.append(s))
    for sym in ("XAUUSD", "EURUSD", "GBPUSD"):
        for tf in ("D1", "H4", "H1"):
            do.live_candles(sym, tf, 10)
    assert len(td[0].calls) == 9 and len(waits) == 1


def test_data_mt5_switches_to_online(monkeypatch):
    monkeypatch.setattr(data_mt5, "mt5", None)  # come su Mac: la libreria non esiste
    monkeypatch.delenv("TWELVEDATA_API_KEY", raising=False)
    assert data_mt5.online() and "Twelve Data" in data_mt5.source_name()
    with pytest.raises(RuntimeError, match="TWELVEDATA_API_KEY"):
        data_mt5.connect()
    monkeypatch.setenv("TWELVEDATA_API_KEY", "test")
    tried = []
    monkeypatch.setattr(data_mt5.data_online, "live_candles", lambda *a: tried.append(a))
    data_mt5.connect()
    assert tried  # la chiave si prova subito, non alla prima analisi
    assert data_mt5.server_offset("auto", "XAUUSD") == 0
    monkeypatch.setattr(data_mt5.data_online, "live_tick", lambda s: "tick online")
    assert data_mt5.tick("XAUUSD") == "tick online"


def test_connection_reset_is_retried_once(td, monkeypatch):
    fake, _ = td
    monkeypatch.setattr(do.time, "sleep", lambda s: None)
    state = {"n": 0}

    def flaky(url, timeout, params, headers):
        state["n"] += 1
        if state["n"] == 1:
            raise do.requests.ConnectionError("connessione chiusa")
        return fake(url, timeout, params, headers)
    monkeypatch.setattr(do.requests, "get", flaky)
    assert len(do.live_candles("XAUUSD", "H1", 10)) == 10 and state["n"] == 2


@pytest.mark.parametrize("body, text", [
    ({"code": 401, "status": "error", "message": "apikey parameter is incorrect"}, "non valida"),
    ({"code": 429, "status": "error", "message": "You have run out of API credits for the day."}, "finita per oggi")])
def test_wrong_key_and_daily_quota_are_explained_at_once(td, monkeypatch, body, text):
    seen = {}

    def refused(url, timeout, params, headers):
        seen.update(params=params, headers=headers)
        return type("R", (), {"json": lambda self: body})()
    monkeypatch.setenv("TWELVEDATA_API_KEY", " chiave-segreta ")
    monkeypatch.setattr(do.requests, "get", refused)
    monkeypatch.setattr(do.time, "sleep", lambda s: pytest.fail("inutile aspettare"))
    with pytest.raises(RuntimeError, match=text):
        do.live_candles("XAUUSD", "M15", 400)
    assert "chiave-segreta" not in str(seen["params"]) and seen["headers"]["Authorization"] == "apikey chiave-segreta"


def test_symbol_outside_the_free_plan_is_skipped_after_one_request(td, monkeypatch, caplog):
    """L'argento non e' nel piano gratuito: un avviso solo, quota intatta, gli altri mercati proseguono."""
    fake, clock = td
    body = {"code": 404, "status": "error", "message": "This symbol is available starting with the Grow or Venture plan."}

    def get(url, timeout, params, headers):
        if params["symbol"] != "XAG/USD":
            return fake(url, timeout, params, headers)
        fake.calls.append(params)
        return type("R", (), {"json": lambda self: body})()
    monkeypatch.setattr(do.requests, "get", get)
    monkeypatch.setattr(do, "_missing", {})
    monkeypatch.setattr(main.news_ai, "update", lambda *a: None)
    monkeypatch.setattr(main.engine, "analyze", lambda sym, *a: {"symbol": sym, "n": len(do.live_candles(sym, "D1", 5))})
    cfg = {"news": {}, "ai": {}, "symbols": ["XAUUSD", "XAGUSD", "EURUSD"]}
    for _ in range(3):
        assert [r["symbol"] for r in main.run_once(cfg, None, send=False, echo=False)] == ["XAUUSD", "EURUSD"]
    assert [c["symbol"] for c in fake.calls].count("XAG/USD") == 1
    assert caplog.text.count("XAG/USD non e' compreso") == 1
