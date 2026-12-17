"""Backtest e walk-forward (sezione 9).

Usa ESATTAMENTE le funzioni del sistema live (technical.tf_score, trigger_score, key_levels,
engine.entry_gate, build_trade, validate, evaluate_path), applicate candela per candela
solo con i dati disponibili in quel momento.

  python backtest.py --symbol XAUUSD --years 3
  python backtest.py --csv storico_m15.csv --symbol XAUUSD     (colonne: time,open,high,low,close,tick_volume,spread)

Cosa NON entra nel backtest (non esiste uno storico "come era allora" facile da ottenere):
macro FRED, notizie, COT e filtro calendario. Il backtest misura quindi solo la parte tecnica
(struttura + trigger), che nel sistema live viene combinata con gli altri moduli.
"""
import argparse
import copy
import pickle
import sys
import time as clock
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import engine
import ml
import settings
import technical as ta
from technical import NY

HTF = ("D1", "H4", "H1")
STEP = pd.Timedelta(minutes=15)


# ---------------------------------------------------------------- dati
def load_mt5(symbol, years, cfg):
    import data_mt5 as mt
    from dotenv import load_dotenv
    load_dotenv()
    mt.connect()
    info = mt.symbol_info(symbol)
    off = mt.server_offset(cfg["broker_utc_offset_hours"], symbol)
    # a numero di candele, non a date: 3 anni di calendario superano il limite di 100.000 barre del terminale
    n = min(int(years * 365 * 5 / 7 * 96), mt.mt5.terminal_info().maxbars - 1)
    rates = mt.mt5.copy_rates_from_pos(mt.broker_name(symbol), mt.mt5.TIMEFRAME_M15, 1, n)  # 1 = solo candele chiuse
    if rates is None or len(rates) == 0:
        raise SystemExit(f"Nessuno storico M15 per {symbol}: {mt.mt5.last_error()}. In MT5 apri un grafico "
                         "M15 del simbolo e scorri indietro, oppure alza 'Max barre nel grafico' nelle opzioni.")
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df.time - off, unit="s", utc=True)
    return df, info.point, info.digits


def load_csv(path):
    df = pd.read_csv(path)
    df["time"] = pd.to_datetime(df.time, utc=True)
    if "spread" not in df:
        df["spread"] = 0
    return df.sort_values("time").reset_index(drop=True)


def resample(m15, tf):
    """Candele del timeframe superiore costruite dalle M15, con l'ora di CHIUSURA di ciascuna:
    una candela si usa solo dopo la sua chiusura (niente look-ahead)."""
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "tick_volume": "sum"}
    if tf == "D1":  # giorno di trading 17:00-17:00 New York
        g = m15.assign(day=ta.trading_day(m15.time)).groupby("day")
        df = g.agg(time=("time", "first"), **{k: (k, v) for k, v in agg.items()}).reset_index()
        df["close_time"] = [pd.Timestamp(datetime(d.year, d.month, d.day, 17, tzinfo=NY)).tz_convert("UTC")
                            for d in df.day]
        return df.drop(columns="day")
    rule = {"H4": "4h", "H1": "1h"}[tf]
    df = m15.resample(rule, on="time", label="left", closed="left").agg(agg).dropna().reset_index()
    df["close_time"] = df.time + pd.Timedelta(rule)
    return df


