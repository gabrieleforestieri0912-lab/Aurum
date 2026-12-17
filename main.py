"""Avvio del sistema.

  python main.py            ciclo continuo: analisi ogni N minuti, segnali su Telegram
  python main.py --once     una sola analisi con report a video (invia il segnale se c'e')
  python main.py --dry      una sola analisi a video, senza inviare ne' salvare nulla
  python main.py --dry --briefing   come --dry, piu' il briefing dell'AI a video

Kill-switch: crea un file chiamato PAUSA nella cartella (o scrivi /pausa al bot).
"""
import argparse
import json
import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

import ai_brief
import aggiorna
import data_mt5 as mt
import data_online
import engine
import news_ai
import notifiche
import settings
import storage
import telegram_bot as tg

PAUSE = Path("PAUSA")
log = logging.getLogger("main")


def report_text(rep):
    if "error" in rep:
        return f"== {rep['symbol']}: errore — {rep['error']}"
    sc = rep["scores"]
    lines = [f"== {rep['symbol']}  bid {rep['bid']}  ask {rep['ask']}  |  punteggio {rep['total']:+.0f} "
             f"-> previsione {rep['bias'].upper()}",
             "   moduli: " + ", ".join(f"{k} {'n.d.' if v is None else f'{v:+d}'}" for k, v in sc.items()),
             "   timeframe: " + ", ".join(f"{k} {v:+d}" for k, v in rep["tf_scores"].items()) + f"  |  ATR M15 {rep['atr']:.2f}"]
    for k, why in rep["reasons"].items():
        if why:
            lines.append(f"   {k}: " + "; ".join(why))
    lv = rep["levels"]
    if lv:
        lines.append("   livelli: " + ", ".join(f"{k} {v:.5g}" for k, v in lv.items()))
    for e in rep["events"]:
        lines.append(f"   evento in arrivo: {e['country']} {e['title']} {e['time_utc']:%d/%m %H:%M} UTC")
    lines.append("   SEGNALE: " + (rep["signal"]["direction"] if rep["signal"] else f"nessuno ({rep['no_signal']})"))
    if rep["weak"]:
        lines.append(f"   SEGNALE DEBOLE, sotto la soglia: {rep['weak']['direction']}")
    return "\n".join(lines)


def announce(text):
    """Messaggio per chi usa Aurum: su Telegram (se configurato) e nelle notifiche dell'interfaccia."""
    tg.send(text)
    notifiche.add("evento", text)


def add_ai_note(db, sig, table, rep, cfg):
    """Considerazioni dell'AI salvate dentro il segnale. False se l'AI e' spenta o non risponde.
    Il conto (numero, server, capitale) resta sul computer: all'AI non si manda."""
    ai = cfg["ai"]
    note = ai["enabled"] and ai_brief.safe(ai_brief.explain_signal, report_text(rep),
                                         tg.format_signal({**sig, "account": None}), ai)
    if note:
        sig["ai_note"] = note
        storage.set_data(db, sig, table)
    return bool(note)


def retry_ai_notes(db, cfg, reps):
    """Segnali ancora validi rimasti senza nota (AI non disponibile al momento dell'invio): si riprova a ogni ciclo."""
    by_symbol = {r["symbol"]: r for r in reps if "error" not in r}
    for table in ("signals", "deboli"):
        for s in storage.open_signals(db, table):
            sig = json.loads(s["data"])
            if (sig.get("ai_note") or s["symbol"] not in by_symbol or s["valid_until_utc"] < storage.now_iso()
                    or not add_ai_note(db, sig, table, by_symbol[s["symbol"]], cfg)):
                continue
            announce(f"Nota dell'AI sul segnale {s['symbol']} {s['direction']}: {sig['ai_note']}")


def run_once(cfg, db, send=True, echo=True):
    """echo=False: niente report a video (l'interfaccia li mostra nella pagina)."""
    news_ai.update(db, cfg["news"], cfg["ai"])
    reps = []
    for sym in cfg["symbols"]:
        try:
            reps.append(engine.analyze(sym, cfg, db))
        except data_online.NotInPlan:
            continue  # avviso gia' dato da data_online; gli altri mercati proseguono
        except Exception as e:
            log.exception("Analisi %s fallita", sym)
            reps.append({"symbol": sym, "error": notifiche.clean(e)})
    for rep in reps if echo else ():
        print(report_text(rep))
    # un segnale pieno vince sempre; quello debole parte solo se in questo ciclo non ce ne sono
    kind, table = ("signal", "signals") if any(r.get("signal") for r in reps) else ("weak", "deboli")
    cands = sorted((r for r in reps if r.get(kind)), key=lambda r: abs(r["total"]), reverse=True)
    if cands and send:  # sezione 7.3: si invia solo il migliore
        best = cands[0]
        why = f"punteggio piu' alto ({best['total']:+.0f})" + (
            f" tra {len(cands)} setup validi" if len(cands) > 1 else "")
        storage.save_signal(db, best[kind], table)
        add_ai_note(db, best[kind], table, best, cfg)
        msg = tg.format_signal(best[kind], why)
        announce(msg)
        if echo:
            print("\n" + msg)
    shadows = sorted((r["shadow"] for r in reps if r.get("shadow")), key=lambda s: abs(s["score"]), reverse=True)
    if shadows and send:  # come per i segnali veri, si tiene solo il migliore; non viene inviato a nessuno
        storage.save_signal(db, shadows[0], "ombra")
    if send:
        engine.track(db, cfg, announce)
        if not cands:  # nel ciclo di un segnale nuovo l'AI e' gia' stata chiamata
            retry_ai_notes(db, cfg, reps)
    return reps


