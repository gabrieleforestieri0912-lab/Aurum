import numpy as np
import pandas as pd
import pytest

import engine
import macro
import technical as ta

CFG = dict(swing_n=2, rsi=14, macd=[12, 26, 9], ema=[20, 50, 100, 200], atr=14,
           sweep_k=3, trigger_lookback=6)
RISK = dict(sl_buffer_atr=0.2, sl_atr_min=1.0, sl_atr_max=4.0, tp_rr=[2.0, 4.0])


def candles(closes, start="2026-11-02 00:00", freq="15min"):
    c = np.asarray(closes, float)  # candele semplici: open = close, ombre di 0,5
    return pd.DataFrame({"time": pd.date_range(start, periods=len(c), freq=freq, tz="UTC"),
                         "open": c, "high": c + 0.5, "low": c - 0.5, "close": c, "tick_volume": 100})


def zigzag(up=True, n=300):
    """Onde che salgono (o scendono): massimi e minimi crescenti."""
    t = np.arange(n)
    drift = 0.3 * t if up else -0.3 * t
    return 2000 + drift + 8 * np.sin(t / 4)


def test_swings_need_n_candles_after():
    df = candles([1, 2, 5, 2, 1, 1, 1])
    assert ta.swings(df, 2)[0] == [(2, 5.5)]
    assert ta.swings(df.iloc[:4], 2)[0] == []  # solo 1 candela dopo il picco: non ancora confermato


def test_structure_trend_and_no_lookahead():
    up = candles(zigzag(True))
    assert ta.structure(up)["trend"] == 1
    assert ta.structure(candles(zigzag(False)))["trend"] == -1
    # gli eventi fino a t non cambiano aggiungendo candele future
    early = ta.structure(up.iloc[:150])["events"]
    full = [e for e in ta.structure(up)["events"] if e[0] < 150]
    assert early == full


def test_bos_on_close_not_wick():
    # swing high a 105.5 (high); poi una candela con ombra oltre ma chiusura sotto: niente BOS
    closes = [100, 102, 105, 102, 100, 101, 103]
    df = candles(closes)
    df.loc[6, "high"] = 107
    assert not [e for e in ta.structure(df)["events"] if e[2] == 1]
    df.loc[6, "close"] = 106
    assert [e for e in ta.structure(df)["events"] if e[2] == 1]


def test_fvg_and_sweep():
    df = candles([100, 100, 100])
    df.loc[0, ["high"]] = 100.5
    df.loc[2, ["low", "close", "high"]] = [102, 103, 103.5]
    assert ta.fair_value_gaps(df)[0][1] == 1
    df = candles([100, 100, 100, 100])
    df.loc[3, ["high", "close"]] = [101.5, 99.8]  # supera 101 con l'ombra, chiude sotto
    assert ta.sweeps(df, [("PDH", 101.0, "high")])[0][1] == -1


def test_indicators_ranges():
    df = candles(zigzag(True))
    r = ta.rsi(df.close).dropna()
    assert r.between(0, 100).all()
    assert (ta.atr(df) > 0).all()
    lo, mid, hi = ta.bollinger(df.close)
    assert (lo.dropna() <= hi.dropna()).all()
    p = ta.pivots(110, 100, 105)
    assert p["P"] == pytest.approx(105) and p["R1"] == pytest.approx(110) and p["S1"] == pytest.approx(100)


def test_trading_day_changes_at_17_new_york():
    t = pd.Series(pd.to_datetime(["2026-12-09 21:59", "2026-12-09 22:01"], utc=True))  # 16:59 / 17:01 NY
    d = ta.trading_day(t)
    assert d.iloc[1] > d.iloc[0]


