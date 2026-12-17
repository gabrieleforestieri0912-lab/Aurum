"""Nota dell'AI, percentuale di fiducia e aggiornamento dei segnali aperti."""
import json
import types

import pandas as pd
import pytest

import backtest
import engine
import main
import storage
import telegram_bot as tg
from tests.test_ombra import NOW, gui, mt, setup


@pytest.fixture
def rig(monkeypatch):
    """Un segnale vero sull'oro, AI finta che registra le chiamate, messaggi raccolti in sent."""
    cfg, db, sent, ai = setup(monkeypatch, 60), storage.conn(":memory:"), [], {"answer": "Parere: prudente. Trend a favore.", "calls": []}
    cfg["symbols"] = ["XAUUSD"]
    real = engine.analyze
    monkeypatch.setattr(main.engine, "analyze", lambda sym, c, d: real(sym, c, d, now=NOW))
    monkeypatch.setattr(main.news_ai, "update", lambda *a: None)
    monkeypatch.setattr(main.engine, "track", lambda *a: None)
    monkeypatch.setattr(main, "announce", sent.append)
    monkeypatch.setattr(storage, "now_iso", lambda: NOW.isoformat(timespec="seconds"))
    monkeypatch.setattr(main.ai_brief, "explain_signal", lambda rep, msg, c: ai["calls"].append(msg) or ai["answer"])
    return cfg, db, sent, ai


def saved(db):
    return json.loads(storage.last_signal(db)["data"])


def test_ai_note_is_sent_and_stays_in_the_signal(rig):
    cfg, db, sent, ai = rig
    main.run_once(cfg, db, echo=False)
    assert len(sent) == 1 and "Nota dell'AI: Parere: prudente." in sent[0] and "FIDUCIA" in sent[0]
    assert "FIDUCIA" in ai["calls"][0]  # l'AI conosce la percentuale e non ne inventa un'altra
    assert saved(db)["ai_note"].startswith("Parere: prudente") and engine.open_state(db)[0]["ai_note"]


def test_missing_ai_note_is_retried_until_it_arrives(rig):
    cfg, db, sent, ai = rig
    ai["answer"] = None
    main.run_once(cfg, db, echo=False)
    assert "Nota dell'AI" not in sent[0] and "ai_note" not in saved(db)  # il segnale parte comunque
    ai["answer"] = "Parere: contrario."
    main.run_once(cfg, db, echo=False)
    main.run_once(cfg, db, echo=False)
    assert len(ai["calls"]) == 2 and sent[1:] == ["Nota dell'AI sul segnale XAUUSD BUY: Parere: contrario."]


def test_confidence_comes_from_the_history_of_that_symbol_and_band(tmp_path):
    (tmp_path / "XAUUSD.json").write_text(json.dumps({"fiducia": [
        {"da": 10, "n": 700, "vinte": 33, "pari": 35}, {"da": 35, "n": 900, "vinte": 37, "pari": 35}]}))
    assert engine.confidence("XAUUSD", -20, tmp_path) == {"pct": 33, "n": 700, "pari": 35}
    assert engine.confidence("XAUUSD.m", 80, tmp_path)["pct"] == 37
    assert engine.confidence("EURUSD", 80, tmp_path) is None
    low = "\n".join(tg.confidence_lines({"confidence": {"pct": 33, "n": 700, "pari": 35}}))
    assert "FIDUCIA: 33%" in low and "hanno perso" in low
    assert "hanno perso" not in "\n".join(tg.confidence_lines({"confidence": {"pct": 37, "n": 900, "pari": 35}}))
    assert "non stimabile" in tg.confidence_lines({"confidence": 0.7})[0]  # segnali salvati da versioni vecchie


def test_confidence_bands_from_backtest():
    tr = pd.DataFrame({"score": [20] * 60 + [-40] * 60 + [60] * 10, "R": ([3.0] + [-1.0] * 3) * 15 + [1.0, -1.0] * 30 + [1.0] * 10})
    asked = []
    assert backtest.confidence(lambda th: asked.append(th) or tr) == [{"da": 10, "n": 60, "vinte": 25, "pari": 25}, {"da": 35, "n": 60, "vinte": 50, "pari": 50}]
    assert asked == [10, 35, 50]  # ogni fascia simulata dalla propria soglia
    assert backtest.confidence(lambda th: pd.DataFrame()) == []


def test_open_signal_follows_the_price_and_warns_once_when_invalidated(rig, monkeypatch):
    cfg, db, sent, _ = rig
    main.run_once(cfg, db, echo=False)
    sig = saved(db)
    risk = sig["entry"] - sig["stop_loss"]
    monkeypatch.setattr(mt, "tick", lambda s: types.SimpleNamespace(bid=sig["entry"] + risk / 2, ask=sig["entry"] + risk))
    [live] = engine.open_state(db)
    assert live["now_r"] == pytest.approx(0.5) and live["status"] == "active" and not live["expired"]
    storage.set_status(db, sig["id"], "tp1_hit")
    assert engine.open_state(db)[0]["now_r"] == pytest.approx(1.25)  # meta' chiusa a 2R, meta' a +0,5R
    storage.set_status(db, sig["id"], "active")

    msgs, close = [], {"v": sig["invalidation"]["price"] + 1}
    bars = lambda *a: pd.DataFrame({"time": [pd.Timestamp(NOW) - pd.Timedelta("1h"), pd.Timestamp(NOW) + pd.Timedelta("15min")],
                                    "close": [0.0, close["v"]]})  # la prima candela e' di prima del segnale: non conta
    monkeypatch.setattr(mt, "candles", bars)
    check = lambda: engine.check_invalidation(db, storage.last_signal(db), "signals", 0, msgs.append)
    check()
    assert msgs == []
    close["v"] = sig["invalidation"]["price"] - 1
    check()
    check()
    assert len(msgs) == 1 and "non piu' valido" in msgs[0] and engine.open_state(db)[0]["invalidated_at"]


def test_open_signals_refresh_every_minute_between_analyses(monkeypatch, tmp_path):
    runs, tracked, shown = [], [], []
    monkeypatch.setattr(main, "PAUSE", tmp_path / "PAUSA")
    monkeypatch.setattr(main, "run_once", lambda *a, **k: runs.append(1) or [])
    monkeypatch.setattr(main, "handle_commands", lambda *a: None)
    monkeypatch.setattr(main.tg, "send", lambda text: None)
    monkeypatch.setattr(main.engine, "track", lambda *a: tracked.append(1))
    monkeypatch.setattr(main.engine, "open_state", lambda db: ["aperto"])
    wake = types.SimpleNamespace(wait=lambda s: False)  # niente attesa vera
    main.loop({"ai": {"enabled": False}, "loop_minutes": 5}, None, wake=wake, stop=lambda: len(runs) == 2, on_open=shown.append)
    assert len(tracked) == 5 and len(shown) == 7  # una volta per analisi (2) piu' ogni minuto (5)
