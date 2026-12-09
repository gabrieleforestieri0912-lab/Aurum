"""Analisi delle notizie con Claude (sezione 6).

Le notizie arrivano da Finnhub (API con licenza, niente scraping). Claude classifica ogni titolo
in JSON strutturato; il risultato alimenta solo il punteggio, non genera mai un ordine da solo.
"""
import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone

import anthropic
import requests

from macro import is_gold, usd_sign
from storage import now_iso

log = logging.getLogger(__name__)

IMPACT = {"rialzista": 1, "ribassista": -1, "neutro": 0}

SYSTEM = """Sei un analista macro specializzato in oro (XAUUSD) e dollaro americano.
Per ogni titolo di notizia valuta l'effetto probabile nel breve periodo su oro e dollaro.
Ragiona rispetto alle aspettative del mercato, non in valore assoluto: una notizia gia' scontata
ha impatto basso. Logica di base: tassi reali USA in salita o dollaro forte sono negativi per l'oro;
dati USA forti (inflazione, lavoro) o una Fed hawkish spingono su dollaro e rendimenti; crisi
geopolitiche o bancarie tendono a favorire l'oro come bene rifugio, ma non sempre.
Se il titolo non riguarda oro, dollaro, tassi, banche centrali o geopolitica, metti impatto neutro
e importanza 1. Rispondi solo con il JSON richiesto, un elemento per ogni titolo, nello stesso ordine."""

ITEM = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "tema": {"type": "string", "enum": ["FED", "inflazione", "lavoro", "dollaro", "rendimenti",
                                             "banche centrali", "geopolitica", "crisi finanziaria",
                                             "crescita", "materie prime", "altro"]},
        "impatto_oro": {"type": "string", "enum": ["rialzista", "ribassista", "neutro"]},
        "impatto_usd": {"type": "string", "enum": ["rialzista", "ribassista", "neutro"]},
        "importanza": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
        "durata_stimata": {"type": "string", "enum": ["breve", "lunga"]},
        "confidenza": {"type": "number"},
        "motivo": {"type": "string"},
    },
    "required": ["id", "tema", "impatto_oro", "impatto_usd", "importanza", "durata_stimata", "confidenza", "motivo"],
    "additionalProperties": False,
}
SCHEMA = {"type": "object", "properties": {"notizie": {"type": "array", "items": ITEM}},
          "required": ["notizie"], "additionalProperties": False}


def fetch_headlines():
    key = os.getenv("FINNHUB_API_KEY")
    if not key:
        return None
    r = requests.get("https://finnhub.io/api/v1/news", params={"category": "general", "token": key}, timeout=20)
    r.raise_for_status()
    return [{"id": str(n["id"]), "headline": n["headline"], "summary": n.get("summary", "")[:400],
             "source": n.get("source", ""),
             "published": datetime.fromtimestamp(n["datetime"], timezone.utc).isoformat()} for n in r.json()]


def classify(items, model):
    """Una sola chiamata a Claude per tutti i titoli nuovi. Restituisce la lista di valutazioni."""
    client = anthropic.Anthropic()
    text = "\n".join(f"[{i['id']}] {i['headline']} — {i['summary']}" for i in items)
    resp = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # se il modello rifiuta, l'API riprova su un modello di riserva
        system=SYSTEM,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": f"Titoli da valutare:\n{text}"}],
    )
    if resp.stop_reason == "refusal":
        log.warning("Claude ha rifiutato la classificazione delle notizie")
        return []
    raw = next(b.text for b in resp.content if b.type == "text")
    return json.loads(raw)["notizie"]


def update(db, cfg):
    """Scarica i titoli, classifica solo quelli nuovi e li salva. Errori loggati, mai fatali."""
    try:
        items = fetch_headlines()
    except Exception as e:
        log.warning("Notizie non disponibili: %s", e)
        return
    if not items:
        return
    seen = {r[0] for r in db.execute("select id from news")}
    new = [i for i in items if i["id"] not in seen][: cfg["max_headlines_per_run"]]
    if not new:
        return
    try:
        rated = {r["id"]: r for r in classify(new, cfg["model"])}
    except anthropic.APIError as e:
        log.warning("Claude non disponibile: %s", e)
        return
    for i in new:
        r = rated.get(i["id"])
        if not r:
            continue
        db.execute("insert or ignore into news values (?,?,?,?,?,?,?,?,?,?,?,?)", (
            i["id"], now_iso(), i["published"], i["source"], i["headline"], r["tema"], r["impatto_oro"],
            r["impatto_usd"], r["importanza"], r["durata_stimata"], max(0.0, min(1.0, r["confidenza"])), r["motivo"]))
    db.commit()


def news_score(db, symbol, lookback_hours):
    """Somma pesata (importanza x confidenza x decadimento nel tempo) delle notizie recenti."""
    sign = 1 if is_gold(symbol) else usd_sign(symbol)
    if sign == 0:
        return None, []
    if not os.getenv("FINNHUB_API_KEY"):
        return None, ["notizie: FINNHUB_API_KEY mancante"]
    since = (datetime.now(timezone.utc) - timedelta(hours=lookback_hours)).isoformat()
    rows = db.execute("select * from news where published_utc >= ? and importanza >= 3 "
                      "order by importanza desc, published_utc desc", (since,)).fetchall()
    if not rows:
        return 0.0, ["notizie: nessuna rilevante nelle ultime ore"]
    now = datetime.now(timezone.utc)
    total = 0.0
    for r in rows:
        age_h = (now - datetime.fromisoformat(r["published_utc"])).total_seconds() / 3600
        half_life = 24 if r["durata_stimata"] == "lunga" else 6
        if is_gold(symbol):
            d = IMPACT[r["impatto_oro"]]
        else:
            d = -IMPACT[r["impatto_usd"]] * sign  # dollaro su = EURUSD giu', USDJPY su
        total += d * r["importanza"] / 5 * r["confidenza"] * math.exp(-age_h / half_life)
    top = [f"{r['headline'][:80]} ({r['impatto_oro'] if is_gold(symbol) else 'USD ' + r['impatto_usd']})"
           for r in rows[:2]]
    return float(max(-100, min(100, total * 40))), top
