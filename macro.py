"""Moduli macro (sezione 4): FRED, dollaro/DXY, COT CFTC, calendario economico.

Ogni punteggio e' None se il dato non e' disponibile (il modulo esce dalla media).
Convenzione dei punteggi: positivo = dollaro debole = rialzista per l'oro.
Il motore lo moltiplica per il "segno USD" del simbolo (vedi usd_sign).
"""
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

log = logging.getLogger(__name__)
_cache = {}


def cached(key, seconds, fn):
    """Cache in memoria per non rifare le stesse richieste (rate limit dei piani gratuiti)."""
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < seconds:
        return hit[1]
    value = fn()
    _cache[key] = (time.time(), value)
    return value


def usd_sign(symbol):
    """+1 se il simbolo sale quando il dollaro scende (XAUUSD, EURUSD), -1 se USD e' la base (USDJPY)."""
    s = symbol.upper()
    if s.startswith("USD"):
        return -1
    if "USD" in s[3:] or s.startswith(("XAU", "GOLD", "XAG", "SILVER")):
        return 1
    return 0


def is_gold(symbol):
    return symbol.upper().startswith(("XAU", "GOLD"))


def is_silver(symbol):
    return symbol.upper().startswith(("XAG", "SILVER"))


def currencies(symbol):
    s = symbol.upper()
    if is_gold(s) or is_silver(s):
        return {"USD"}
    return {s[:3], s[3:6]}


# ---------------------------------------------------------------- FRED
def fred(series, days=400):
    key = os.getenv("FRED_API_KEY")
    if not key:
        return None

    def fetch():
        start = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
        r = requests.get("https://api.stlouisfed.org/fred/series/observations", timeout=20, params=dict(
            series_id=series, api_key=key, file_type="json", observation_start=start))
        r.raise_for_status()
        obs = r.json()["observations"]
        s = pd.Series({o["date"]: o["value"] for o in obs})
        return pd.to_numeric(s, errors="coerce").dropna()

    return cached(f"fred:{series}", 3600, fetch)


def _change(s, n):
    return float(s.iloc[-1] - s.iloc[-1 - n]) if s is not None and len(s) > n else None


def macro_score():
    """Contesto Fed: rendimento a 2 anni (attese sui tassi) e bilancio Fed (QE/QT)."""
    dgs2, walcl = fred("DGS2"), fred("WALCL")
    if dgs2 is None:
        return None, ["macro: FRED_API_KEY mancante"]
    score, reasons = 0.0, []
    ch2 = _change(dgs2, 20)
    if ch2 is not None:
        score += -60 * np.clip(ch2 / 0.30, -1, 1)
        reasons.append(f"Treasury 2 anni {dgs2.iloc[-1]:.2f}% ({ch2:+.2f} in 20 gg)")
    if walcl is not None and len(walcl) > 13:
        pct = (walcl.iloc[-1] / walcl.iloc[-14] - 1) * 100
        score += 40 * np.clip(pct / 2, -1, 1)
        reasons.append(f"bilancio Fed {pct:+.1f}% in 13 sett. ({'QE' if pct > 0 else 'QT'})")
    return float(np.clip(score, -100, 100)), reasons


# ---------------------------------------------------------------- dollaro
DXY_W = {"EURUSD": -0.576, "USDJPY": 0.136, "GBPUSD": -0.119, "USDCAD": 0.091, "USDSEK": 0.042, "USDCHF": 0.036}


def dxy_from_pairs(prices):
    """Formula ufficiale ICE del Dollar Index (sezione 4.2). prices: {coppia: Series o float}."""
    out = 50.14348112
    for pair, w in DXY_W.items():
        out = out * prices[pair] ** w
    return out


