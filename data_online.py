"""Storico reale da Twelve Data (fonte indicata nella specifica, sezione 3), per backtest e taratura
senza MetaTrader 5. Serve una chiave gratuita: https://twelvedata.com/pricing -> TWELVEDATA_API_KEY in .env

Il piano gratuito permette 8 richieste al minuto da 5000 candele: 3 anni di M15 = circa 15 richieste.
Lo storico scaricato resta in dati/<simbolo>_M15.csv e non si riscarica.
"""
import logging
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import requests

log = logging.getLogger(__name__)
# passo di prezzo, decimali e spread tipico in prezzo di un conto standard (MT5 li darebbe dal broker)
# shortcut: spread fisso, la fonte non lo fornisce; con MT5 si usa quello reale candela per candela
SPECS = {"XAU": (0.01, 2, 0.30), "XAG": (0.001, 3, 0.03), "JPY": (0.001, 3, 0.012)}


def specs(symbol):
    s = symbol.upper()
    return SPECS.get(s[:3]) or SPECS.get(s[3:6]) or (0.00001, 5, 0.00012)


def td_symbol(symbol):
    s = symbol.upper().replace("GOLD", "XAUUSD")
    return f"{s[:3]}/{s[3:6]}"


def _auth(key):
    return {"Authorization": f"apikey {key}"}  # non nell'indirizzo: finirebbe negli errori e nel registro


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
                      order="desc", **({"end_date": end} if end else {}))
        r = requests.get("https://api.twelvedata.com/time_series", params=params, headers=_auth(key), timeout=60)
        js = r.json()  # gli errori (chiave, quota) sono nel JSON anche con HTTP 401 e 429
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


# ---------------------------------------------------------------- prezzi dal vivo (Mac, o FONTE_DATI=online)
# Stesse funzioni di data_mt5, con i dati di Twelve Data. Il piano gratuito permette 8 richieste al minuto
# e 800 al giorno: ogni timeframe si riscarica solo quando si e' chiusa una nuova candela (circa 127
# richieste al giorno per simbolo) e prezzo attuale e segnali aperti usano le M15 gia' scaricate.
TD_TF = {"M15": ("15min", pd.Timedelta(minutes=15)), "H1": ("1h", pd.Timedelta(hours=1)),
         "H4": ("4h", pd.Timedelta(hours=4)), "D1": ("1day", pd.Timedelta(days=1))}
CONTRACT = {"XAU": 100, "XAG": 5000}  # unita' per lotto; Forex 100.000
_live = {}       # (simbolo, timeframe) -> candele chiuse
_fetched = {}    # (simbolo, timeframe) -> ora dell'ultimo download
_requests = []   # orari delle ultime richieste, per restare sotto le 8 al minuto


_missing = {}    # simbolo -> motivo: fuori dal piano di Twelve Data, inutile richiederlo (consuma quota)


class NotInPlan(RuntimeError):
    """Simbolo che il piano di Twelve Data in uso non comprende (l'argento in quello gratuito)."""


def _now():
    return pd.Timestamp.now(tz="UTC")


def _get(params):
    """Una richiesta a Twelve Data rispettando il limite al minuto del piano gratuito."""
    for attempt in range(2):
        recent = [t for t in _requests if time.time() - t < 60]
        if len(recent) >= 8:
            time.sleep(60 - (time.time() - recent[0]) + 1)
        _requests[:] = recent + [time.time()]
        try:
            r = requests.get("https://api.twelvedata.com/time_series", timeout=30,
                             params={**params, "timezone": "UTC", "order": "asc"},
                             headers=_auth(os.getenv("TWELVEDATA_API_KEY", "").strip()))
        except requests.ConnectionError:
            if attempt:
                raise
            time.sleep(15)  # connessione chiusa dal server (capita dopo il limite al minuto): si riprova una volta
            continue
        try:  # gli errori (chiave, quota) sono nel JSON anche con HTTP 401 e 429
            js = r.json()
        except ValueError:
            raise RuntimeError("Twelve Data non risponde correttamente: Aurum riprova da solo") from None
        if js.get("status") == "ok":
            return js
        if js.get("code") == 401:
            raise RuntimeError("TWELVEDATA_API_KEY non valida: ricopiala nel file .env da twelvedata.com "
                               "(senza spazi ne' virgolette) e salva. Aurum la rilegge da solo.")
        if js.get("code") == 429 and "for the day" in js.get("message", ""):
            raise RuntimeError("Quota gratuita di Twelve Data finita per oggi: i prezzi tornano dopo le 00:00 UTC")
        if js.get("code") in (403, 404) and "plan" in js.get("message", ""):
            raise NotInPlan(f"{params['symbol']} non e' compreso nel tuo piano di Twelve Data: "
                            "Aurum lo segue solo con MetaTrader 5")
        if js.get("code") != 429 or attempt:
            raise RuntimeError(f"Twelve Data: {js.get('message')}")
        time.sleep(60)  # limite raggiunto: si aspetta un minuto e si riprova una volta


