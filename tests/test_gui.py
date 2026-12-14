import json

import gui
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
