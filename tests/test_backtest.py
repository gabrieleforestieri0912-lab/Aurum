import numpy as np
import pandas as pd
import yaml

import backtest as bt


def m15(days=45, seed=3):
    rng = np.random.default_rng(seed)
    t = pd.date_range("2026-01-05", periods=days * 96, freq="15min", tz="UTC")
    c = 2000 * np.exp(np.cumsum(rng.normal(0, 0.0015, len(t))))
    o = np.r_[c[0], c[:-1]]
    w = np.abs(rng.normal(0, 0.0007, len(t))) * c
    return pd.DataFrame({"time": t, "open": o, "high": np.maximum(o, c) + w, "low": np.minimum(o, c) - w,
                         "close": c, "tick_volume": 100, "spread": 20})


def cfg():
    c = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    c["technical"]["bars"] = 100
    return c


def test_daily_candle_usable_only_after_17_new_york():
    d1 = bt.resample(m15(5), "D1")
    # 2026-01-07 15:00 UTC = 10:00 New York: il giorno di trading del 7 non e' ancora chiuso
    now = pd.Timestamp("2026-01-07 15:00", tz="UTC")
    usable = d1[d1.close_time <= now]
    assert usable.close_time.max() == pd.Timestamp("2026-01-06 22:00", tz="UTC")  # 17:00 NY del 6


def test_hourly_resample_matches_m15():
    df = m15(2)
    h1 = bt.resample(df, "H1")
    first = df.iloc[:4]
    assert h1.high.iloc[0] == first.high.max() and h1.close.iloc[0] == first.close.iloc[-1]
    assert h1.close_time.iloc[0] == df.time.iloc[0] + pd.Timedelta("1h")


def test_precompute_has_no_lookahead():
    """I punteggi di una candela non cambiano se si tolgono tutte le candele successive."""
    df, c = m15(), cfg()
    full = bt.precompute(df, c, log=lambda *_: None, min_htf=20)
    cut_at = full.index[len(full) // 2]
    part = bt.precompute(df.iloc[:cut_at + 1], c, log=lambda *_: None, min_htf=20)
    a, b = full.loc[cut_at], part.loc[cut_at]
    for k in ("structure", "h4", "trigger", "has_trigger", "reversal", "atr"):
        assert a[k] == b[k], k


def test_simulate_one_trade_at_a_time_and_costs():
    df, c = m15(), cfg()
    c["signal_threshold"] = 5
    feat = bt.precompute(df, c, log=lambda *_: None, min_htf=20)
    tr = bt.simulate(df, feat, c, point=0.01, digits=2)
    assert len(tr) > 0
    assert (tr.time.iloc[1:].to_numpy() >= tr.exit_time.iloc[:-1].to_numpy()).all()
    c["backtest"]["commission_price"] = 1.0
    costly = bt.simulate(df, feat, c, point=0.01, digits=2)
    assert costly.R.sum() < tr.R.sum()


def test_stats():
    tr = pd.DataFrame({"time": pd.date_range("2026-01-01", periods=4, freq="30D", tz="UTC"),
                       "R": [2.0, -1.0, -1.0, 3.0]})
    s = bt.stats(tr)
    assert s["operazioni"] == 4 and s["win_rate_%"] == 50.0
    assert s["profit_factor"] == 2.5 and s["expectancy_R"] == 0.75 and s["max_drawdown_R"] == 2.0