def live_candles(symbol, tf, bars):
    """Ultime `bars` candele CHIUSE in UTC; si riscaricano solo dopo la chiusura di una nuova candela."""
    if tf not in TD_TF:
        tf = "M15"  # shortcut: i segnali aperti si seguono su M15 (come nel backtest), non su M1
    interval, step = TD_TF[tf]
    now = _now()
    key = (symbol, tf)
    df = _live.get(key)
    if df is None:
        due = True
    else:
        expected = df.time.iloc[-1] + 2 * step  # chiusura della prossima candela
        # appena chiude si scarica; se dopo la chiusura si era gia' scaricato senza trovarla (mercato
        # chiuso nel fine settimana) si riprova al massimo una volta per periodo, max 1 ora, per la quota
        retry = now - _fetched[key] >= min(step, pd.Timedelta(hours=1))
        due = (expected <= now and (_fetched[key] < expected or retry)) or (len(df) < bars and retry)
    if due:
        if symbol in _missing:
            raise NotInPlan(_missing[symbol])
        try:
            js = _get({"symbol": td_symbol(symbol), "interval": interval, "outputsize": min(bars + 1, 5000)})
        except NotInPlan as e:
            _missing[symbol] = str(e)
            log.warning("%s", e)  # una volta per avvio: diventa un avviso nella pagina
            raise
        d = pd.DataFrame(js["values"])
        d["time"] = pd.to_datetime(d.datetime, utc=True)
        point, digits, spread_price = specs(symbol)
        for c in ("open", "high", "low", "close"):
            d[c] = d[c].astype(float).round(digits)  # Twelve Data da' piu' decimali del broker
        d["tick_volume"], d["spread"] = 0, round(spread_price / point)
        df = d[d.time + step <= now][["time", "open", "high", "low", "close", "tick_volume", "spread"]]
        _live[key], _fetched[key] = df.reset_index(drop=True), now
    return _live[key].iloc[-bars:].reset_index(drop=True)


def live_candles_since(symbol, start_utc):
    df = live_candles(symbol, "M15", 400)
    return df[df.time >= pd.Timestamp(start_utc).floor("15min")].reset_index(drop=True)


def live_tick(symbol):
    """Prezzo = chiusura dell'ultima M15. shortcut: fino a 15 minuti di ritardo, ma i segnali nascono
    comunque alla chiusura della M15; con MT5 il prezzo e' quello dal vivo del broker."""
    last = live_candles(symbol, "M15", 400).iloc[-1]
    _, digits, spread_price = specs(symbol)
    return SimpleNamespace(bid=float(last.close), ask=round(float(last.close) + spread_price, digits),
                           time=last.time.timestamp())


def live_symbol_info(symbol):
    s = symbol.upper()
    point, digits, _ = specs(s)
    size = CONTRACT.get(s[:3], 100_000)
    if s[3:6] == "USD" or s[:3] in CONTRACT:  # quotato in dollari: un tick vale sempre uguale
        tick_value = size * point
    else:  # dollaro come base (USDJPY): il valore del tick dipende dal prezzo
        # shortcut: conto in dollari e cross senza USD trattati come se fossero quotati in USD
        df = _live.get((symbol, "M15"))
        tick_value = size * point / float(df.close.iloc[-1]) if df is not None and len(df) else size * point
    return SimpleNamespace(point=point, digits=digits, trade_stops_level=0, trade_tick_size=point,
                           trade_tick_value=tick_value, volume_min=0.01, volume_step=0.01, volume_max=100.0)


def live_equity():
    """Senza MT5 il capitale non si legge dal conto: CAPITALE_CONTO nel .env, in dollari."""
    v = os.getenv("CAPITALE_CONTO", "").replace(",", ".").strip()
    return float(v) if v else None