def briefing(cfg, db, reps):
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    heads = [f"{r['headline']} (oro {r['impatto_oro']}, USD {r['impatto_usd']}, importanza {r['importanza']})"
             for r in db.execute("select * from news where received_utc >= ? order by importanza desc limit 15", (since,))]
    return ai_brief.safe(ai_brief.market_brief, [report_text(r) for r in reps], heads, cfg["ai"])


def handle_commands(db, cfg):
    for cmd in tg.commands():
        if cmd.startswith("/pausa"):
            PAUSE.touch()
            tg.send("Sistema in pausa: nessun nuovo segnale finche' non scrivi /riprendi")
        elif cmd.startswith("/riprendi"):
            PAUSE.unlink(missing_ok=True)
            tg.send("Sistema ripartito")
        elif cmd.startswith("/stato"):
            opened = storage.open_signals(db)
            tg.send(f"Stato: {'IN PAUSA' if PAUSE.exists() else 'attivo'}. Segnali aperti: {len(opened)}")
        elif cmd.startswith("/ultimo"):
            s = storage.last_signal(db)
            tg.send(f"Ultimo segnale: {s['symbol']} {s['direction']} {s['entry']} — stato {s['status']}"
                    if s else "Nessun segnale finora")
        elif cmd.startswith("/analisi"):
            sym = (cmd.split()[1:] or ["XAUUSD"])[0].upper()
            try:
                text = report_text(engine.analyze(sym, cfg, db))
            except Exception as e:
                tg.send(f"Analisi di {sym} non riuscita: {e}")
                continue
            comment = ai_brief.safe(ai_brief.analysis, text, cfg["ai"])
            tg.send(text + (f"\n\nCommento AI: {comment}" if comment else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--briefing", action="store_true", help="stampa anche il briefing dell'AI")
    ap.add_argument("--config", default="config.yaml")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler("sistema.log", encoding="utf-8"), logging.StreamHandler()])
    cfg = settings.load(args.config)
    mt.connect()
    db = storage.conn(":memory:" if args.dry else None)
    if args.once or args.dry:
        reps = run_once(cfg, db, send=not args.dry)
        if args.briefing:
            print("\nBriefing AI:\n" + (briefing(cfg, db, reps) or "non disponibile (vedi sistema.log)"))
        return
    loop(cfg, db)


def loop(cfg, db, on_reps=None, wake=None, stop=None, echo=True, on_open=None):
    """Ciclo continuo. on_reps riceve ogni analisi (per l'interfaccia); wake.set() forza un'analisi subito.
    stop() viene chiamata alla fine di ogni ciclo: se vale True il ciclo finisce (riavvio dopo un aggiornamento).
    echo=False: niente report a video, come in run_once.
    on_open riceve i segnali aperti con prezzo e risultato attuali, dopo ogni analisi e poi ogni minuto."""
    def refresh():
        if on_open:
            on_open(engine.open_state(db))
    tg.send(f"Sistema avviato (versione {aggiorna.version()}). Comandi: /stato /ultimo /analisi [simbolo] /pausa /riprendi")
    last_brief = None
    while True:
        handle_commands(db, cfg)
        if PAUSE.exists():
            engine.track(db, cfg, announce)  # i segnali aperti si seguono anche in pausa
        else:
            reps = run_once(cfg, db, echo=echo)
            if on_reps:
                on_reps(reps)
            now = datetime.now(timezone.utc)
            if cfg["ai"]["enabled"] and now.hour >= cfg["ai"]["briefing_hour_utc"] and last_brief != now.date():
                text = briefing(cfg, db, reps)
                if text:
                    announce(f"Briefing AI del {now:%d/%m}\n\n{text}")
                last_brief = now.date()
        refresh()
        if stop and stop():
            return
        for k in range(1, cfg["loop_minutes"] * 6 + 1):  # controlla i comandi ogni 10 secondi
            if wake and wake.wait(10):
                wake.clear()
                break
            if not wake:
                time.sleep(10)
            handle_commands(db, cfg)
            if k % 6 == 0:  # TP, stop e invalidazione si vedono entro un minuto, non al ciclo dopo
                engine.track(db, cfg, announce)
                refresh()


if __name__ == "__main__":
    main()
