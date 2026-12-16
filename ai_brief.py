"""Commento dell'intelligenza artificiale (Claude, via API) su segnali e mercato.

Claude NON decide i segnali: li decide il motore a punteggio, verificato nel backtest. Qui Claude
legge i dati gia' calcolati (punteggi, livelli, eventi, notizie) e li spiega in italiano semplice,
indicando cosa potrebbe invalidare lo scenario. Se l'API non risponde, il sistema funziona uguale.
"""
import logging
from datetime import datetime, timezone

import anthropic

import xkiro

log = logging.getLogger(__name__)

SYSTEM = """Sei l'analista di supporto di un sistema quantitativo su oro (XAUUSD) e Forex.
Ricevi l'output gia' calcolato dal sistema: punteggi dei moduli (da -100 a +100, positivo = rialzista
per il simbolo), motivazioni, livelli chiave, eventi macro in arrivo ed eventuale segnale.
Regole:
- Usa SOLO i dati forniti. Non inventare prezzi, livelli, notizie o eventi.
- Spiega in italiano semplice, per un trader non tecnico. Niente markdown, niente elenchi lunghi.
- Indica sempre i rischi concreti: eventi in arrivo, moduli in disaccordo, livelli che invaliderebbero lo scenario.
- Non promettere guadagni, non dare consigli personalizzati su quanto investire: il sistema produce segnali
  da valutare, la decisione resta al trader."""


def _ask(prompt, ai, max_words):
    """ai = config.yaml -> ai: provider "claude" (API Anthropic) oppure "xkiro" (modelli gratuiti)."""
    user = f"Adesso: {datetime.now(timezone.utc):%d/%m/%Y %H:%M} UTC.\n\n{prompt}\n\nRispondi in massimo {max_words} parole."
    if ai.get("provider") == "xkiro":
        return xkiro.chat(SYSTEM, user, ai["xkiro_models"]) or None
    model = ai["model"]
    client = anthropic.Anthropic()  # ANTHROPIC_API_KEY nel .env, oppure `ant auth login`
    resp = client.beta.messages.create(
        model=model,
        max_tokens=4000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=SYSTEM,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": user}],
    )
    if resp.stop_reason == "refusal":
        log.warning("Claude ha rifiutato il commento")
        return None
    return "".join(b.text for b in resp.content if b.type == "text").strip() or None


def safe(fn, *args):
    """Il commento AI e' un extra: un errore dell'API non deve mai fermare il sistema."""
    try:
        return fn(*args)
    except Exception as e:
        log.warning("Commento AI non disponibile: %s", e)
        return None


def explain_signal(report, message, ai):
    """Considerazioni dell'AI che diventano la nota del segnale.
    message = il segnale come lo legge il trader: i livelli del commento devono essere quelli."""
    return _ask("Valuta questo segnale con spirito critico. Inizia con 'Parere: favorevole.', 'Parere: prudente.' o "
                "'Parere: contrario.', poi le tue considerazioni: cosa lo rafforza, cosa lo indebolisce e cosa lo "
                "invaliderebbe. La percentuale di fiducia viene dallo storico: non proporne un'altra; se e' sotto il "
                "pareggio il parere non puo' essere favorevole. Se nei dati ci sono notizie, di' come quelle geopolitiche e macro "
                "pesano a favore o contro. Stop e invalidazione sono SOLO quelli scritti nel segnale: non proporne altri."
                f"\n\nSEGNALE:\n{message}\n\nANALISI:\n{report}", ai, 150)


def market_brief(reports, headlines, ai):
    news = "\n".join(f"- {h}" for h in headlines) or "nessuna notizia classificata"
    return _ask("Prepara il briefing di mercato di oggi. Parti dall'oro (XAUUSD): scenario prevalente, livelli "
                "da guardare, eventi della giornata, rischi. Poi una riga per ciascun altro simbolo.\n\n"
                + "\n\n".join(reports) + f"\n\nNotizie recenti gia' classificate:\n{news}", ai, 250)


def analysis(report, ai):
    return _ask("Commenta la situazione attuale di questo simbolo: scenario prevalente, livelli chiave, "
                f"eventi, rischi.\n\n{report}", ai, 150)