# ---------------------------------------------------------------- calcolo dei punteggi
def precompute(m15, cfg, log=print, min_htf=210):
    """Per ogni candela M15 chiusa: punteggi di struttura e trigger come li vedrebbe il sistema live."""
    t = cfg["technical"]
    win = t["bars"]
    htf = {tf: resample(m15, tf) for tf in HTF}
    scores = {}
    for tf in HTF:
        df, out = htf[tf], np.full(len(htf[tf]), np.nan)
        for j in range(min_htf, len(df)):  # 210 candele: serve storia per la EMA 200
            out[j] = ta.tf_score(df.iloc[max(0, j - win + 1):j + 1], t)[0]
        scores[tf] = out
        log(f"  {tf}: {np.isfinite(out).sum()} candele valutate")
    h1 = htf["H1"]
    levels_cache = {}
    close_t = m15.time + STEP
    utc = lambda s: s.dt.tz_convert(None).to_numpy()
    avail = {tf: np.searchsorted(utc(htf[tf].close_time), utc(close_t), side="right") - 1 for tf in HTF}
    w = t["structure_tf_weights"]
    rows, t0 = [], clock.time()
    for i in range(win, len(m15)):
        js = {tf: avail[tf][i] for tf in HTF}
        if min(js.values()) < 0 or any(np.isnan(scores[tf][js[tf]]) for tf in HTF):
            continue
        jh = js["H1"]
        if jh not in levels_cache:
            levels_cache[jh] = ta.key_levels(h1.iloc[max(0, jh - 240):jh + 1])
        window = m15.iloc[i - win + 1:i + 1]
        trig, why, rev, st = ta.trigger_score(window, levels_cache[jh], t)
        atr_v = float(ta.atr(window, t["atr"]).iloc[-1])
        rows.append(dict(i=i, structure=sum(w[tf] * scores[tf][js[tf]] for tf in HTF) / sum(w.values()),
                         h4=scores["H4"][js["H4"]], trigger=trig, has_trigger=bool(why), reversal=rev, atr=atr_v,
                         swing_lows=st["swing_lows"][-5:], swing_highs=st["swing_highs"][-5:]))
        if len(rows) % 5000 == 0:
            done = (i - win) / (len(m15) - win)
            log(f"  M15: {done:.0%} ({clock.time() - t0:.0f} s)")
    return pd.DataFrame(rows).set_index("i")


# ---------------------------------------------------------------- simulazione
def simulate(m15, feat, cfg, point, digits, start=None, end=None, model=None):
    """Simula i segnali tra due istanti (UTC). Una posizione alla volta, costi inclusi.
    model: filtro ML (ml.fit); scarta i segnali con probabilita' di guadagno sotto backtest.ml.min_prob."""
    r, bt = cfg["risk"], cfg["backtest"]
    w = cfg["weights"]
    times = m15.time
    close, spread = m15.close.to_numpy(), m15.spread.to_numpy() * point
    path_df = m15[["high", "low"]].assign(spread_price=spread)
    trades, busy_until, per_day = [], -1, {}
    totals = (w["structure"] * feat.structure + w["trigger"] * feat.trigger) / (w["structure"] + w["trigger"])
    sig_t = times[feat.index] + STEP  # il segnale nasce alla chiusura della candela i
    # prefiltro veloce: candele che possono superare soglia e trigger (poi entry_gate decide davvero)
    cand = (totals.abs() >= cfg["signal_threshold"]) & feat.has_trigger &            (np.sign(feat.trigger) == np.sign(totals)) & (spread[feat.index] <= r["max_spread_atr"] * feat.atr)
    if start is not None:
        cand &= sig_t.to_numpy() >= start
    if end is not None:
        cand &= sig_t.to_numpy() < end
    for i, f in feat[cand].iterrows():
        ti = times[i] + STEP
        if i <= busy_until:
            continue
        total = totals[i]
        direction, _ = engine.entry_gate(total, f.trigger, f.has_trigger, f.h4, f.reversal, cfg)
        if not direction or spread[i] > r["max_spread_atr"] * f.atr:
            continue
        day = ti.date()
        if r.get("max_signals_per_day") and per_day.get(day, 0) >= r["max_signals_per_day"]:
            continue
        done_today = sum(x["R"] for x in trades if x["exit_time"].date() == day and x["exit_time"] <= ti)
        if done_today <= -r["max_daily_loss_r"]:
            continue
        slip = bt["slippage_atr"] * f.atr
        bid, ask = close[i], close[i] + spread[i]
        if direction == "BUY":
            ask += slip
        else:
            bid -= slip
        st = {"swing_lows": f.swing_lows, "swing_highs": f.swing_highs}
        trade, _ = engine.build_trade(direction, bid, ask, f.atr, st, r, point, digits)
        if not trade:
            continue
        e, sl, tps = trade["entry"], trade["stop_loss"], trade["take_profits"]
        if engine.validate(direction, e, sl, tps, r["min_rr"], 0, spread[i]):
            continue
        path = path_df.iloc[i + 1:i + 1 + bt["max_hold_bars"]]
        if len(path) == 0:
            break
        dsign = 1 if direction == "BUY" else -1
        fx = ml.features(total, f.structure, f.trigger, f.h4, f.reversal, f.atr, e, abs(e - sl), ti.hour, dsign)
        if model and ml.predict(model, fx) < bt["ml"]["min_prob"]:
            continue
        sig = {"direction": direction, "entry": e, "stop_loss": sl, "tp1": tps[0], "tp2": tps[-1]}
        status, res, k = engine.evaluate_path(sig, path, r["tp_rr"])
        risk = abs(e - sl)
        sign = 1 if direction == "BUY" else -1
        if status in ("active", "tp1_hit"):  # non chiuso entro il tempo massimo: uscita a mercato
            px = close[i + k] + (0 if sign > 0 else spread[i + k])
            move = sign * (px - e) / risk
            res = move if status == "active" else 0.5 * r["tp_rr"][0] + 0.5 * move
            status = "time_exit"
        cost = bt["commission_price"] + (slip if status == "stopped" else 0)  # lo stop esce peggio
        trades.append(dict(time=ti, direction=direction, entry=e, stop_loss=sl, tp1=tps[0], tp2=tps[-1],
                           status=status, R=res - cost / risk, exit_time=times[i + k] + STEP, score=round(total), feat=fx))
        busy_until = i + k
        per_day[day] = per_day.get(day, 0) + 1
    return pd.DataFrame(trades)


