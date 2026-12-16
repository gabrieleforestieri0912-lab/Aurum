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

import xkiro
from macro import is_gold, is_silver, usd_sign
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


def valid(r):
    """La risposta di un modello e' dato esterno: entra nel punteggio solo se rispetta lo schema."""
    p = ITEM["properties"]
    try:
        return (isinstance(r, dict) and isinstance(r["id"], str) and r["tema"] in p["tema"]["enum"]
                and r["impatto_oro"] in IMPACT and r["impatto_usd"] in IMPACT and r["importanza"] in (1, 2, 3, 4, 5)
                and r["durata_stimata"] in ("breve", "lunga") and isinstance(r["confidenza"], (int, float))
                and isinstance(r["motivo"], str))
    except (KeyError, TypeError):
        return False


def classify_xkiro(items, models):
    """Come classify, con i modelli gratuiti di xkiro.com: lo schema va nel prompt e si controlla dopo."""
    text = "\n".join(f"[{i['id']}] {i['headline']} — {i['summary']}" for i in items)
    system = (SYSTEM + "\nRispondi SOLO con un oggetto JSON, senza altro testo, che rispetta questo schema:\n"
              + json.dumps(SCHEMA, ensure_ascii=False))
    out = xkiro.chat(system, f"Titoli da valutare:\n{text}", models, want_json=True)
    return out.get("notizie", []) if isinstance(out, dict) else []


def update(db, cfg, ai=None):
    """Scarica i titoli, classifica solo quelli nuovi e li salva. Errori loggati, mai fatali.
    ai = config.yaml -> ai: con provider "xkiro" la classificazione usa i modelli gratuiti di xkiro.com."""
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
    use_xkiro = (ai or {}).get("provider") == "xkiro"
    try:
        out = classify_xkiro(new, ai["xkiro_models"]) if use_xkiro else classify(new, cfg["model"])
    except Exception as e:  # API non raggiungibile, quota finita, risposta illeggibile
        log.warning("Classificazione notizie non disponibile (%s): %s", "xkiro" if use_xkiro else "Claude", e)
        return
    rated = {r["id"]: r for r in out if valid(r)}
    if len(rated) < len(out):
        # normale con i modelli gratuiti e non serve a chi usa Aurum: solo nel registro, non come notifica
        log.info("Scartate %d valutazioni di notizie non valide", len(out) - len(rated))
    for i in new:
        r = rated.get(i["id"])
        if not r:
            continue
        db.execute("insert or ignore into news values (?,?,?,?,?,?,?,?,?,?,?,?)", (
            i["id"], now_iso(), i["published"], i["source"], i["headline"], r["tema"], r["impatto_oro"],
            r["impatto_usd"], r["importanza"], r["durata_stimata"], max(0.0, min(1.0, r["confidenza"])), r["motivo"]))
    db.commit()


MAX_AGE_H = 3  # senza valutazioni nuove da piu' di 3 ore l'AI o Finnhub sono fermi: notizie escluse dal punteggio


def unavailable(db, symbol):
    """Perche' le notizie non si possono usare per questo simbolo (None = si possono usare)."""
    if not os.getenv("FINNHUB_API_KEY"):
        return "FINNHUB_API_KEY mancante"
    last = db.execute("select max(received_utc) from news").fetchone()[0]
    if not last:
        return "nessuna ancora valutata dall'AI (controlla la chiave AI nel .env)"
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() / 3600
    if age > MAX_AGE_H:
        return f"ultima valutazione dell'AI {age:.0f} ore fa, troppo vecchia per usarla"
    return None


def relevant(db, symbol, lookback_hours):
    """Notizie importanti recenti, dalla piu' influente, con la direzione per il simbolo (+1 rialzista).
    shortcut: l'argento usa la valutazione data per l'oro (bene rifugio e tassi); la domanda industriale
    non conta, serve un impatto_argento nello schema se il confronto sui risultati lo giustifica."""
    metal = is_gold(symbol) or is_silver(symbol)
    sign = 1 if metal else usd_sign(symbol)
    if sign == 0 or unavailable(db, symbol):
        return []
    now = datetime.now(timezone.utc)
    out = []
    for r in db.execute("select * from news where published_utc >= ? and importanza >= 3",
                        ((now - timedelta(hours=lookback_hours)).isoformat(),)):
        age_h = max(0.0, (now - datetime.fromisoformat(r["published_utc"])).total_seconds() / 3600)
        decay = math.exp(-age_h / (24 if r["durata_stimata"] == "lunga" else 6))
        # dollaro su = EURUSD giu', USDJPY su
        d = IMPACT[r["impatto_oro"]] if metal else -IMPACT[r["impatto_usd"]] * sign
        out.append({"headline": r["headline"], "source": r["source"], "published_utc": r["published_utc"],
                    "tema": r["tema"], "importanza": r["importanza"], "motivo": r["motivo"], "age_h": round(age_h, 1),
                    "direzione": d, "impatto": {1: "rialzista", -1: "ribassista", 0: "neutro"}[d],
                    "peso": r["importanza"] / 5 * r["confidenza"] * decay})
    return sorted(out, key=lambda x: x["peso"], reverse=True)


def top(items):
    """Le 3 notizie piu' influenti, piu' la principale geopolitica se non e' gia' tra quelle."""
    best = items[:3]
    if not any(x["tema"] == "geopolitica" for x in best):
        best = best + [x for x in items if x["tema"] == "geopolitica"][:1]
    return best


def news_score(db, symbol, lookback_hours):
    """Media delle direzioni pesata per importanza, confidenza ed eta', da -100 a +100.
    Il +1 al denominatore e' prudenza: una notizia sola non supera mai 50, e tanti titoli sullo stesso
    fatto avvicinano al massimo senza sommarsi all'infinito."""
    if usd_sign(symbol) == 0:
        return None, []
    why_not = unavailable(db, symbol)
    if why_not:
        return None, [f"notizie: {why_not}"]
    items = relevant(db, symbol, lookback_hours)
    if not items:
        return 0.0, ["notizie: nessuna rilevante nelle ultime ore"]
    score = 100 * sum(x["direzione"] * x["peso"] for x in items) / (1 + sum(x["peso"] for x in items))
    return score, [f"{x['tema']}: {x['headline'][:90]} ({x['impatto']}, importanza {x['importanza']}/5, "
                   f"{x['source']}, {x['age_h']:.0f} h fa)" for x in top(items)]
