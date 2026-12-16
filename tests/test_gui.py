import json

import pytest

import aggiorna
import gui
import main
import storage


def test_clean_makes_valid_json():
    out = gui.clean({"a": float("nan"), "b": [1.5, float("inf")], "c": None})
    assert json.loads(json.dumps(out)) == {"a": None, "b": [1.5, None], "c": None}


def test_report_with_and_without_trades(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB", str(tmp_path / "t.db"))
    assert "Nessuna operazione chiusa" in gui.report("2026-11")
    db = storage.conn()
    db.execute("insert into signals values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               ("x", "2026-11-03T10:00:00+00:00", "XAUUSD", "BUY", "tp2_hit", 1, 0.9, 1.2, 1.4, 0.1,
                "", "2026-11-03T15:00:00+00:00", 3.0, "{}"))
    db.commit()
    page = gui.report("2026-11")
    assert "TP2 preso" in page and "+3,00 R" in page and "Compra" in page


def test_report_mixed_date_formats_and_comparison(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB", str(tmp_path / "t.db"))
    db = storage.conn()
    for i, closed in enumerate(("2026-11-03T15:00:00+00:00", "2026-11-04T15:00:00.123456+00:00")):
        db.execute("insert into signals values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (f"x{i}", closed, "XAUUSD", "BUY", "stopped", 1, 0.9, 1.2, 1.4, 0.1, "", closed, -1.0, "{}"))
    db.commit()
    page = gui.report("2026-11")
    assert "2 operazioni chiuse" in page and "Sola parte tecnica" in page


def test_second_aurum_does_not_start(monkeypatch):
    monkeypatch.setattr(gui, "PORT", 8799)
    first = gui.Server(("127.0.0.1", 8799), gui.Handler)
    started = []
    monkeypatch.setattr(gui, "worker", lambda cfg: started.append(cfg))
    try:
        gui.serve({}, open_browser=False)  # porta occupata: deve tornare subito, senza ciclo di analisi
    finally:
        first.server_close()
    assert started == []


@pytest.fixture
def updates(monkeypatch):
    """aggiorna.update finto: restituisce changed e conta le chiamate."""
    calls = []
    result = {"changed": True}
    monkeypatch.setattr(aggiorna, "update", lambda: calls.append(1) or (result["changed"], "Aggiornato alla versione x"))
    monkeypatch.setenv("AURUM_AVVIO", "1")
    yield calls, result
    gui.RESTART.clear()


def test_update_check_only_when_opened_from_the_launcher(updates, monkeypatch):
    calls, _ = updates
    monkeypatch.delenv("AURUM_AVVIO")  # python gui.py a mano: nessuno saprebbe riaprirlo
    assert gui.update_check({"auto_update": {"enabled": True, "check_hours": 0}})() is False
    assert calls == []


def test_update_check_respects_settings(updates):
    calls, result = updates
    assert gui.update_check({"auto_update": {"enabled": False, "check_hours": 0}})() is False
    assert gui.update_check({"auto_update": {"enabled": True, "check_hours": 1}})() is False  # troppo presto
    assert calls == []
    check = gui.update_check({"auto_update": {"enabled": True, "check_hours": 0}})
    assert check() is True and gui.STATE["aggiornamento"] == "Aggiornato alla versione x"
    result["changed"] = False
    assert check() is False and len(calls) == 2


def test_analysis_loop_ends_between_cycles_when_told_to(monkeypatch, tmp_path):
    runs = []
    monkeypatch.setattr(main, "PAUSE", tmp_path / "PAUSA")
    monkeypatch.setattr(main, "run_once", lambda cfg, db, **k: runs.append(1) or [])
    monkeypatch.setattr(main, "handle_commands", lambda db, cfg: None)
    monkeypatch.setattr(main.tg, "send", lambda text: None)
    main.loop({"ai": {"enabled": False}, "loop_minutes": 5}, None, stop=lambda: True)
    assert runs == [1]  # un ciclo completo, poi esce senza aspettare i 5 minuti


def test_new_version_closes_the_server_with_the_restart_code(updates, monkeypatch):
    monkeypatch.setattr(gui, "PORT", 8798)
    monkeypatch.setattr(gui.mt, "connect", lambda: None)
    monkeypatch.setattr(gui.mt, "source_name", lambda: "prova")
    monkeypatch.setattr(gui.main, "loop", lambda *a, **k: None)  # il ciclo finisce = versione nuova scaricata
    monkeypatch.setattr(gui.storage, "conn", lambda: None)
    assert gui.serve({}, open_browser=False) == aggiorna.RESTART


def test_signal_history_for_excel(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB", str(tmp_path / "t.db"))
    db = storage.conn()
    sig = dict(id="a", created_at_utc="2026-11-03T10:00:00+00:00", symbol="XAUUSD", direction="BUY", status="active",
               entry=3700.5, stop_loss=3690.0, take_profits=[3721.5, 3742.5], lots=0.1, valid_until_utc="", score=41.2,
               reasons=["BOS rialzista", "H4 a favore"])
    storage.save_signal(db, sig)
    storage.save_signal(db, {**sig, "id": "b", "created_at_utc": "2026-11-04T10:00:00+00:00", "score": 20}, "deboli")
    storage.set_status(db, "a", "stopped", result_r=-1.0, final=True)
    head, weak, full = gui.signals_csv().strip().split("\r\n")
    assert head.startswith("﻿Creato (UTC);Simbolo") and weak.split(";")[3] == "debole"
    assert full.startswith("2026-11-03 10:00;XAUUSD;Compra;pieno;41,2;3700,5;3690,0;") and ";stop;" in full and ";-1,0;" in full