def stats(tr, years=None):
    if tr is None or len(tr) == 0:
        return {"operazioni": 0}
    R = tr.R.to_numpy()
    eq = np.cumsum(R)
    years = years or max((tr.time.iloc[-1] - tr.time.iloc[0]).days / 365.25, 1 / 12)
    loss = -R[R < 0].sum()
    return {"operazioni": len(R), "win_rate_%": round((R > 0).mean() * 100, 1),
            "profit_factor": round(R[R > 0].sum() / loss, 2) if loss else float("inf"),
            "expectancy_R": round(R.mean(), 3), "totale_R": round(R.sum(), 1),
            "max_drawdown_R": round((np.maximum.accumulate(np.r_[0, eq]) - np.r_[0, eq]).max(), 1),
            "sharpe": round(R.mean() / R.std() * np.sqrt(len(R) / years), 2) if R.std() else 0.0}


BANDS = (10, 35, 50)  # |punteggio| minimo di ogni fascia


def confidence(sim):
    """Fiducia mostrata nei segnali: per fascia di punteggio, % di operazioni chiuse in guadagno (vinte) e
    % che servirebbe per andare in pari con le vincite e le perdite medie osservate (pari).
    sim(soglia) = operazioni simulate da quella soglia in su. Ogni fascia parte dalla propria soglia: dal vivo un
    segnale piu' debole non occupa il posto di uno piu' forte, e in un'unica simulazione falserebbe il conto."""
    out = []
    for lo, hi in zip(BANDS, (*BANDS[1:], 101)):
        tr = sim(lo)
        R = tr.R[tr.score.abs().between(lo, hi, inclusive="left")] if len(tr) else tr
        if len(R) >= 50:  # con meno operazioni la percentuale e' quasi solo caso
            win, loss = R[R > 0].mean(), -R[R <= 0].mean()
            out.append({"da": lo, "n": len(R), "vinte": round(100 * (R > 0).mean()), "pari": round(100 * loss / (win + loss))})
    return out


def with_params(cfg, p):
    c = copy.deepcopy(cfg)
    c["signal_threshold"] = p["signal_threshold"]
    c["weights"]["trigger"] = p["trigger_weight"]
    return c


def train_model(tr, cfg):
    """Filtro ML allenato sulle operazioni di taratura; None se sono troppo poche per fidarsi."""
    if not cfg["backtest"]["ml"]["enabled"] or len(tr) < cfg["backtest"]["ml"]["min_trades"]:
        return None
    return ml.fit(list(tr.feat), (tr.R > 0).astype(int).tolist())


