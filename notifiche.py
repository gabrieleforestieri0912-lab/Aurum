"""Notifiche per l'interfaccia: eventi (gli stessi messaggi di Telegram) ed errori del registro.

La pagina le chiede con /api/stato e le mostra a comparsa per qualche secondo; lo storico resta
nel pannello Notifiche. Tenute in memoria (le ultime MAX): il registro completo e' in sistema.log.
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

MAX = 100
REPEAT_SECONDS = 3600
LEVELS = ("evento", "avviso", "errore")
BOOT = uuid.uuid4().hex[:8]  # cambia a ogni avvio: la pagina capisce che i numeri ripartono da 1

_items = deque(maxlen=MAX)
_lock = threading.Lock()
_ids = itertools.count(1)


def clean(text):
    """Testo leggibile: niente chiavi negli indirizzi, niente indirizzi lunghi negli errori HTTP."""
    text = re.sub(r"\s+for url: \S+", "", str(text))
    text = re.sub(r"(?i)\b(api_?key|apikey|token|key)=[^&\s]+", r"\1=***", text)
    return text.strip()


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
                    return None
        it = {"id": next(_ids), "livello": level, "testo": text, "ora": _iso(now), "ultima": _iso(now),
              "volte": 1, "_t": now}
        _items.append(it)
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
