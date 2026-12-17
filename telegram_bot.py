"""Telegram Bot (sezione 11.2): invio messaggi e comandi /stato /ultimo /analisi /pausa /riprendi."""
import logging
import os
from textwrap import shorten

import requests

log = logging.getLogger(__name__)
_offset = 0


def _url(method):
    return f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"


def enabled():
    return bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"))


def send(text):
    if not enabled():
        log.info("Telegram non configurato, messaggio solo a video")
        return
    try:
        requests.post(_url("sendMessage"), timeout=20, json={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text})
    except requests.RequestException as e:
        log.warning("Invio Telegram fallito: %s", e)


def commands():
    """Comandi ricevuti dalla chat autorizzata dall'ultima lettura (gli altri mittenti sono ignorati)."""
    global _offset
    if not enabled():
        return []
    try:
        r = requests.get(_url("getUpdates"), params={"offset": _offset, "timeout": 0}, timeout=20).json()
    except requests.RequestException:
        return []
    out = []
    for u in r.get("result", []):
        _offset = u["update_id"] + 1
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) == os.environ["TELEGRAM_CHAT_ID"]:
            out.append((msg.get("text") or "").strip().lower())
    return out


def fmt_price(x, digits):
    return f"{x:,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def news_lines(s):
    """Le notizie valutate dall'AI che hanno pesato sul segnale, anche quelle contrarie."""
    score = s["scores"].get("news")
    if score is None:
        return [f"Notizie non considerate: {s['news_note'].removeprefix('notizie: ')}"] if s.get("news_note") else []
    if not s.get("news"):
        return ["Notizie (AI): nessuna rilevante nelle ultime ore"]
    sign = 1 if s["direction"] == "BUY" else -1
    side = "a favore del segnale" if score * sign > 0 else "contro il segnale" if score * sign < 0 else "neutre"
    return [f"Notizie (AI): {score:+d}, {side}"] + [
        f"- {x['tema']}, {x['impatto']}, importanza {x['importanza']}/5: {shorten(x['headline'].removesuffix(' - ' + x['source']), 140, placeholder='...')} "
        f"({x['source']}, {x['published_utc'][11:16]} UTC). {shorten(x['motivo'], 220, placeholder='...')}" for x in s["news"]]


def confidence_lines(s):
    """La percentuale viene da operazioni simili nello storico, non dal punteggio ne' dall'AI."""
    c = s.get("confidence")
    if s.get("ml_probability"):
        return [f"FIDUCIA: {s['ml_probability']:.0%} di probabilita' di chiudere in guadagno, stimata dal filtro ML",
                "FILTRO IN PROVA: usa questo segnale solo su un conto demo."]
    if not isinstance(c, dict):
        return ["FIDUCIA: non stimabile, pochi segnali simili nello storico"]
    out = [f"FIDUCIA: {c['pct']}% di probabilita' di chiudere in guadagno",
           f"(da {c['n']} segnali simili nello storico; per andare in pari serve il {c['pari']}%)"]
    if c["pct"] < c["pari"]:
        out.append("Attenzione: nello storico i segnali di questo tipo hanno perso soldi.")
    return out


def format_signal(s, why_best=None):
    """Formato dell'Appendice C. Distanze in prezzo, mai in pip."""
    d = s["digits"]
    risk = abs(s["entry"] - s["stop_loss"])
    lines = [f"{s['symbol']} — {s['direction']} (ordine {s['order_type']})", *confidence_lines(s),
             f"Entrata: {fmt_price(s['entry'], d)}",
             f"Stop Loss: {fmt_price(s['stop_loss'], d)} ({fmt_price(risk, d)} di distanza)"]
    for i, (tp, rr) in enumerate(zip(s["take_profits"], s["risk_reward"]), 1):
        name = f"TP{i}" if len(s["take_profits"]) > 1 else "Take Profit"
        lines.append(f"{name}: {fmt_price(tp, d)} (rischio/rendimento 1:{rr:g})")
    if len(s["take_profits"]) == 1:
        lines.append("Scrivi subito stop loss e take profit nell'ordine: il broker chiude da solo tutta la posizione.")
    if rng := s.get("entry_range"):
        lines.append(f"Entra solo tra {fmt_price(rng[0], d)} e {fmt_price(rng[1], d)}: fuori da questa fascia non entrare.")
    if s.get("weak"):
        lines.insert(0, f"SEGNALE DEBOLE: punteggio {s['score']:+.0f}, sotto la soglia di {s['threshold']}. Rischio dimezzato, valuta se saltarlo.")
    if s.get("lots"):
        lines.append(f"Lotti suggeriti: {s['lots']:g}" + (
            f" ({s['account']}, rischio {s['risk_pct']:g}%). Su un altro conto questi lotti sono sbagliati." if s.get("account") else ""))
    inv = s["invalidation"]
    lines += [f"Forza del punteggio: {abs(s['score']):.0f} su 100",
              f"Entrata possibile fino alle: {s['valid_until_utc'][11:16]} UTC",
              "Motivo: " + "; ".join(s["reasons"]),
              f"Invalidazione: chiusura {inv['timeframe']} {'sotto' if 'below' in inv['condition'] else 'sopra'} "
              f"{fmt_price(inv['price'], d)}"]
    lines += news_lines(s)
    if why_best:
        lines.append(f"Preferito perche': {why_best}")
    lines.append("Volume sui CFD = tick volume (approssimazione). Non e' consulenza finanziaria.")
    if s.get("ai_note"):
        lines.append(f"\nNota dell'AI: {s['ai_note']}")
    return "\n".join(lines)
