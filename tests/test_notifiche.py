"""Notifiche dell'interfaccia: eventi, errori del registro, niente ripetizioni a ogni ciclo."""
import logging

import pytest

import gui
import main
import notifiche


@pytest.fixture(autouse=True)
def empty():
    notifiche.clear()
    yield
    notifiche.clear()


def test_errors_hide_keys_and_long_addresses():
    text = notifiche.clean("401 Client Error: Unauthorized for url: https://api.twelvedata.com/x?symbol=XAU&apikey=segreta")
    assert text == "401 Client Error: Unauthorized"
    assert notifiche.clean("https://x.test/?token=abc&a=1") == "https://x.test/?token=***&a=1"


def test_same_error_is_notified_once_an_hour():
    first = notifiche.add("errore", "MT5 chiuso", now=0)
    assert first is not None
    assert notifiche.add("errore", "MT5 chiuso", now=600) is None  # stesso errore 10 minuti dopo
    [it] = notifiche.recent()
    assert it["volte"] == 2 and it["ultima"] != it["ora"]
    assert notifiche.add("errore", "MT5 chiuso", now=4000) == first + 1  # dopo un'ora si notifica di nuovo


def test_events_are_never_merged():
    notifiche.add("evento", "XAUUSD BUY: TP1 raggiunto")
    notifiche.add("evento", "XAUUSD BUY: TP1 raggiunto")
    assert len(notifiche.recent()) == 2


def test_only_the_last_ones_are_kept():
    for i in range(notifiche.MAX + 5):
        notifiche.add("evento", f"n{i}")
    items = notifiche.recent()
    assert len(items) == notifiche.MAX and items[-1]["testo"] == f"n{notifiche.MAX + 4}"


def test_log_warnings_and_errors_become_notifications():
    log = logging.getLogger("prova_notifiche")
    log.addHandler(h := notifiche.LogHandler())
    try:
        log.info("solo nel registro")
        log.warning("Notizie non disponibili: %s", "timeout")
        try:
            raise RuntimeError("chiave mancante")
        except RuntimeError:
            log.exception("Analisi %s fallita", "XAUUSD")
        logging.getLogger("py.warnings").addHandler(h)
        logging.getLogger("py.warnings").warning("FutureWarning di pandas")
    finally:
        log.removeHandler(h)
        logging.getLogger("py.warnings").removeHandler(h)
    assert [(n["livello"], n["testo"]) for n in notifiche.recent()] == [
        ("avviso", "Notizie non disponibili: timeout"), ("errore", "Analisi XAUUSD fallita: chiave mancante")]


def test_telegram_messages_also_reach_the_page(monkeypatch):
    sent = []
    monkeypatch.setattr(main.tg, "send", sent.append)
    main.announce("XAUUSD BUY: TP2 raggiunto")
    assert sent == ["XAUUSD BUY: TP2 raggiunto"]
    assert notifiche.recent()[0]["testo"] == "XAUUSD BUY: TP2 raggiunto"


def test_quiet_cycle_prints_nothing(monkeypatch, capsys):
    monkeypatch.setattr(main.news_ai, "update", lambda *a: None)
    monkeypatch.setattr(main.engine, "analyze", lambda sym, cfg, db: {"symbol": sym, "error": "x"})
    main.run_once({"news": {}, "ai": {}, "symbols": ["XAUUSD"]}, None, send=False, echo=False)
    assert capsys.readouterr().out == ""


def test_update_results_worth_knowing_become_notifications():
    gui.notify_update("Versione abc del 01/12/2026, gia' aggiornata")
    gui.notify_update("GitHub non raggiungibile: resta la versione abc")
    gui.notify_update("Aggiornato alla versione def del 02/12/2026")
    gui.notify_update("Aggiornamento bloccato da modifiche locali a config.yaml. ...")
    assert [(n["livello"], n["testo"][:30]) for n in notifiche.recent()] == [
        ("evento", "Aurum aggiornato alla versione"), ("avviso", "Aggiornamento bloccato da modi")]


def test_notifications_survive_a_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(notifiche.storage, "DB", str(tmp_path / "t.db"))
    monkeypatch.setattr(notifiche, "_save", False)
    monkeypatch.setattr(notifiche, "_ids", notifiche._ids)
    notifiche.load()
    first = notifiche.add("evento", "XAUUSD BUY: TP1 raggiunto")
    notifiche.add("errore", "MT5 chiuso")
    notifiche.add("errore", "richiesta a http://x/?token=segreto123 fallita")
    notifiche.add("errore", "MT5 chiuso")
    before = notifiche.recent()
    notifiche.clear()  # Aurum chiuso e riaperto
    notifiche.load()
    assert notifiche.recent() == before and before[1]["volte"] == 2
    assert "segreto123" not in str(before)
    # un problema ancora presente dopo il riavvio si notifica di nuovo, con un numero che prosegue
    assert notifiche.add("errore", "MT5 chiuso") == first + 3


def test_unwritable_database_does_not_stop_aurum(tmp_path, monkeypatch):
    monkeypatch.setattr(notifiche.storage, "DB", str(tmp_path / "manca" / "t.db"))
    monkeypatch.setattr(notifiche, "_save", True)
    assert notifiche.add("evento", "XAUUSD BUY") and len(notifiche.recent()) == 1
