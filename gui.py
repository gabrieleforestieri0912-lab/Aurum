"""Aurum: interfaccia grafica locale.

  python gui.py          apre http://127.0.0.1:8765 nel browser e avvia il ciclo di analisi

Gira solo sul computer del cliente: il server ascolta su 127.0.0.1, non e' raggiungibile da altri PC.
Usa lo stesso ciclo di main.py (stesse analisi, stessi segnali su Telegram).
Aperto da "Avvia Aurum" (aggiorna.py) si aggiorna anche mentre gira: vedi update_check.
"""
import csv
import html
import io
import json
import logging
import math
import os
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd
from dotenv import load_dotenv

import aggiorna
import backtest
import data_mt5 as mt
import main
import notifiche
import settings
import storage

PORT = 8765
HERE = Path(__file__).parent
STATE = {"reps": [], "aperti": [], "conto": None, "updated": None, "mt5": {"ok": False, "msg": "Avvio in corso..."},
         "versione": aggiorna.version(), "aggiornamento": os.getenv("AURUM_AGGIORNAMENTO", "")}
WAKE = threading.Event()
RESTART = threading.Event()  # versione nuova scaricata: il server si chiude e aggiorna.py riapre Aurum
log = logging.getLogger("gui")


def clean(x):
    """JSON valido per il browser: NaN e infiniti diventano null, date in testo ISO."""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, (str, int, bool)) or x is None:
        return x
    if hasattr(x, "isoformat"):
        return x.isoformat()
    return float(x) if hasattr(x, "__float__") else str(x)


def update_check(cfg):
    """Funzione per main.loop: True quando ha scaricato una versione nuova e Aurum va riaperto.

    Solo con Aurum aperto da "Avvia Aurum" (AURUM_AVVIO, messo da aggiorna.py, che sa riaprirlo) e
    con auto_update.enabled; al massimo un controllo ogni auto_update.check_hours ore. Il primo
    controllo lo ha gia' fatto aggiorna.py prima di aprire Aurum."""
    au = cfg.get("auto_update") or {}
    if not os.getenv("AURUM_AVVIO") or not au.get("enabled", True):
        return lambda: False
    every = float(au.get("check_hours", 1)) * 3600
    last = [time.monotonic()]

    def check():
        if time.monotonic() - last[0] < every:
            return False
        last[0] = time.monotonic()
        changed, msg = aggiorna.update()
        STATE["aggiornamento"] = msg
        log.info("Aggiornamento da GitHub: %s", msg)
        notify_update(msg)
        return changed
    return check


def notify_update(msg):
    """Esito di un aggiornamento come notifica, solo se c'e' qualcosa da sapere."""
    if msg.startswith("Aggiornato"):
        notifiche.add("evento", "Aurum a" + msg[1:])  # "Aurum aggiornato alla versione ..."
    elif msg.startswith(("Aggiornamento bloccato", "Aggiornamento non riuscito", "Ci sono commit locali")):
        notifiche.add("avviso", msg)


def worker(cfg, srv=None):
    """Ciclo di analisi in background. Se MT5 non risponde, lo dice nell'interfaccia e riprova.
    Se il ciclo finisce per un aggiornamento, chiude il server: serve() esce con aggiorna.RESTART."""
    def on_reps(reps):
        STATE.update(reps=reps, updated=datetime.now(timezone.utc), conto=mt.account())
    stop = update_check(cfg)
    while True:
        try:
            mt.connect()
            STATE["mt5"] = {"ok": True, "msg": mt.source_name()}
            main.loop(cfg, storage.conn(), on_reps, WAKE, stop, echo=False, on_open=lambda s: STATE.update(aperti=s))
            RESTART.set()
            if srv:
                srv.shutdown()
            return
        except Exception as e:
            log.exception("Ciclo di analisi interrotto")
            STATE["mt5"] = {"ok": False, "msg": str(e)}
            WAKE.wait(30)
            load_dotenv(HERE / ".env", override=True)  # chiavi corrette nel frattempo, senza riavviare
            WAKE.clear()


def closed_trades(db, since="", table="signals"):
    assert table in storage.TABLES
    rows = db.execute(f"select symbol, direction, created_utc, closed_utc, result_r, status from {table} "
                      "where closed_utc is not null and closed_utc >= ? order by closed_utc", (since,)).fetchall()
    return [dict(r) for r in rows]


MIN_CONFRONTO = 30  # sotto le 30 operazioni per tipo la differenza e' quasi solo caso


