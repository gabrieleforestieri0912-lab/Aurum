"""Segnali deboli: punteggio sotto la soglia, stessi controlli, rischio dimezzato, contati a parte."""
import main
import storage
import telegram_bot as tg
from tests.test_ombra import NOW, engine, gui, setup


def weak_setup(monkeypatch):
    cfg = setup(monkeypatch, 60)
    cfg["signal_threshold"] = 90  # il punteggio di prova resta sotto la soglia
    return cfg, storage.conn(":memory:")


def test_weak_signal_below_threshold_with_half_risk(monkeypatch):
    cfg, db = weak_setup(monkeypatch)
    rep = engine.analyze("XAUUSD", cfg, db, now=NOW)
    weak = rep["weak"]
    assert rep["signal"] is None and weak["direction"] == "BUY" and weak["id"].endswith("-debole")
    text = tg.format_signal(weak)
    assert text.startswith("SEGNALE DEBOLE: punteggio +") and "sotto la soglia di 90" in text
    cfg["signal_threshold"] = 35
    full = engine.analyze("XAUUSD", cfg, db, now=NOW)
    assert full["weak"] is None and not tg.format_signal(full["signal"]).startswith("SEGNALE DEBOLE")
    assert abs(weak["lots"] - full["signal"]["lots"] / 2) <= 0.011


def test_weak_signal_can_be_switched_off_and_respects_min_score(monkeypatch):
    cfg, db = weak_setup(monkeypatch)
    for value in (None, 89):
        cfg["weak_signals"]["min_score"] = value
        assert engine.analyze("XAUUSD", cfg, db, now=NOW)["weak"] is None


def test_weak_counts_real_losses_but_never_blocks_a_real_signal(monkeypatch):
    cfg, db = weak_setup(monkeypatch)
    weak = engine.analyze("XAUUSD", cfg, db, now=NOW)["weak"]
    storage.save_signal(db, weak, "deboli")
    again = engine.analyze("XAUUSD", cfg, db, now=NOW)
    assert again["weak"] is None and "nemmeno un segnale debole: segnale gia' aperto" in again["no_signal"]
    cfg["signal_threshold"] = 35
    real = engine.analyze("XAUUSD", cfg, db, now=NOW)["signal"]
    assert real  # quello debole aperto non lo blocca
    db2 = storage.conn(":memory:")
    storage.save_signal(db2, {**real, "symbol": "EURUSD"})
    storage.set_status(db2, real["id"], "stopped", result_r=-3.0, final=True)
    db2.execute("update signals set closed_utc = ?", (NOW.isoformat(),))
    cfg["signal_threshold"] = 90
    assert engine.analyze("XAUUSD", cfg, db2, now=NOW)["weak"] is None  # limite di perdita dei segnali veri


def test_weak_is_sent_only_without_a_full_signal_and_counted_apart(monkeypatch):
    cfg, db = weak_setup(monkeypatch)
    weak = engine.analyze("XAUUSD", cfg, db, now=NOW)
    cfg["signal_threshold"] = 35
    full = {**engine.analyze("XAUUSD", cfg, db, now=NOW), "symbol": "EURUSD"}
    sent = []
    cfg["ai"]["enabled"], cfg["symbols"] = False, ["XAUUSD", "EURUSD"]
    monkeypatch.setattr(main, "announce", sent.append)
    monkeypatch.setattr(main.news_ai, "update", lambda *a: None)
    monkeypatch.setattr(main.engine, "track", lambda *a: None)
    reps = {"XAUUSD": weak, "EURUSD": full}
    monkeypatch.setattr(main.engine, "analyze", lambda sym, *a: reps[sym])
    main.run_once(cfg, db)
    assert len(sent) == 1 and "DEBOLE" not in sent[0] and not storage.open_signals(db, "deboli")
    cfg["symbols"] = ["XAUUSD"]
    main.run_once(cfg, db)
    assert "SEGNALE DEBOLE" in sent[1] and len(storage.open_signals(db, "deboli")) == 1
    assert gui.confronto([], [], [{"result_r": -1.0}])["deboli"]["operazioni"] == 1
