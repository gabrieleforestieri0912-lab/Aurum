"""Analisi tecnica (sezione 5): indicatori, struttura di mercato, liquidita', livelli e punteggi.

Tutte le funzioni lavorano su DataFrame di candele CHIUSE con colonne
time (UTC), open, high, low, close, tick_volume. Nessuna usa dati futuri (look-ahead).
"""
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

NY = ZoneInfo("America/New_York")
TOKYO = ZoneInfo("Asia/Tokyo")


# ---------------------------------------------------------------- indicatori
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / down.replace(0, np.nan))


def macd(close, fast=12, slow=26, sig=9):
    line = ema(close, fast) - ema(close, slow)
    signal = ema(line, sig)
    return line, signal, line - signal


def atr(df, n=14):
    prev = df.close.shift()
    tr = pd.concat([df.high - df.low, (df.high - prev).abs(), (df.low - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()  # Wilder, come su MT5/TradingView


def bollinger(close, n=20, k=2):
    mid = close.rolling(n).mean()
    sd = close.rolling(n).std(ddof=0)
    return mid - k * sd, mid, mid + k * sd


def trading_day(times):
    """Giorno di trading: cambia alle 17:00 di New York (sezione 5.0)."""
    return (times.dt.tz_convert(NY) + pd.Timedelta(hours=7)).dt.date


def vwap_daily(df):
    tp = (df.high + df.low + df.close) / 3
    day = trading_day(df.time)
    vol = df.tick_volume.astype(float)  # tick volume: approssimazione su conti CFD
    return (tp * vol).groupby(day).cumsum() / vol.groupby(day).cumsum()


def pivots(h, l, c):
    p = (h + l + c) / 3
    return {"P": p, "R1": 2 * p - l, "S1": 2 * p - h, "R2": p + (h - l), "S2": p - (h - l)}


# ---------------------------------------------------------------- struttura
def swings(df, n=2):
    """Swing high/low: estremo piu' alto/basso delle n candele prima e dopo.
    Restituisce liste di (indice, prezzo); uno swing all'indice i e' noto solo dalla candela i+n."""
    h, l = df.high.to_numpy(), df.low.to_numpy()
    sh, sl = [], []
    for i in range(n, len(df) - n):
        if h[i] > h[i - n:i].max() and h[i] > h[i + 1:i + n + 1].max():
            sh.append((i, h[i]))
        if l[i] < l[i - n:i].min() and l[i] < l[i + 1:i + n + 1].min():
            sl.append((i, l[i]))
    return sh, sl


def structure(df, n=2):
    """Scorre le candele in ordine e rileva BOS/CHOCH sulla chiusura (non sull'ombra).
    trend: +1 rialzista, -1 ribassista, 0 laterale/indefinito."""
    sh, sl = swings(df, n)
    sh_at = {i + n: (i, p) for i, p in sh}  # confermato alla candela i+n
    sl_at = {i + n: (i, p) for i, p in sl}
    close = df.close.to_numpy()
    trend, last_h, last_l, h_broken, l_broken = 0, None, None, True, True
    events = []  # (indice, "BOS"/"CHOCH", direzione, livello)
    for t in range(len(df)):
        if t in sh_at:
            last_h, h_broken = sh_at[t], False
        if t in sl_at:
            last_l, l_broken = sl_at[t], False
        if last_h and not h_broken and close[t] > last_h[1]:
            events.append((t, "CHOCH" if trend == -1 else "BOS", 1, last_h[1]))
            trend, h_broken = 1, True
        if last_l and not l_broken and close[t] < last_l[1]:
            events.append((t, "CHOCH" if trend == 1 else "BOS", -1, last_l[1]))
            trend, l_broken = -1, True
    labels = []  # HH/LH e HL/LL degli ultimi swing, per la motivazione
    if len(sh) >= 2:
        labels.append("HH" if sh[-1][1] > sh[-2][1] else "LH")
    if len(sl) >= 2:
        labels.append("HL" if sl[-1][1] > sl[-2][1] else "LL")
    return {"trend": trend, "events": events, "swing_highs": sh, "swing_lows": sl, "labels": labels}


def fair_value_gaps(df, lookback=30):
    """FVG non ancora riempiti nelle ultime `lookback` candele: (indice, direzione, basso, alto)."""
    out = []
    h, l = df.high.to_numpy(), df.low.to_numpy()
    start = max(2, len(df) - lookback)
    for i in range(start, len(df)):
        if h[i - 2] < l[i]:  # rialzista: buco tra high candela 1 e low candela 3
            lo, hi, d = h[i - 2], l[i], 1
        elif l[i - 2] > h[i]:
            lo, hi, d = h[i], l[i - 2], -1
        else:
            continue
        after = slice(i + 1, len(df))
        filled = (l[after] <= lo).any() if d == 1 else (h[after] >= hi).any()
        if not filled:
            out.append((i, d, lo, hi))
    return out


def sweeps(df, levels, k=3, lookback=6):
    """Liquidity sweep: l'ombra supera il livello e una chiusura entro k candele rientra.
    Direzione +1 = presa la liquidita' sotto un minimo (rialzista), -1 = sopra un massimo."""
    out = []
    h, l, c = df.high.to_numpy(), df.low.to_numpy(), df.close.to_numpy()
    for j in range(max(1, len(df) - lookback), len(df)):
        for name, price, side in levels:  # side: "high" o "low"
            if side == "high" and c[j - 1] < price < h[j] and (c[j:j + k] < price).any():
                out.append((j, -1, name, price))
            if side == "low" and c[j - 1] > price > l[j] and (c[j:j + k] > price).any():
                out.append((j, 1, name, price))
    return out


def key_levels(h1):
    """Previous Day/Week High/Low, apertura giornaliera e settimanale, Asian High/Low, pivot."""
    d = h1.assign(day=trading_day(h1.time))
    days = d.groupby("day").agg(high=("high", "max"), low=("low", "min"), open=("open", "first"), close=("close", "last"))
    lv = {}
    if len(days) >= 2:
        prev = days.iloc[-2]
        lv.update(PDH=prev.high, PDL=prev.low, daily_open=days.iloc[-1].open)
        lv.update({f"pivot_{k}": v for k, v in pivots(prev.high, prev.low, prev.close).items()})
    week = pd.to_datetime(pd.Series(days.index)).dt.to_period("W-SUN").astype(str).to_numpy()
    weeks = days.groupby(week).agg(high=("high", "max"), low=("low", "min"), open=("open", "first"))
    if len(weeks) >= 2:
        lv.update(PWH=weeks.iloc[-2].high, PWL=weeks.iloc[-2].low, weekly_open=weeks.iloc[-1].open)
    local = d.time.dt.tz_convert(TOKYO)
    in_asia = local.dt.hour.between(9, 16)
    if in_asia.any():  # ultima sessione asiatica (anche in corso)
        last = local[in_asia].dt.date.iloc[-1]
        asia = d[in_asia & (local.dt.date == last)]
        lv.update(asian_high=asia.high.max(), asian_low=asia.low.min())
    return lv


# ---------------------------------------------------------------- punteggi
def tf_score(df, cfg):
    """Punteggio direzionale di un timeframe, da -100 a +100, con i motivi."""
    c = df.close
    st = structure(df, cfg["swing_n"])
    e = {n: ema(c, n).iloc[-1] for n in cfg["ema"]}
    e_fast, e_mid, e_slow = e[cfg["ema"][0]], e[cfg["ema"][1]], e[cfg["ema"][-1]]
    align = (np.sign(e_fast - e_mid) + np.sign(e_mid - e_slow)) / 2
    hist = macd(c, *cfg["macd"])[2].iloc[-1]
    r = rsi(c, cfg["rsi"]).iloc[-1]
    score = (40 * st["trend"] + 20 * align + 15 * np.sign(hist)
             + 15 * np.clip((r - 50) / 20, -1, 1) + 10 * (1 if c.iloc[-1] > e_slow else -1))
    trend_txt = {1: "rialzista", -1: "ribassista", 0: "laterale"}[st["trend"]]
    reasons = [f"struttura {trend_txt} ({'/'.join(st['labels']) or 'n.d.'})", f"RSI {r:.0f}"]
    return float(np.clip(score, -100, 100)), reasons, st


def trigger_score(df, levels, cfg):
    """Trigger di entrata sul timeframe basso: BOS/CHOCH, sweep e FVG recenti."""
    look = cfg["trigger_lookback"]
    st = structure(df, cfg["swing_n"])
    recent_from = len(df) - look
    lv = [(n, p, "high") for n, p in levels.items() if n in ("PDH", "PWH", "asian_high")]
    lv += [(n, p, "low") for n, p in levels.items() if n in ("PDL", "PWL", "asian_low")]
    lv += [("swing high", p, "high") for _, p in st["swing_highs"][-3:]]
    lv += [("swing low", p, "low") for _, p in st["swing_lows"][-3:]]
    sw = sweeps(df, lv, cfg["sweep_k"], look)
    fvg = fair_value_gaps(df, look * 3)
    score, reasons, reversal = 0.0, [], 0
    ev = [e for e in st["events"] if e[0] >= recent_from]
    if ev:
        t, kind, d, lvl = ev[-1]
        score += 60 * d
        reasons.append(f"{kind} {'rialzista' if d > 0 else 'ribassista'} a {lvl:.2f}")
        if kind == "CHOCH" and any(s[1] == d and s[0] <= t for s in sw):
            reversal = d  # CHOCH dopo uno sweep: inversione ammessa anche contro H4
    if sw:
        j, d, name, p = sw[-1]
        score += 40 * d
        reasons.append(f"sweep {name} {p:.2f}")
    if fvg:
        score += 10 * sum(f[1] for f in fvg[-2:])
    return float(np.clip(score, -100, 100)), reasons, reversal, st