def dollar_yields_score(dxy, gold_close=None):
    """dxy: Series giornaliera del DXY (o None). Usa anche il rendimento reale a 10 anni (DFII10)."""
    score, reasons, parts = 0.0, [], 0
    if dxy is not None and len(dxy) > 5:
        pct = (dxy.iloc[-1] / dxy.iloc[-6] - 1) * 100
        score += -50 * np.clip(pct / 1.0, -1, 1)
        reasons.append(f"DXY {dxy.iloc[-1]:.2f} ({pct:+.2f}% in 5 gg)")
        parts += 1
        if gold_close is not None:
            r = pd.concat([dxy.pct_change(), gold_close.pct_change()], axis=1, join="inner").dropna()
            if len(r) >= 60:
                reasons.append(f"correlazione DXY-oro 20/60 gg: {r.iloc[-20:].corr().iloc[0, 1]:+.2f}/"
                               f"{r.iloc[-60:].corr().iloc[0, 1]:+.2f}")
    real = fred("DFII10")
    if real is not None and len(real) > 5:
        ch = _change(real, 5)
        score += -50 * np.clip(ch / 0.15, -1, 1)
        reasons.append(f"tasso reale 10 anni {real.iloc[-1]:.2f}% ({ch:+.2f} in 5 gg)")
        parts += 1
    if not parts:
        return None, ["dollaro/rendimenti: dati non disponibili"]
    return float(np.clip(score, -100, 100)), reasons


# ---------------------------------------------------------------- COT
def cot_net(code):
    """Managed Money netto sui futures COMEX (088691 oro, 084691 argento), API pubblica CFTC, ultimi 3 anni."""
    def fetch():
        r = requests.get("https://publicreporting.cftc.gov/resource/72hh-3qpy.json", timeout=30, params={
            "cftc_contract_market_code": code, "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 160})
        r.raise_for_status()
        df = pd.DataFrame(r.json())
        df["date"] = pd.to_datetime(df.report_date_as_yyyy_mm_dd)
        df["net"] = df.m_money_positions_long_all.astype(float) - df.m_money_positions_short_all.astype(float)
        return df.sort_values("date").set_index("date").net

    return cached(f"cot:{code}", 6 * 3600, fetch)


def cot_score(symbol):
    """Contesto di fondo, non trigger: variazione del netto speculativo in 4 settimane + estremi."""
    if not (is_gold(symbol) or is_silver(symbol)):
        return None, []
    try:
        net = cot_net("088691" if is_gold(symbol) else "084691")
    except Exception as e:
        log.warning("COT non disponibile: %s", e)
        return None, ["COT: non disponibile"]
    ch = net.diff(4).dropna()
    score = 50 * np.clip(ch.iloc[-1] / (ch.std() or 1), -1, 1)
    pct = (net < net.iloc[-1]).mean() * 100
    if pct > 90:
        score -= 20  # posizionamento affollato: rischio di liquidazione
    elif pct < 10:
        score += 20
    reasons = [f"COT Managed Money netto {net.iloc[-1]:,.0f} ({ch.iloc[-1]:+,.0f} in 4 sett., percentile {pct:.0f})"]
    return float(np.clip(score, -100, 100)), reasons


# ---------------------------------------------------------------- calendario
def calendar():
    """Calendario della settimana dal feed JSON pubblico di Forex Factory. Orari convertiti in UTC."""
    def fetch():
        # il feed limita le richieste (HTTP 429): copia su disco come riserva
        disk = Path("calendario_cache.json")
        try:
            r = requests.get("https://nfs.faireconomy.media/ff_calendar_thisweek.json", timeout=20,
                             headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            ev = r.json()
            disk.write_text(json.dumps(ev), encoding="utf-8")
        except requests.RequestException:
            if not disk.exists() or time.time() - disk.stat().st_mtime > 3 * 86400:
                raise
            ev = json.loads(disk.read_text(encoding="utf-8"))
        for e in ev:
            e["time_utc"] = datetime.fromisoformat(e["date"]).astimezone(timezone.utc)
        return ev

    return cached("calendar", 3600, fetch)


def calendar_block(symbol, now, before_min, after_min):
    """Restituisce l'evento ad alto impatto che blocca i segnali, oppure None.
    Se il calendario non e' raggiungibile blocca per prudenza."""
    try:
        events = calendar()
    except Exception as e:
        log.warning("Calendario non disponibile: %s", e)
        return "calendario non disponibile"
    cur = currencies(symbol)
    for e in events:
        if e["impact"] == "High" and e["country"] in cur:
            if e["time_utc"] - timedelta(minutes=before_min) <= now <= e["time_utc"] + timedelta(minutes=after_min):
                return f"{e['country']} {e['title']} alle {e['time_utc']:%H:%M} UTC"
    return None


def upcoming_events(symbol, now, hours=24):
    try:
        events = calendar()
    except Exception:
        return []
    cur = currencies(symbol)
    return [e for e in events if e["impact"] == "High" and e["country"] in cur
            and now <= e["time_utc"] <= now + timedelta(hours=hours)]
