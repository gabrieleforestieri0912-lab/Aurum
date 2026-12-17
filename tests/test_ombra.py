"""Segnali ombra: cosa avrebbe fatto la sola parte tecnica, con le stesse regole, senza inviarlo."""
import types
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yaml

import data_mt5 as mt
import engine
import gui
import macro
import news_ai
import storage
import technical as ta
import telegram_bot as tg

NOW = datetime(2026, 12, 9, 14, 5, tzinfo=timezone.utc)
FREQ = {"D1": "1D", "H4": "4h", "H1": "1h", "M15": "15min"}


def rising(symbol, tf, bars, off):
    t = pd.date_range(end="2026-12-09 14:00", periods=bars, freq=FREQ[tf], tz="UTC")
    c = 2000 + np.arange(bars) * 0.8 + 6 * np.sin(np.arange(bars) / 4)  # trend rialzista con oscillazioni
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"time": t, "open": o, "high": np.maximum(o, c) + 0.5, "low": np.minimum(o, c) - 0.5,
                         "close": c, "tick_volume": 100, "spread": 20})


def setup(monkeypatch, macro_value):
    monkeypatch.setattr(mt, "candles", rising)
    monkeypatch.setattr(mt, "server_offset", lambda *a: 0)
    monkeypatch.setattr(mt, "tick", lambda s: types.SimpleNamespace(bid=2319.0, ask=2319.2))
    monkeypatch.setattr(mt, "symbol_info", lambda s: types.SimpleNamespace(
        digits=2, point=0.01, trade_stops_level=0, trade_tick_size=0.01, trade_tick_value=1.0,
        volume_min=0.01, volume_step=0.01, volume_max=50))
    monkeypatch.setattr(mt, "equity", lambda: 10000.0)
    monkeypatch.setattr(mt, "account", lambda: "conto demo ...123 (Prova-Server), capitale 10.000 USD")
    monkeypatch.setattr(engine, "confidence", lambda *a: {"pct": 40, "n": 500, "pari": 35})
    monkeypatch.setattr(engine, "dxy_series", lambda off: None)
    monkeypatch.setattr(macro, "calendar_block", lambda *a: None)
    monkeypatch.setattr(macro, "upcoming_events", lambda *a: [])
    monkeypatch.setattr(macro, "cot_score", lambda s: (None, []))
    monkeypatch.setattr(macro, "macro_score", lambda: (macro_value, ["macro di prova"]))
    monkeypatch.setattr(macro, "dollar_yields_score", lambda *a: (macro_value, ["dollaro di prova"]))
    monkeypatch.setattr(news_ai, "news_score", lambda *a: (None, []))
    orig = ta.trigger_score

    def forced(df, lv, c):
        s, w, r, st = orig(df, lv, c)
        st["swing_lows"].append((len(df) - 3, 2316.0))  # 3 sotto il bid di prova
        return 70.0, ["CHOCH rialzista (test)"], 0, st
    monkeypatch.setattr(ta, "trigger_score", forced)
    monkeypatch.setattr(engine, "symbol_cfg", lambda cfg, s: (cfg, None))
    return yaml.safe_load(open("config.yaml", encoding="utf-8"))


def test_shadow_fires_when_macro_disagrees(monkeypatch):
    cfg = setup(monkeypatch, -100)  # macro e dollaro fortemente contrari: il punteggio completo non passa
    db = storage.conn(":memory:")
    rep = engine.analyze("XAUUSD", cfg, db, now=NOW)
    assert rep["signal"] is None and "soglia" in rep["no_signal"]
    sh = rep["shadow"]
    assert sh and sh["direction"] == "BUY" and sh["id"].endswith("-tecnico") and sh["score"] > cfg["signal_threshold"]


def test_both_fire_when_macro_agrees_and_tables_stay_apart(monkeypatch):
    cfg = setup(monkeypatch, 60)
    db = storage.conn(":memory:")
    rep = engine.analyze("XAUUSD", cfg, db, now=NOW)
    assert rep["signal"]["direction"] == rep["shadow"]["direction"] == "BUY"
    text = tg.format_signal(rep["signal"])
    assert f"Forza del punteggio: {rep['total']:.0f} su 100" in text and "Confidenza" not in text
    assert "FIDUCIA: 62%" in tg.format_signal({**rep["signal"], "ml_probability": 0.62})
    storage.save_signal(db, rep["signal"])
    storage.save_signal(db, rep["shadow"], "ombra")
    storage.set_status(db, rep["shadow"]["id"], "stopped", result_r=-1.0, final=True, table="ombra")
    assert storage.realized_r_since(db, "") == 0  # la perdita ombra non tocca i limiti dei segnali veri
    assert storage.realized_r_since(db, "", "ombra") == -1.0
    # i limiti si applicano a ciascuna tabella separatamente: un segnale gia' aperto blocca il nuovo, per tipo
    rep2 = engine.analyze("XAUUSD", cfg, db, now=NOW)
    assert rep2["signal"] is None and "gia' aperto" in rep2["no_signal"]
    assert rep2["shadow"] is None  # chiuso in perdita ma creato da meno di 120 minuti


def test_confronto_waits_for_enough_trades():
    few = gui.confronto([{"result_r": 1.0}] * 5, [{"result_r": -1.0}] * 40)
    assert "Servono almeno 30" in few["verdetto"] and few["completo"]["operazioni"] == 5
    worse = gui.confronto([{"result_r": -0.5}] * 30, [{"result_r": 0.5}] * 30)
    assert "-1,00 R" in worse["verdetto"] and "non stanno aggiungendo valore" in worse["verdetto"]
    assert gui.summary([])["r_medio"] is None


def test_no_daily_cap_when_null(monkeypatch):
    cfg = setup(monkeypatch, 60)
    cfg["risk"]["max_signals_per_day"] = None
    cfg["risk"]["min_minutes_between_same_direction"] = 0
    db = storage.conn(":memory:")
    for k in range(5):  # 5 segnali chiusi oggi: con il limite a 3 il sesto sarebbe bloccato
        rep = engine.analyze("XAUUSD", cfg, db, now=NOW)
        assert rep["signal"], rep["no_signal"]
        storage.save_signal(db, {**rep["signal"], "id": f"s{k}", "created_at_utc": f"2026-12-09T0{k}:00:00+00:00"})
        storage.set_status(db, f"s{k}", "tp2_hit", result_r=3.0, final=True)
    assert engine.analyze("XAUUSD", cfg, db, now=NOW)["signal"]


def test_strong_contrary_news_block_the_signal_but_not_the_shadow(monkeypatch):
    cfg = setup(monkeypatch, 60)  # tutto a favore di un BUY
    monkeypatch.setattr(news_ai, "news_score", lambda *a: (-60.0, ["geopolitica: tregua nel Golfo"]))
    rep = engine.analyze("XAUUSD", cfg, storage.conn(":memory:"), now=NOW)
    assert rep["total"] > cfg["signal_threshold"] and rep["signal"] is None
    assert "direzione contraria" in rep["no_signal"] and "tregua" in rep["no_signal"]
    assert rep["shadow"]["direction"] == "BUY"
    cfg["news"]["block_against"] = None
    assert engine.analyze("XAUUSD", cfg, storage.conn(":memory:"), now=NOW)["signal"]
