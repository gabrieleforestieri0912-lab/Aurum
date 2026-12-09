"""Storico reale da Twelve Data (fonte indicata nella specifica, sezione 3), per backtest e taratura
senza MetaTrader 5. Serve una chiave gratuita: https://twelvedata.com/pricing -> TWELVEDATA_API_KEY in .env

Il piano gratuito permette 8 richieste al minuto da 5000 candele: 3 anni di M15 = circa 15 richieste.
Lo storico scaricato resta in dati/<simbolo>_M15.csv e non si riscarica.
"""
import os
import time
from pathlib import Path

import pandas as pd
import requests

# passo di prezzo, decimali e spread tipico in prezzo di un conto standard (MT5 li darebbe dal broker)
# shortcut: spread fisso, la fonte non lo fornisce; con MT5 si usa quello reale candela per candela
SPECS = {"XAU": (0.01, 2, 0.30), "XAG": (0.001, 3, 0.03), "JPY": (0.001, 3, 0.012)}


def specs(symbol):
    s = symbol.upper()
    return SPECS.get(s[:3]) or SPECS.get(s[3:6]) or (0.00001, 5, 0.00012)


def td_symbol(symbol):
    s = symbol.upper().replace("GOLD", "XAUUSD")
    return f"{s[:3]}/{s[3:6]}"


def fetch(symbol, years, key=None, folder="dati", log=print):
    key = key or os.getenv("TWELVEDATA_API_KEY")
    path = Path(folder) / f"{symbol.upper()}_M15.csv"
    start = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=int(365 * years))
    if path.exists():
        df = pd.read_csv(path, parse_dates=["time"])
        if df.time.min() <= start + pd.Timedelta(days=7) and pd.Timestamp.now(tz="UTC") - df.time.max() < pd.Timedelta(days=3):
            return df
    if not key:
        raise SystemExit("Manca TWELVEDATA_API_KEY nel file .env (chiave gratuita: https://twelvedata.com/pricing)")
    parts, end = [], None
    while True:
        params = dict(symbol=td_symbol(symbol), interval="15min", outputsize=5000, timezone="UTC",
                      order="desc", apikey=key, **({"end_date": end} if end else {}))
        r = requests.get("https://api.twelvedata.com/time_series", params=params, timeout=60)
        r.raise_for_status()
        js = r.json()
        if js.get("status") != "ok":
            if js.get("code") == 429:  # limite al minuto del piano gratuito: si aspetta e si riprova
                time.sleep(60)
                continue
            if parts and "No data" in js.get("message", ""):
                break
            raise SystemExit(f"Twelve Data: {js.get('message')}")
        d = pd.DataFrame(js["values"])
        d["time"] = pd.to_datetime(d.datetime, utc=True)
        parts.append(d)
        oldest = d.time.min()
        log(f"  scaricate {sum(len(p) for p in parts)} candele, fino al {oldest:%Y-%m-%d}")
        if oldest <= start or len(d) < 5000:
            break
        end = (oldest - pd.Timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(8)  # 8 richieste al minuto
    df = pd.concat(parts).drop_duplicates("time").sort_values("time")
    df = df[(df.time >= start) & (df.time + pd.Timedelta(minutes=15) <= pd.Timestamp.now(tz="UTC"))]  # solo chiuse
    for c in ("open", "high", "low", "close"):
        df[c] = df[c].astype(float)
    df["tick_volume"] = 0  # Twelve Data non da' volumi sul Forex: il punteggio non li usa
    df = df[["time", "open", "high", "low", "close", "tick_volume"]].reset_index(drop=True)
    path.parent.mkdir(exist_ok=True)
    df.to_csv(path, index=False)
    return df