def test_plan_and_validate_buy_sell():
    p = engine.plan_levels("BUY", 2000.0, 2000.3, atr_v=3.0, swing_ref=1996.0, r=RISK)
    assert p["stop_loss"] < p["entry"] < p["take_profits"][0] < p["take_profits"][1]
    assert engine.validate("BUY", p["entry"], p["stop_loss"], p["take_profits"], 2.0, 0.1, 0.3) is None
    s = engine.plan_levels("SELL", 2000.0, 2000.3, atr_v=3.0, swing_ref=2004.0, r=RISK)
    assert s["take_profits"][1] < s["take_profits"][0] < s["entry"] < s["stop_loss"]
    assert engine.plan_levels("BUY", 2000, 2000.3, 3.0, 1980.0, RISK) is None  # SL troppo largo


def test_validate_rejects_bad_signals():
    assert engine.validate("BUY", 2000, 2005, [2010], 2, 0, 0)          # SL sopra l'entrata
    assert engine.validate("SELL", 2000, 2005, [2001], 2, 0, 0)         # TP sopra l'entrata
    assert engine.validate("BUY", 2000, 1995, [2005], 2, 0, 0)          # R:R 1:1
    assert engine.validate("BUY", 2000, 1999.5, [2001], 2, 0, 0.5)      # SL dentro lo spread


def test_lot_size_appendix_c():
    # capitale 10.000, rischio 1% = 100 $, SL 5 $, contratto 100 once -> 0,20 lotti
    assert engine.lot_size(100, 5, tick_size=0.01, tick_value=1.0, vol_min=0.01, vol_step=0.01, vol_max=50) == 0.2
    assert engine.lot_size(100, 5.3, 0.01, 1.0, 0.01, 0.01, 50) == 0.18  # per difetto
    assert engine.lot_size(1, 5, 0.01, 1.0, 0.01, 0.01, 50) == 0.0


def test_combine_skips_missing_modules():
    w = {"a": 1, "b": 3}
    assert engine.combine({"a": 40, "b": None}, w) == 40
    assert engine.combine({"a": 40, "b": 0}, w) == 10


def path(rows):
    return pd.DataFrame(rows, columns=["high", "low"])


def test_evaluate_path():
    s = {"direction": "BUY", "entry": 100, "stop_loss": 95, "tp1": 110, "tp2": 120}
    rr = [2, 4]
    assert engine.evaluate_path(s, path([[101, 94]]), rr)[:2] == ("stopped", -1.0)
    assert engine.evaluate_path(s, path([[111, 99], [105, 99.5]]), rr)[:2] == ("stopped", 1.0)  # TP1 poi BE
    assert engine.evaluate_path(s, path([[111, 99], [121, 101]]), rr)[:2] == ("tp2_hit", 3.0)
    assert engine.evaluate_path(s, path([[111, 94]]), rr)[:2] == ("stopped", -1.0)  # ambiguo: SL
    one = {**s, "tp2": 110}  # un solo TP: tutta la posizione chiude li', senza stop a pareggio
    assert engine.evaluate_path(one, path([[111, 99], [105, 94]]), [2])[:2] == ("tp_hit", 2.0)
    assert engine.evaluate_path(one, path([[109, 99], [105, 94]]), [2])[:2] == ("stopped", -1.0)
    sell = {"direction": "SELL", "entry": 100, "stop_loss": 105, "tp1": 90, "tp2": 80}
    assert engine.evaluate_path(sell, path([[101, 89]]), rr)[:2] == ("tp1_hit", 1.0)


def test_usd_sign_and_dxy():
    assert macro.usd_sign("XAUUSD") == 1 and macro.usd_sign("EURUSD") == 1
    assert macro.usd_sign("USDJPY") == -1 and macro.usd_sign("EURGBP") == 0
    prices = {"EURUSD": 1.08, "USDJPY": 150.0, "GBPUSD": 1.27, "USDCAD": 1.36, "USDSEK": 10.5, "USDCHF": 0.88}
    assert 100 < macro.dxy_from_pairs(prices) < 110  # valori plausibili -> DXY intorno a 104


def test_key_levels():
    h1 = candles(zigzag(True, 24 * 15), start="2026-11-02 00:00", freq="1h")
    lv = ta.key_levels(h1)
    assert lv["PDH"] > lv["PDL"] and lv["PWH"] > lv["PWL"]
    assert {"asian_high", "pivot_P", "daily_open"} <= lv.keys()