def best_params(m15, feat, cfg, point, digits, start, end):
    bt, best, best_val = cfg["backtest"], None, -np.inf
    for th in bt["grid"]["signal_threshold"]:
        for tw in bt["grid"]["trigger_weight"]:
            p = {"signal_threshold": th, "trigger_weight": tw}
            s = stats(simulate(m15, feat, with_params(cfg, p), point, digits, start, end))
            if s["operazioni"] >= bt["min_train_trades"] and s["expectancy_R"] > best_val:
                best, best_val = p, s["expectancy_R"]
    return best, best_val


def walk_forward(m15, feat, cfg, point, digits, log=print):
    """Taratura su train_months, prova sui test_months successivi, poi si scorre avanti.
    Solo i risultati dei periodi di test (mai visti in taratura) contano come stima realistica.
    Ritorna (operazioni senza filtro ML, operazioni con filtro ML), entrambe fuori campione."""
    bt = cfg["backtest"]
    first = m15.time[feat.index[0]]
    last = m15.time[feat.index[-1]]
    t, out, out_ml = first, [], []
    while True:
        train_end = t + pd.DateOffset(months=bt["train_months"])
        test_end = train_end + pd.DateOffset(months=bt["test_months"])
        if train_end >= last:
            break
        best, best_val = best_params(m15, feat, cfg, point, digits, t, train_end)
        if best is None:
            log(f"  {train_end:%Y-%m-%d}: troppe poche operazioni in taratura, periodo saltato")
        else:
            c = with_params(cfg, best)
            # il modello impara da TUTTO lo storico precedente al test (mai dal test stesso)
            model = train_model(simulate(m15, feat, c, point, digits, None, train_end), cfg)
            tr = simulate(m15, feat, c, point, digits, train_end, test_end)
            tr_ml = simulate(m15, feat, c, point, digits, train_end, test_end, model) if model else tr
            s, s_ml = stats(tr), stats(tr_ml)
            log(f"  test {train_end:%Y-%m-%d} -> {min(test_end, last):%Y-%m-%d}: soglia {best['signal_threshold']}, "
                f"peso trigger {best['trigger_weight']} | {s['operazioni']} op., {s.get('totale_R', 0):+} R | "
                f"con ML {s_ml['operazioni']} op., {s_ml.get('totale_R', 0):+} R (in taratura {best_val:+.3f} R/op.)")
            out.append(tr)
            out_ml.append(tr_ml)
        t += pd.DateOffset(months=bt["test_months"])
    cat = lambda x: pd.concat(x, ignore_index=True) if x else pd.DataFrame()
    return cat(out), cat(out_ml)


def passes(s, crit):
    return (s["operazioni"] >= crit["min_trades"] and s.get("profit_factor", 0) >= crit["min_profit_factor"]
            and s.get("max_drawdown_R", 1e9) <= crit["max_drawdown_r"])


