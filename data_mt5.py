"""Collegamento a MetaTrader 5: candele in UTC, tick, dati del simbolo (sezioni 3 e 5.0).

Funziona solo su Windows con il terminale MetaTrader 5 installato e collegato al conto.
"""
import os
import time
from datetime import datetime, timezone

import pandas as pd

try:
    import MetaTrader5 as mt5
except ImportError:  # permette di importare il modulo (e fare i test) anche senza MT5
    mt5 = None

TF = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440, "W1": 10080}
_offset_sec = None


def connect():
    if mt5 is None:
        raise RuntimeError("Libreria MetaTrader5 non installata: pip install MetaTrader5")
    kw = {}
    if os.getenv("MT5_LOGIN"):
        kw = dict(login=int(os.environ["MT5_LOGIN"]), password=os.getenv("MT5_PASSWORD", ""),
                  server=os.getenv("MT5_SERVER", ""))
    if not mt5.initialize(**kw):
        raise RuntimeError(f"MetaTrader 5 non raggiungibile: {mt5.last_error()}. "
                           "Apri il terminale MT5 e fai login al conto.")


def _mt5_tf(name):
    return getattr(mt5, f"TIMEFRAME_{name}")


def server_offset(cfg_value, symbol):
    """Scarto in secondi tra l'ora del server del broker e UTC.
    shortcut: "auto" lo stima dall'ultimo tick, quindi serve un mercato aperto; a mercato chiuso
    usa l'ultimo valore stimato o metti il numero di ore in config.yaml."""
    global _offset_sec
    if cfg_value != "auto":
        return int(float(cfg_value) * 3600)
    tick = mt5.symbol_info_tick(symbol)
    if tick:
        diff = tick.time - time.time()
        guess = round(diff / 1800) * 1800
        if abs(diff - guess) < 120:  # tick fresco: la stima e' affidabile
            _offset_sec = guess
    if _offset_sec is None:
        raise RuntimeError("Impossibile stimare il fuso del broker (mercato chiuso?): "
                           "imposta broker_utc_offset_hours in config.yaml")
    return _offset_sec


def candles(symbol, tf, bars, offset_sec):
    """Ultime `bars` candele CHIUSE (si salta quella in formazione, pos=0), con time in UTC."""
    rates = mt5.copy_rates_from_pos(symbol, _mt5_tf(tf), 1, bars)
    if rates is None or len(rates) == 0:
        raise RuntimeError(f"Nessuna candela {tf} per {symbol}: {mt5.last_error()}")
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df.time - offset_sec, unit="s", utc=True)
    return df[["time", "open", "high", "low", "close", "tick_volume", "spread"]]


def candles_since(symbol, tf, start_utc, offset_sec):
    start = datetime.fromtimestamp(start_utc.timestamp() + offset_sec, tz=timezone.utc)
    end = datetime.fromtimestamp(time.time() + offset_sec + 60, tz=timezone.utc)
    rates = mt5.copy_rates_range(symbol, _mt5_tf(tf), start, end)
    if rates is None or len(rates) == 0:
        return pd.DataFrame(columns=["time", "high", "low", "close"])
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df.time - offset_sec, unit="s", utc=True)
    return df


def tick(symbol):
    t = mt5.symbol_info_tick(symbol)
    if t is None:
        raise RuntimeError(f"Nessun prezzo per {symbol}: il simbolo e' visibile nel Market Watch?")
    return t


def symbol_info(symbol):
    if not mt5.symbol_select(symbol, True):
        raise RuntimeError(f"Simbolo {symbol} non trovato sul broker: controlla il nome in config.yaml")
    return mt5.symbol_info(symbol)


def equity():
    a = mt5.account_info()
    return a.equity if a else None
