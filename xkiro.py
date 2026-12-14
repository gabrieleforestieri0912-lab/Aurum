"""Modelli gratuiti di xkiro.com (API compatibile OpenAI), alternativa a Claude per notizie e commenti.

Chiave in XKIRO_API_KEY nel .env (si crea su xkiro.com/dashboard/api/keys). I modelli di
config.yaml -> ai.xkiro_models si provano in ordine: se uno non risponde si passa al successivo.
I modelli gratuiti condividono una quota giornaliera (500.000 token, 1 milione con la verifica
Telegram); finita quella, si riprova dopo le 00:00 UTC.
"""
import json
import logging
import os

import requests

URL = "https://api.xkiro.com/v1/chat/completions"
log = logging.getLogger(__name__)


def parse_json(text):
    """Il primo oggetto JSON nella risposta, anche se il modello lo mette tra ``` o aggiunge testo."""
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < a:
        raise ValueError("nessun JSON nella risposta")
    return json.loads(text[a:b + 1])


def chat(system, user, models, want_json=False):
    """Risposta del primo modello che funziona (testo, o dict se want_json). Errore se nessuno risponde."""
    key = os.getenv("XKIRO_API_KEY")
    if not key:
        raise RuntimeError("manca XKIRO_API_KEY nel file .env")
    errors = []
    for model in models:
        try:
            r = requests.post(URL, timeout=120, headers={"Authorization": f"Bearer {key}"},
                              json={"model": model, "temperature": 0,
                                    "messages": [{"role": "system", "content": system},
                                                 {"role": "user", "content": user}]})
            if r.status_code != 200:
                err = (r.json().get("error") or {}) if "json" in r.headers.get("content-type", "") else {}
                if err.get("code") == "free_token_quota_exceeded":  # quota condivisa: inutile provare altri modelli
                    raise RuntimeError("quota giornaliera gratuita di xkiro finita (riparte alle 00:00 UTC)")
                errors.append(f"{model}: HTTP {r.status_code} {err.get('code', '')}".strip())
                continue
            text = r.json()["choices"][0]["message"]["content"] or ""
            return parse_json(text) if want_json else text.strip()
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            errors.append(f"{model}: {e}")
    raise RuntimeError("nessun modello xkiro ha risposto: " + "; ".join(errors))
