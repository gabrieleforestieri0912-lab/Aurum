"""L'esito di Aurum deve essere quello di chi segue il segnale alla lettera (caso USDJPY del 17/12/2026:
Aurum segnava +1 R per una gestione a TP1 che il segnale non diceva, il cliente aveva preso lo stop)."""
import json
import types

import pandas as pd
import pytest

import data_mt5 as mt
import engine
import gui
import main
import storage
import telegram_bot as tg
from tests.test_ombra import NOW, setup


@pytest.fixture
def opened(monkeypatch):
    """Un BUY sull'oro aperto; follow(basso, alto, ...) lo segue su candele M1 a quei prezzi bid."""
    cfg, db, msgs = setup(monkeypatch, 60), storage.conn(":memory:"), []
    sig = engine.analyze("XAUUSD", cfg, db, now=NOW)["signal"]
    storage.save_signal(db, sig)
    monkeypatch.setattr(storage, "now_iso", lambda: NOW.isoformat(timespec="seconds"))
    monkeypatch.setattr(engine, "check_invalidation", lambda *a: None)

    def follow(*bars):
        t = pd.date_range(NOW, periods=len(bars), freq="1min")
        monkeypatch.setattr(mt, "candles_since", lambda *a: pd.DataFrame(
            [dict(time=x, low=lo, high=hi, spread=20) for x, (lo, hi) in zip(t, bars)]))
        engine.track(db, cfg, msgs.append)
        return storage.last_signal(db)
    return cfg, db, sig, msgs, follow


def test_take_profit_closes_everything_even_if_price_then_falls_to_the_stop(opened):
    _, _, sig, msgs, follow = opened
    e, [tp], sl = sig["entry"], sig["take_profits"], sig["stop_loss"]
    row = follow((e, tp + 0.1), (sl - 1, e))
    assert (row["status"], row["result_r"]) == ("tp_hit", 2.0)
    assert len(msgs) == 1 and "take profit raggiunto, posizione chiusa" in msgs[0] and "+2.0R" in msgs[0]


def test_message_says_everything_needed_to_get_that_result(opened):
    sig = opened[2]
    text = tg.format_signal(sig)
    assert "Take Profit: " in text and "TP2" not in text and "nell'ordine" in text
    assert "Entra solo tra " in text and "conto demo ...123" in text and "rischio 1%" in text


def test_entry_closes_once_when_price_leaves_the_range(opened):
    _, db, sig, msgs, follow = opened
    lo, hi = sig["entry_range"]
    assert hi - sig["entry"] == pytest.approx(0.25 * (sig["entry"] - sig["stop_loss"]), abs=0.011)
    follow((lo - 0.1, hi - 0.3))  # bid + spread 0,20 ancora nella fascia: chi compra paga l'ask
    assert msgs == [] and not engine.open_state(db)[0]["expired"]
    follow((lo, hi))
    follow((lo, hi))
    assert len(msgs) == 1 and "entrata chiusa" in msgs[0]
    assert engine.open_state(db)[0]["expired"] and storage.last_signal(db)["status"] == "active"  # chi e' dentro resta seguito


def test_old_signals_keep_their_two_targets_and_an_honest_label(opened):
    _, db, sig, msgs, follow = opened
    e, risk = sig["entry"], sig["entry"] - sig["stop_loss"]
    old = {**sig, "id": "vecchio", "created_at_utc": "2026-12-09T14:05:01+00:00", "take_profits": [e + 2 * risk, e + 4 * risk], "risk_reward": [2.0, 4.0]}
    old.pop("entry_range")
    storage.save_signal(db, old)
    row = follow((e + 0.5, e + 2 * risk))
    assert row["id"] == "vecchio" and row["status"] == "tp1_hit"
    assert any("Chiudi meta' posizione e sposta lo stop loss" in m for m in msgs)
    row = follow((e + 0.5, e + 2 * risk), (e - 0.1, e + 1))
    assert row["result_r"] == 1.0 and gui.stato(row) == "TP1, poi pareggio"
    assert gui.stato({"status": "stopped", "result_r": -1.0}) == "stop"


def test_no_signal_when_history_says_this_kind_loses(monkeypatch):
    cfg, db = setup(monkeypatch, 60), storage.conn(":memory:")
    monkeypatch.setattr(engine, "confidence", lambda *a: {"pct": 34, "n": 522, "pari": 36})
    rep = engine.analyze("XAUUSD", cfg, db, now=NOW)
    assert rep["signal"] is None and "34%, sotto il 36%" in rep["no_signal"]
    assert rep["shadow"]  # non inviato, ma seguito: cosi' si vede dal vivo se il blocco ha ragione
    cfg["signal_threshold"] = 90
    assert engine.analyze("XAUUSD", cfg, db, now=NOW)["weak"] is None
    monkeypatch.setattr(engine, "confidence", lambda *a: {"pct": 36, "n": 522, "pari": 36})
    assert engine.analyze("XAUUSD", cfg, db, now=NOW)["weak"]


def test_ml_filter_decides_full_signals_but_not_weak_ones(monkeypatch):
    cfg, db = setup(monkeypatch, 60), storage.conn(":memory:")
    monkeypatch.setattr(engine, "confidence", lambda *a: {"pct": 34, "n": 522, "pari": 36})
    monkeypatch.setattr(engine, "symbol_cfg", lambda c, s: (c, {"finto": 1}))
    prob = {"v": 0.55}
    monkeypatch.setattr(engine.ml, "predict", lambda *a: prob["v"])
    sig = engine.analyze("XAUUSD", cfg, db, now=NOW)["signal"]
    assert sig["ml_probability"] == 0.55 and "solo su un conto demo" in tg.format_signal(sig)
    prob["v"] = 0.45
    assert "filtro ML" in engine.analyze("XAUUSD", cfg, db, now=NOW)["no_signal"]
    prob["v"], cfg["signal_threshold"] = 0.9, 90
    assert engine.analyze("XAUUSD", cfg, db, now=NOW)["weak"] is None


def test_account_stays_on_this_computer(monkeypatch):
    seen = []
    monkeypatch.setattr(main.ai_brief, "explain_signal", lambda rep, msg, ai: seen.append(msg))
    monkeypatch.setattr(main, "report_text", lambda rep: "")
    sig = engine.analyze("XAUUSD", setup(monkeypatch, 60), storage.conn(":memory:"), now=NOW)["signal"]
    main.add_ai_note(None, sig, "signals", {}, {"ai": {"enabled": True}})
    assert "Lotti suggeriti" in seen[0] and "Prova-Server" not in seen[0] and "10.000" not in seen[0]


def test_account_line(monkeypatch):
    info = types.SimpleNamespace(login=51234789, trade_mode=0, server="Broker-Demo", equity=101792.07, currency="USD")
    monkeypatch.setattr(mt, "mt5", types.SimpleNamespace(account_info=lambda: info, ACCOUNT_TRADE_MODE_DEMO=0))
    monkeypatch.delenv("FONTE_DATI", raising=False)
    assert mt.account() == "conto demo ...789 (Broker-Demo), capitale 101.792 USD"
    monkeypatch.setenv("FONTE_DATI", "online")
    monkeypatch.setenv("CAPITALE_CONTO", "10000")
    assert mt.account() == "capitale di 10.000 USD scritto in CAPITALE_CONTO"
    monkeypatch.setenv("CAPITALE_CONTO", "")
    assert mt.account() is None