def fmt(s):
    return "  " + "  |  ".join(f"{k} {v}" for k, v in s.items())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="XAUUSD")
    ap.add_argument("--years", type=float, default=3)
    ap.add_argument("--csv")
    ap.add_argument("--online", action="store_true", help="storico reale da Twelve Data (serve TWELVEDATA_API_KEY)")
    ap.add_argument("--point", type=float, default=0.01, help="solo con --csv: passo di prezzo del simbolo")
    ap.add_argument("--digits", type=int, default=2, help="solo con --csv: decimali del prezzo")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--rebuild", action="store_true", help="ricalcola i punteggi anche se in cache")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = settings.load(args.config)
    sym = args.symbol.upper()

    print(f"Carico lo storico M15 di {sym}...")
    import data_mt5
    from dotenv import load_dotenv
    load_dotenv()  # FONTE_DATI e le chiavi stanno nel .env
    if args.online or (not args.csv and data_mt5.online()):  # senza MT5 (Mac) lo storico arriva online
        import data_online
        from dotenv import load_dotenv
        load_dotenv()
        m15 = data_online.fetch(sym, args.years)
        point, digits, spread_price = data_online.specs(sym)
        m15["spread"] = round(spread_price / point)  # spread tipico fisso: la fonte non lo fornisce
        source = "Twelve Data (M15, UTC)"
    elif args.csv:
        m15, point, digits = load_csv(args.csv), args.point, args.digits
        source = f"CSV {args.csv}"
    else:
        m15, point, digits = load_mt5(sym, args.years, cfg)
        source = "MetaTrader 5 (storico del broker)"
    print(f"  {len(m15)} candele dal {m15.time.iloc[0]:%Y-%m-%d} al {m15.time.iloc[-1]:%Y-%m-%d}")

    # i punteggi dipendono solo da prezzi e parametri tecnici: si calcolano una volta e si salvano
    key = (sym, len(m15), str(m15.time.iloc[-1]), repr(cfg["technical"]))
    cache = Path(f"backtest_cache_{sym}.pkl")
    feat = None
    if cache.exists() and not args.rebuild:
        saved_key, saved = pickle.loads(cache.read_bytes())
        feat = saved if saved_key == key else None
    if feat is None:
        print("Calcolo i punteggi candela per candela (qualche minuto, poi resta in cache)...")
        feat = precompute(m15, cfg)
        cache.write_bytes(pickle.dumps((key, feat)))
    if feat.empty:
        raise SystemExit("Storico troppo corto: servono almeno ~210 giorni di trading per la EMA 200 su D1.")

    print("\n1) Parametri attuali di config.yaml su tutto il periodo:")
    full = simulate(m15, feat, cfg, point, digits)
    print(fmt(stats(full)))
    print("\n2) Walk-forward (taratura su un periodo, prova sul successivo):")
    oos, oos_ml = walk_forward(m15, feat, cfg, point, digits)
    s, s_ml = stats(oos), stats(oos_ml)
    print("\nRisultato fuori campione (la stima da guardare):")
    print(fmt(s))
    print("Con il filtro di machine learning:")
    print(fmt(s_ml))
    crit = cfg["backtest"]["success"]
    ml_better = (s_ml["operazioni"] >= crit["min_trades"] and s["operazioni"] > 0
                 and s_ml["expectancy_R"] > s["expectancy_R"] and s_ml["profit_factor"] > s["profit_factor"])
    final = s_ml if ml_better else s
    ok = passes(final, crit)
    print(f"\nCriteri di successo (config.yaml -> backtest.success): {'SUPERATI' if ok else 'NON superati'}"
          f" (servono >= {crit['min_trades']} operazioni, profit factor >= {crit['min_profit_factor']}, "
          f"drawdown <= {crit['max_drawdown_r']} R)")

    # parametri per il sistema live: taratura sul periodo piu' recente, filtro ML solo se ha migliorato il test
    end = m15.time.iloc[-1] + STEP
    best, _ = best_params(m15, feat, cfg, point, digits, end - pd.DateOffset(months=cfg["backtest"]["train_months"]), end)
    out_params = {"simbolo": sym, "creato_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "fonte_dati": source, "periodo": f"{m15.time.iloc[0]:%Y-%m-%d} - {m15.time.iloc[-1]:%Y-%m-%d}",
                  "fuori_campione": s, "fuori_campione_con_ml": s_ml, "criteri_superati": bool(ok), "attivo": bool(ok),
                  "fiducia": confidence(lambda th: simulate(m15, feat, {**cfg, "signal_threshold": th}, point, digits)),
                  **(best or {}), "ml": None}
    if best and ml_better:
        out_params["ml"] = train_model(simulate(m15, feat, with_params(cfg, best), point, digits), cfg)
    ppath = Path("parametri") / f"{sym}.json"
    ml.save(ppath, out_params)
    print(f"Parametri per il sistema live salvati in {ppath} "
          f"({'usati' if ok else 'NON usati: criteri non superati, il sistema resta sui valori di config.yaml'})")
    out = f"backtest_{sym}.csv"
    pd.concat([full.assign(serie="config"), oos.assign(serie="walk_forward"), oos_ml.assign(serie="walk_forward_ml")]
              ).drop(columns="feat", errors="ignore").to_csv(out, index=False)
    print(f"Operazioni salvate in {out}")
    print("Nota: solo analisi tecnica (macro, notizie, COT e calendario non hanno storico). "
          "Slippage e commissioni da config.yaml.")


if __name__ == "__main__":
    main()
