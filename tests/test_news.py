"""Notizie valutate dall'AI: punteggio prudente, niente dati vecchi, notizie dentro il messaggio del segnale."""
from datetime import datetime, timedelta, timezone

import pytest

import news_ai
import storage
import telegram_bot as tg


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "test")
    return storage.conn(":memory:")


def add(db, n, oro="rialzista", usd="neutro", imp=5, conf=0.9, hours=0.5, rated_hours=0):
    now = datetime.now(timezone.utc)
    db.execute("insert into news values (?,?,?,?,?,?,?,?,?,?,?,?)", (
        str(n), (now - timedelta(hours=rated_hours)).isoformat(timespec="seconds"), (now - timedelta(hours=hours)).isoformat(),
        "Reuters", f"Tensione nel Golfo {n}", "geopolitica", oro, usd, imp, "lunga", conf, "bene rifugio"))


def test_one_headline_never_enough_to_block_and_duplicates_do_not_explode(db):
    add(db, 1, conf=1.0)
    one = news_ai.news_score(db, "XAUUSD", 24)[0]
    assert 30 < one < 50  # block_against e' 50
    for k in range(2, 20):
        add(db, k)
    many = news_ai.news_score(db, "XAUUSD", 24)[0]
    assert 80 < many < 100


def test_opposite_news_cancel_out_and_dollar_sign(db):
    add(db, 1, oro="rialzista", usd="rialzista")
    add(db, 2, oro="ribassista", usd="rialzista")
    assert abs(news_ai.news_score(db, "XAUUSD", 24)[0]) < 1
    assert abs(news_ai.news_score(db, "XAGUSD", 24)[0]) < 1  # l'argento segue la valutazione dell'oro, non il dollaro
    assert news_ai.news_score(db, "EURUSD", 24)[0] < -40 and news_ai.news_score(db, "USDJPY", 24)[0] > 40


def test_missing_key_never_rated_or_stale_news_are_excluded(db, monkeypatch):
    score, why = news_ai.news_score(db, "XAUUSD", 24)
    assert score is None and "chiave AI" in why[0]  # mai valutate: escluse, non "neutre"
    add(db, 1, rated_hours=5)
    score, why = news_ai.news_score(db, "XAUUSD", 24)
    assert score is None and "5 ore fa" in why[0] and news_ai.relevant(db, "XAUUSD", 24) == []
    monkeypatch.delenv("FINNHUB_API_KEY")
    assert "FINNHUB_API_KEY" in news_ai.news_score(db, "XAUUSD", 24)[1][0]


def test_signal_message_shows_the_news_even_when_contrary(db):
    add(db, 1)
    s = {"direction": "SELL", "scores": {"news": 45}, "news": news_ai.relevant(db, "XAUUSD", 24)}
    text = "\n".join(tg.news_lines(s))
    assert "+45, contro il segnale" in text and "geopolitica, rialzista, importanza 5/5" in text and "Reuters" in text
    assert "a favore" in tg.news_lines({**s, "direction": "BUY"})[0]
    off = {"direction": "SELL", "scores": {"news": None}, "news": [], "news_note": "notizie: FINNHUB_API_KEY mancante"}
    assert tg.news_lines(off) == ["Notizie non considerate: FINNHUB_API_KEY mancante"]


def test_main_geopolitical_news_is_always_listed(db):
    for k in range(4):
        add(db, k)
    db.execute("update news set tema='FED'")
    add(db, "g", imp=3, hours=10)
    best = news_ai.top(news_ai.relevant(db, "XAUUSD", 24))
    assert [x["tema"] for x in best] == ["FED", "FED", "FED", "geopolitica"]
