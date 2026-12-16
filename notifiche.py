"""Notifiche per l'interfaccia: eventi (gli stessi messaggi di Telegram) ed errori del registro.

La pagina le chiede con /api/stato e le mostra a comparsa per qualche secondo; lo storico resta
nel pannello Notifiche. Con load() si salvano tutte in trading.db e le ultime MAX tornano nel pannello
dopo un riavvio. Il registro completo e' in sistema.log.
Lo stesso errore si notifica al massimo una volta ogni REPEAT_SECONDS: un problema che si ripete a
ogni ciclo (chiave sbagliata, MT5 chiuso) non riempie lo schermo; nello storico cresce il contatore.
"""
import itertools
import logging
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone

import storage

MAX = 300
REPEAT_SECONDS = 3600
LEVELS = ("evento", "avviso", "errore")
BOOT = uuid.uuid4().hex[:8]  # cambia a ogni avvio: la pagina capisce che i numeri ripartono da 1

_items = deque(maxlen=MAX)
_lock = threading.Lock()
_ids = itertools.count(1)
_save = False  # solo dopo load(): le prove e main.py non scrivono nel database
log = logging.getLogger(__name__)


def clean(text):
    """Testo leggibile: niente chiavi negli indirizzi, niente indirizzi lunghi negli errori HTTP."""
    text = re.sub(r"\s+for url: \S+", "", str(text))
    text = re.sub(r"(?i)\b(api_?key|apikey|token|key)=[^&\s]+", r"\1=***", text)
    return text.strip()


def load():
    """Riprende dal database le notifiche delle aperture precedenti e da qui in poi salva le nuove."""
    global _save, _ids
    db = storage.conn()
    try:
        rows = [dict(r) for r in db.execute("select * from notifiche order by id desc limit ?", (MAX,))][::-1]
    finally:
        db.close()
    with _lock:
        _items.clear()
        # _t=0: un problema che c'e' ancora dopo il riavvio si notifica di nuovo
        _items.extend({**r, "_t": 0} for r in rows)
        _ids = itertools.count(rows[-1]["id"] + 1 if rows else 1)
        _save = True


def _store(it):
    if not _save:
        return
    try:
        db = storage.conn()
        try:
            with db:
                db.execute("insert or replace into notifiche values (:id, :livello, :testo, :ora, :ultima, :volte)",
                           {k: v for k, v in it.items() if k != "_t"})
        finally:
            db.close()
    except Exception as e:  # la notifica si vede comunque; info, non warning: LogHandler la rimanderebbe qui
        log.info("Notifica non salvata: %s", e)


def add(level, text, now=None):
    """Nuova notifica; per avvisi ed errori uguali a uno recente aumenta solo il contatore."""
    assert level in LEVELS
    text = clean(text)
    now = time.time() if now is None else now
    with _lock:
        if level != "evento":
            for it in reversed(_items):
                if it["livello"] == level and it["testo"] == text and now - it["_t"] < REPEAT_SECONDS:
                    it["volte"] += 1
                    it["ultima"] = _iso(now)
                    _store(it)
                    return None
        it = {"id": next(_ids), "livello": level, "testo": text, "ora": _iso(now), "ultima": _iso(now),
              "volte": 1, "_t": now}
        _items.append(it)
        _store(it)
        return it["id"]


def recent():
    """Tutte le notifiche in memoria, dalla piu' vecchia, senza campi interni."""
    with _lock:
        return [{k: v for k, v in it.items() if not k.startswith("_")} for it in _items]


def clear():
    with _lock:
        _items.clear()


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


class LogHandler(logging.Handler):
    """Avvisi ed errori del registro di Aurum come notifiche; quelli delle librerie restano nel registro."""

    def __init__(self):
        super().__init__(logging.WARNING)

    def emit(self, record):
        if record.name.startswith(("py.warnings", "urllib3", "requests")):
            return
        try:
            text = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                text += f": {record.exc_info[1]}"
            add("errore" if record.levelno >= logging.ERROR else "avviso", text)
        except Exception:  # una notifica non deve mai fermare Aurum
            self.handleError(record)
