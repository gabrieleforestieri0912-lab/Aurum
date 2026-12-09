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
