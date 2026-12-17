"""Collegamento a MetaTrader 5: candele in UTC, tick, dati del simbolo (sezioni 3 e 5.0).

Su Windows legge il terminale MetaTrader 5 installato e collegato al conto. Dove la libreria MetaTrader5
non esiste (Mac, Linux), o con FONTE_DATI=online nel .env, le stesse funzioni usano i prezzi di
Twelve Data (data_online.py): il resto del programma non cambia.
"""
import logging
import os
import re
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
METALS = {"XAUUSD": ("GOLD", 1000), "XAGUSD": ("SILVER", 10)}  # altro nome usato dai broker, prezzo minimo credibile
_names = {}  # nome usato in config.yaml -> nome del broker
log = logging.getLogger(__name__)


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
    _names.clear()  # il conto, e quindi il broker, puo' essere cambiato
    kw = {}
    if os.getenv("MT5_LOGIN"):
        kw = dict(login=int(os.environ["MT5_LOGIN"]), password=os.getenv("MT5_PASSWORD", ""),
                  server=os.getenv("MT5_SERVER", ""))
    if not mt5.initialize(**kw):
        raise RuntimeError(f"MetaTrader 5 non raggiungibile: {mt5.last_error()}. "
                           "Apri il terminale MT5 e fai login al conto.")


def broker_name(symbol):
    """Nome del simbolo sul broker, che puo' aggiungere un suffisso (XAUUSDm, EURUSD.r) o chiamare l'oro
    GOLD e l'argento SILVER. Vince il nome esatto, poi quello gia' visibile nel Market Watch, poi il piu' corto. None se manca."""
    if symbol in _names:
        return _names[symbol]
    name = symbol if mt5.symbol_info(symbol) else None
    if not name:
        order = lambda s: (not s.visible, len(s.name))
        found = sorted(mt5.symbols_get(group=f"*{symbol}*") or [], key=order)
        metal = METALS.get(symbol.upper())
        if not found and metal:
            found = sorted((s for s in mt5.symbols_get(group=f"*{metal[0]}*") or [] if _is_spot(s, *metal)), key=order)
        name = found[0].name if found else None
        if name:
            log.info("%s sul tuo broker si chiama %s", symbol, name)
    if name:
        _names[symbol] = name
    return name


def _is_spot(s, word, min_price):
    """GOLD, GOLDm, GOLD.r... in dollari, ma non azioni come GOLDMAN o il vecchio titolo Barrick (GOLD, poche decine di $)."""
    if not re.match(rf"\W*{word}(?![A-Z])", s.name) or s.currency_profit != "USD" or not mt5.symbol_select(s.name, True):
        return False
    d1 = mt5.copy_rates_from_pos(s.name, mt5.TIMEFRAME_D1, 0, 1)
    return d1 is not None and len(d1) > 0 and d1[0]["close"] > min_price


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
    tick = mt5.symbol_info_tick(broker_name(symbol) or symbol)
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
    rates = mt5.copy_rates_from_pos(broker_name(symbol) or symbol, _mt5_tf(tf), 1, bars)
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
    rates = mt5.copy_rates_range(broker_name(symbol) or symbol, _mt5_tf(tf), start, end)
    if rates is None or len(rates) == 0:
        return pd.DataFrame(columns=["time", "high", "low", "close"])
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df.time - offset_sec, unit="s", utc=True)
    return df


def tick(symbol):
    if online():
        return data_online.live_tick(symbol)
    t = mt5.symbol_info_tick(broker_name(symbol) or symbol)
    if t is None:
        raise RuntimeError(f"Nessun prezzo per {symbol}: il simbolo e' visibile nel Market Watch?")
    return t


def symbol_info(symbol):
    if online():
        return data_online.live_symbol_info(symbol)
    name = broker_name(symbol)
    if not name or not mt5.symbol_select(name, True):
        raise RuntimeError(f"Simbolo {symbol} non trovato sul broker: scrivi il nome che usa MetaTrader 5 in config.local.yaml")
    return mt5.symbol_info(name)


def equity():
    if online():
        return data_online.live_equity()
    a = mt5.account_info()
    return a.equity if a else None


def account():
    """Il conto su cui sono calcolati i lotti, in una riga: chi usa Aurum controlla che sia quello su cui opera.
    Del numero di conto solo le ultime 3 cifre, che bastano per riconoscerlo. None se non si conosce."""
    money = lambda v: f"{v:,.0f}".replace(",", ".")
    if online():
        v = data_online.live_equity()
        return f"capitale di {money(v)} USD scritto in CAPITALE_CONTO" if v else None
    a = mt5.account_info()
    if not a:
        return None
    kind = "demo " if a.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else ""
    return f"conto {kind}...{str(a.login)[-3:]} ({a.server}), capitale {money(a.equity)} {a.currency}"