def summary(trades):
    R = [t["result_r"] or 0 for t in trades]
    n = len(R)
    return {"operazioni": n, "totale_R": round(sum(R), 2), "win_rate": round(100 * sum(x > 0 for x in R) / n) if n else None,
            "r_medio": round(sum(R) / n, 3) if n else None}


def confronto(real, shadow, weak=()):
    """Punteggio completo (segnali inviati) contro sola parte tecnica (segnali ombra), stesse regole."""
    a, b = summary(real), summary(shadow)
    if min(a["operazioni"], b["operazioni"]) < MIN_CONFRONTO:
        text = (f"Servono almeno {MIN_CONFRONTO} operazioni chiuse per tipo per un confronto affidabile: "
                f"ora {a['operazioni']} con il punteggio completo e {b['operazioni']} con la sola parte tecnica.")
    else:
        d = a["r_medio"] - b["r_medio"]
        text = (f"Il punteggio completo rende {d:+.2f} R per operazione rispetto alla sola parte tecnica: ".replace(".", ",", 1)
                + ("macro, notizie e COT stanno aggiungendo valore." if d > 0 else
                   "macro, notizie e COT non stanno aggiungendo valore; conviene ridurne il peso in config.yaml."))
    return {"completo": a, "tecnica": b, "deboli": summary(weak), "verdetto": text}


def status():
    db = storage.conn()
    try:
        signals = [dict(r) for r in db.execute(
            "select id, created_utc, symbol, direction, status, entry, stop_loss, tp1, tp2, lots, result_r, "
            "json_extract(data, '$.confidence.pct') as fiducia, 0 as debole from signals "
            "union all select id, created_utc, symbol, direction, status, entry, stop_loss, tp1, tp2, lots, result_r, "
            "json_extract(data, '$.confidence.pct'), 1 from deboli "
            "order by created_utc desc limit 500")]
        for s in signals:
            s["stato"] = stato(s)
        trades = closed_trades(db)
        shadow = closed_trades(db, table="ombra")
        weak = closed_trades(db, table="deboli")
    finally:
        db.close()
    return clean({"pausa": main.PAUSE.exists(), "mt5": STATE["mt5"], "conto": STATE["conto"], "aggiornato": STATE["updated"],
                  "versione": STATE["versione"], "aggiornamento": STATE["aggiornamento"],
                  "avvio": notifiche.BOOT, "notifiche": notifiche.recent(),
                  "simboli": STATE["reps"], "aperti": STATE["aperti"], "segnali": signals, "chiusi": trades,
                  "confronto": confronto(trades, shadow, weak)})


STATI = {"active": "aperto", "tp_hit": "take profit", "tp1_hit": "TP1 preso", "tp2_hit": "TP2 preso", "stopped": "stop",
         "breakeven": "pareggio", "expired": "scaduto"}


def stato(s):
    """Esito da mostrare. Uno stop in guadagno e' un segnale delle vecchie versioni: TP1 preso, poi ritorno all'entrata."""
    if s["status"] == "stopped" and (s["result_r"] or 0) > 0:
        return "TP1, poi pareggio"
    return STATI.get(s["status"], s["status"])


def signals_csv():
    """Tutti i segnali inviati, per Excel italiano: separatore ; e virgola decimale."""
    db = storage.conn()
    try:
        rows = db.execute("select *, 'pieno' as tipo from signals union all select *, 'debole' from deboli "
                          "order by created_utc desc").fetchall()
    finally:
        db.close()
    n = lambda v: "" if v is None else str(v).replace(".", ",")
    day = lambda iso: iso[:16].replace("T", " ") if iso else ""
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\r\n")
    w.writerow(["Creato (UTC)", "Simbolo", "Direzione", "Tipo", "Punteggio", "Entrata", "Stop loss", "TP1", "TP2", "Lotti",
                "Stato", "Chiuso (UTC)", "Risultato in R", "Fiducia %", "Motivo", "Nota dell'AI"])
    for r in rows:
        d = json.loads(r["data"])
        w.writerow([day(r["created_utc"]), r["symbol"], "Compra" if r["direction"] == "BUY" else "Vendi", r["tipo"],
                    n(d.get("score")), n(r["entry"]), n(r["stop_loss"]), n(r["tp1"]), n(r["tp2"]) if r["tp2"] != r["tp1"] else "", n(r["lots"]),
                    stato(r), day(r["closed_utc"]), n(r["result_r"]),
                    c["pct"] if isinstance(c := d.get("confidence"), dict) else "", "; ".join(d.get("reasons", [])),
                    (d.get("ai_note") or "").lstrip("=+-@ ")])  # testo libero: Excel non deve leggerlo come formula
    return "\ufeff" + out.getvalue()  # con il BOM Excel legge bene gli accenti


