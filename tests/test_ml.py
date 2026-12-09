import json

import numpy as np

import ai_brief
import data_online
import engine
import ml


def row(forza, rng):
    r = ml.features(forza * 100, 30, 40, 20, 0, 1.0, 2000.0, 1.5, int(rng.integers(24)), 1)
    return r


def test_ml_learns_a_simple_pattern():
    rng = np.random.default_rng(1)
    forza = rng.uniform(0.2, 1.0, 400)
    rows = [row(f, rng) for f in forza]
    wins = (forza + rng.normal(0, 0.15, 400) > 0.6).astype(int)  # piu' forza = piu' probabilita' di guadagno
    m = ml.fit(rows, wins)
    assert ml.predict(m, row(0.95, rng)) > 0.7 > 0.3 > ml.predict(m, row(0.25, rng))
    assert m["n"] == 400 and 0 < m["base_win_rate"] < 1


def test_features_are_relative_to_trade_direction():
    buy = ml.features(50, 40, 60, 30, 1, 2.0, 2000, 3.0, 12, 1)
    sell = ml.features(-50, -40, -60, -30, -1, 2.0, 2000, 3.0, 12, -1)
    assert buy == sell and buy["sl_in_atr"] == 1.5 and buy["inversione"] == 1.0


def test_symbol_params_used_only_when_validated(tmp_path):
    cfg = {"signal_threshold": 35, "weights": {"structure": 2.0, "trigger": 1.5}}
    assert engine.symbol_cfg(cfg, "XAUUSD", tmp_path) == (cfg, None)  # nessun file
    p = {"attivo": False, "signal_threshold": 55, "trigger_weight": 3.0, "ml": None}
    (tmp_path / "XAUUSD.json").write_text(json.dumps(p))
    assert engine.symbol_cfg(cfg, "XAUUSD", tmp_path)[0] is cfg  # criteri non superati: valori di config
    p.update(attivo=True, ml={"w": []})
    (tmp_path / "XAUUSD.json").write_text(json.dumps(p))
    c, model = engine.symbol_cfg(cfg, "xauusd", tmp_path)
    assert c["signal_threshold"] == 55 and c["weights"]["trigger"] == 3.0 and model == {"w": []}
    assert cfg["weights"]["trigger"] == 1.5  # la configurazione originale non viene toccata


def test_ai_errors_never_stop_the_system():
    def boom(*a):
        raise RuntimeError("API non raggiungibile")
    assert ai_brief.safe(boom, "x") is None


def test_online_symbols_and_specs():
    assert data_online.td_symbol("XAUUSD") == "XAU/USD" and data_online.td_symbol("eurusd") == "EUR/USD"
    assert data_online.specs("XAUUSD")[:2] == (0.01, 2)
    assert data_online.specs("USDJPY")[:2] == (0.001, 3)
    assert data_online.specs("GBPUSD")[:2] == (0.00001, 5)
