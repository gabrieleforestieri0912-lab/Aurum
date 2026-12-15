"""Collegamento a MetaTrader 5: candele in UTC, tick, dati del simbolo (sezioni 3 e 5.0).

Su Windows legge il terminale MetaTrader 5 installato e collegato al conto. Dove la libreria MetaTrader5
non esiste (Mac, Linux), o con FONTE_DATI=online nel .env, le stesse funzioni usano i prezzi di
Twelve Data (data_online.py): il resto del programma non cambia.
"""
import os
import time
from datetime import datetime, timezone

import pandas as pd

import data_online

try:
    import MetaTrader5 as mt5
except ImportError:  # permette di importare il modulo (e fare i test) anche senza MT5
    mt5 = None

TF = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440, "W1": 10080}
_offset_sec = None


def online():
    """True se i prezzi arrivano da Twelve Data invece che da MetaTrader 5."""
    return mt5 is None or os.getenv("FONTE_DATI", "").lower() == "online"


def source_name():
    return "Prezzi collegati da Twelve Data" if online() else "MetaTrader 5 collegato"


def connect():
    if online():
        if not os.getenv("TWELVEDATA_API_KEY"):
            raise RuntimeError("Su Mac, o senza MetaTrader 5, i prezzi arrivano da Twelve Data: manca TWELVEDATA_API_KEY "
                               "nel file .env (chiave gratuita su twelvedata.com). MetaTrader 5 qui non serve.")
        data_online.live_candles("XAUUSD", "D1", 400)  # prova la chiave subito; le candele restano in memoria
        return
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
    if online():
        return 0  # Twelve Data e' gia' in UTC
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
    if online():
        return data_online.live_candles(symbol, tf, bars)
    rates = mt5.copy_rates_from_pos(symbol, _mt5_tf(tf), 1, bars)
    if rates is None or len(rates) == 0:
        raise RuntimeError(f"Nessuna candela {tf} per {symbol}: {mt5.last_error()}")
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df.time - offset_sec, unit="s", utc=True)
    return df[["time", "open", "high", "low", "close", "tick_volume", "spread"]]


def candles_since(symbol, tf, start_utc, offset_sec):
    if online():
        return data_online.live_candles_since(symbol, start_utc)
    start = datetime.fromtimestamp(start_utc.timestamp() + offset_sec, tz=timezone.utc)
    end = datetime.fromtimestamp(time.time() + offset_sec + 60, tz=timezone.utc)
    rates = mt5.copy_rates_range(symbol, _mt5_tf(tf), start, end)
    if rates is None or len(rates) == 0:
        return pd.DataFrame(columns=["time", "high", "low", "close"])
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df.time - offset_sec, unit="s", utc=True)
    return df


def tick(symbol):
    if online():
        return data_online.live_tick(symbol)
    t = mt5.symbol_info_tick(symbol)
    if t is None:
        raise RuntimeError(f"Nessun prezzo per {symbol}: il simbolo e' visibile nel Market Watch?")
    return t


def symbol_info(symbol):
    if online():
        return data_online.live_symbol_info(symbol)
    if not mt5.symbol_select(symbol, True):
        raise RuntimeError(f"Simbolo {symbol} non trovato sul broker: controlla il nome in config.yaml")
    return mt5.symbol_info(symbol)


def equity():
    if online():
        return data_online.live_equity()
    a = mt5.account_info()
    return a.equity if a else None
