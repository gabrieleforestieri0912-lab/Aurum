"""Database (sezione 11.1).
shortcut: SQLite in un file locale invece di PostgreSQL; basta per un solo computer,
passare a PostgreSQL se servono piu' processi o una dashboard su un altro server."""
import json
import sqlite3
from datetime import datetime, timezone

DB = "trading.db"
# signals = segnali inviati (punteggio completo); ombra = cosa avrebbe fatto la sola parte tecnica, mai inviati
# deboli = segnali inviati con il punteggio sotto la soglia, contati a parte
TABLES = ("signals", "ombra", "deboli")

SCHEMA = """
create table if not exists news (
  id text primary key, received_utc text, published_utc text, source text, headline text,
  tema text, impatto_oro text, impatto_usd text, importanza int, durata_stimata text,
  confidenza real, motivo text);
create table if not exists signals (
  id text primary key, created_utc text, symbol text, direction text, status text,
  entry real, stop_loss real, tp1 real, tp2 real, lots real, valid_until_utc text,
  closed_utc text, result_r real, data text);
create table if not exists ombra (
  id text primary key, created_utc text, symbol text, direction text, status text,
  entry real, stop_loss real, tp1 real, tp2 real, lots real, valid_until_utc text,
  closed_utc text, result_r real, data text);
create table if not exists deboli (
  id text primary key, created_utc text, symbol text, direction text, status text,
  entry real, stop_loss real, tp1 real, tp2 real, lots real, valid_until_utc text,
  closed_utc text, result_r real, data text);
create table if not exists notifiche (
  id integer primary key, livello text, testo text, ora text, ultima text, volte int);
create table if not exists signal_events (signal_id text, time_utc text, status text, note text);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def conn(path=None):
    c = sqlite3.connect(path or DB)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def save_signal(c, s, table="signals"):
    assert table in TABLES
    c.execute(f"insert into {table} values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        s["id"], s["created_at_utc"], s["symbol"], s["direction"], s["status"], s["entry"], s["stop_loss"],
        s["take_profits"][0], s["take_profits"][-1], s.get("lots"), s["valid_until_utc"], None, None,
        json.dumps(s, ensure_ascii=False)))
    c.execute("insert into signal_events values (?,?,?,?)", (s["id"], s["created_at_utc"], s["status"], "creato"))
    c.commit()


def set_data(c, s, table="signals"):
    """Riscrive il contenuto completo del segnale (nota dell'AI, invalidazione) senza toccarne lo stato."""
    assert table in TABLES
    c.execute(f"update {table} set data=? where id=?", (json.dumps(s, ensure_ascii=False), s["id"]))
    c.commit()


def set_status(c, sid, status, note="", result_r=None, final=False, table="signals"):
    assert table in TABLES
    t = now_iso()
    c.execute(f"update {table} set status=?, result_r=coalesce(?, result_r), closed_utc=? where id=?",
              (status, result_r, t if final else None, sid))
    c.execute("insert into signal_events values (?,?,?,?)", (sid, t, status, note))
    c.commit()


def open_signals(c, table="signals"):
    assert table in TABLES
    return c.execute(f"select * from {table} where status in ('active','tp1_hit')").fetchall()


def last_signal(c):
    return c.execute("select * from signals order by created_utc desc limit 1").fetchone()


def signals_since(c, iso, table="signals"):
    assert table in TABLES
    return c.execute(f"select * from {table} where created_utc >= ?", (iso,)).fetchall()


def realized_r_since(c, iso, table="signals"):
    assert table in TABLES
    row = c.execute(f"select coalesce(sum(result_r),0) from {table} where closed_utc >= ?", (iso,)).fetchone()
    return row[0]