def fmt_r(v):
    return f"{v:+.2f}".replace(".", ",") + " R"


def report(month):
    """Report mensile in HTML, pronto da stampare o salvare in PDF dal browser."""
    start = pd.Timestamp(f"{month}-01", tz="UTC")
    end = start + pd.DateOffset(months=1)
    db = storage.conn()
    try:
        tr = [t for t in closed_trades(db, start.isoformat()) if t["closed_utc"] < end.isoformat()]
        sh, weak = ([t for t in closed_trades(db, start.isoformat(), x) if t["closed_utc"] < end.isoformat()]
                    for x in ("ombra", "deboli"))
        sent = db.execute("select count(*) from signals where created_utc >= ? and created_utc < ?",
                          (start.isoformat(), end.isoformat())).fetchone()[0]
    finally:
        db.close()
    df = pd.DataFrame(tr)
    s = backtest.stats(df.rename(columns={"result_r": "R"}).assign(time=pd.to_datetime(df.closed_utc, format="ISO8601"))) if tr else {}
    rows = "".join(f"<tr><td>{t['closed_utc'][8:10]}/{t['closed_utc'][5:7]}</td><td>{t['symbol']}</td>"
                   f"<td>{'Compra' if t['direction'] == 'BUY' else 'Vendi'}</td>"
                   f"<td>{html.escape(stato(t))}</td><td class=n>{fmt_r(t['result_r'] or 0)}</td></tr>" for t in tr)
    bt = []
    for p in sorted((HERE / "parametri").glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        o = d["fuori_campione"]
        bt.append(f"<tr><td>{d['simbolo']}</td><td>{d['periodo']}</td><td class=n>{o['operazioni']}</td>"
                  f"<td class=n>{str(o.get('profit_factor', '-')).replace('.', ',')}</td>"
                  f"<td class=n>{fmt_r(o.get('totale_R', 0))}</td><td>{'attivi' if d['attivo'] else 'non attivi'}</td></tr>")
    name = start.strftime("%m/%Y")
    kpi = (f"<p class=lead>{len(tr)} operazioni chiuse, risultato {fmt_r(s.get('totale_R', 0))}, "
           f"win rate {str(s.get('win_rate_%', 0)).replace('.', ',')}%, drawdown massimo "
           f"{str(s.get('max_drawdown_R', 0)).replace('.', ',')} R. Segnali inviati: {sent}.</p>"
           if tr else f"<p class=lead>Nessuna operazione chiusa a {name}. Segnali inviati: {sent}.</p>")
    return f"""<!doctype html><html lang=it><meta charset=utf-8><title>Aurum, report di {name}</title>
<style>body{{font-family:Bahnschrift,'Segoe UI',sans-serif;max-width:46rem;margin:3rem auto;padding:0 1.5rem;color:#17222B;line-height:1.5}}
h1{{font-weight:300;font-size:2.4rem;margin:0}}h2{{font-weight:600;font-size:1.05rem;margin:2.2rem 0 .6rem}}
.lead{{font-size:1.15rem}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}
td,th{{text-align:left;padding:.35rem .5rem;border-bottom:1px solid #d5d2c8}}th{{font-weight:600}}.n{{text-align:right}}
.note{{color:#5b6670;font-size:.9rem;margin-top:2.5rem}}button{{font:inherit;padding:.5rem 1rem;margin-top:1rem}}
@media print{{button{{display:none}}body{{margin:0}}}}</style>
<h1>Report di {name}</h1><p class=n style="text-align:left;margin:.2rem 0 1rem">Aurum, analisi oro e Forex</p>{kpi}
<button onclick="print()">Stampa o salva in PDF</button>
<h2>Operazioni chiuse</h2><table><tr><th>Chiusa il</th><th>Simbolo</th><th>Direzione</th><th>Esito</th><th class=n>Risultato</th></tr>
{rows or '<tr><td colspan=5>Nessuna</td></tr>'}</table>
<h2>Punteggio completo contro sola parte tecnica</h2>{tabella_confronto(confronto(tr, sh, weak))}
<h2>Verifica sullo storico (walk-forward fuori campione)</h2><table><tr><th>Simbolo</th><th>Periodo</th>
<th class=n>Operazioni</th><th class=n>Profit factor</th><th class=n>Risultato</th><th>Parametri tarati</th></tr>{''.join(bt)}</table>
<p class=note>1 R = la perdita se il prezzo colpisce lo stop loss. Risultati passati e backtest non garantiscono
risultati futuri. Aurum produce segnali da valutare: non apre ordini e non e' consulenza finanziaria.</p></html>"""


def tabella_confronto(c):
    cell = lambda v, f: "–" if v is None else f(v)
    row = lambda name, s: (f"<tr><td>{name}</td><td class=n>{s['operazioni']}</td>"
                           f"<td class=n>{cell(s['win_rate'], lambda v: f'{v}%')}</td>"
                           f"<td class=n>{cell(s['r_medio'], lambda v: fmt_r(v))}</td><td class=n>{fmt_r(s['totale_R'])}</td></tr>")
    return (f"<table><tr><th>Segnali</th><th class=n>Operazioni chiuse</th><th class=n>Vinte</th>"
            f"<th class=n>Media per operazione</th><th class=n>Totale</th></tr>"
            f"{row('Punteggio completo (inviati)', c['completo'])}{row('Sola parte tecnica (non inviati)', c['tecnica'])}"
            f"{row('Segnali deboli, sotto la soglia (inviati)', c['deboli'])}"
            f"</table><p>{html.escape(c['verdetto'])}</p>")


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype, filename=None):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            self.send(200, (HERE / "gui" / "index.html").read_text(encoding="utf-8"), "text/html")
        elif u.path == "/aurum.svg":
            self.send(200, (HERE / "gui" / "aurum.svg").read_text(encoding="utf-8"), "image/svg+xml")
        elif u.path == "/api/stato":
            self.send(200, json.dumps(status(), ensure_ascii=False), "application/json")
        elif u.path == "/segnali.csv":
            self.send(200, signals_csv(), "text/csv", "segnali_aurum.csv")
        elif u.path == "/report":
            month = parse_qs(u.query).get("mese", [datetime.now(timezone.utc).strftime("%Y-%m")])[0]
            try:
                datetime.strptime(month, "%Y-%m")
            except ValueError:
                return self.send(400, "Mese non valido: usa il formato AAAA-MM", "text/plain")
            self.send(200, report(month), "text/html")
        else:
            self.send(404, "Pagina non trovata", "text/plain")

    def do_POST(self):
        if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return self.send(403, "Richiesta da un altro sito rifiutata", "text/plain")  # niente comandi da pagine web esterne
        if self.path == "/api/pausa":
            main.PAUSE.touch()
        elif self.path == "/api/riprendi":
            main.PAUSE.unlink(missing_ok=True)
            WAKE.set()
        elif self.path == "/api/aggiorna":
            WAKE.set()
        else:
            return self.send(404, "Comando sconosciuto", "text/plain")
        self.send(200, json.dumps(status(), ensure_ascii=False), "application/json")

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # su Windows lascerebbe aprire due Aurum sulla stessa porta: segnali doppi


def serve(cfg, open_browser=True):
    """Codice d'uscita: 0, oppure aggiorna.RESTART se Aurum si e' aggiornato e va riaperto."""
    url = f"http://127.0.0.1:{PORT}"
    try:  # prima la porta, poi il ciclo di analisi: un secondo avvio non deve analizzare ne' inviare nulla
        srv = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"Aurum e' gia' aperto (porta {PORT} occupata): apro {url}")
        if open_browser:
            webbrowser.open(url)
        return 0
    notify_update(STATE["aggiornamento"])
    threading.Thread(target=worker, args=(cfg, srv), daemon=True).start()
    print(f"Aurum e' aperto su {url}")
    print("Dati, segnali e avvisi sono nella pagina; il registro completo e' in sistema.log.")
    print("Chiudi questa finestra per fermare Aurum.")
    if open_browser and not os.getenv("AURUM_RIAPERTO"):  # dopo un aggiornamento la pagina aperta si ricarica da sola
        threading.Timer(1, webbrowser.open, (url,)).start()
    srv.serve_forever()
    srv.server_close()
    if RESTART.is_set():
        log.info("Versione nuova scaricata: Aurum si riapre")
        return aggiorna.RESTART
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv()
    # niente registro a video: tutto in sistema.log, avvisi ed errori anche come notifiche nella pagina
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler("sistema.log", encoding="utf-8"), notifiche.LogHandler()])
    logging.captureWarnings(True)  # avvisi delle librerie (pandas...) nel registro, non a video
    notifiche.load()  # quelle salvate prima di questo avvio
    sys.exit(serve(settings.load(HERE / "config.yaml")))
