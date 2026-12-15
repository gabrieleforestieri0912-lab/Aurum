"""Modelli gratuiti di xkiro.com: ordine dei modelli, quota, risposte non valide scartate."""
import json

import pytest

import ai_brief
import news_ai
import storage
import xkiro

MODELS = ["qwen/a:free", "deepseek/b-free", "glm/c-free"]


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.headers = {"content-type": "application/json"}

    def json(self):
        return self._body


def answer(text):
    return Resp(200, {"choices": [{"message": {"content": text}}]})


@pytest.fixture
def post(monkeypatch):
    monkeypatch.setenv("XKIRO_API_KEY", "sk-xt-test")
    calls, replies = [], []
    monkeypatch.setattr(xkiro.requests, "post", lambda url, timeout, headers, json: (
        calls.append(json["model"]), replies.pop(0))[1])
    return calls, replies


def test_next_model_when_one_fails(post):
    calls, replies = post
    replies += [Resp(503, {"error": {"code": "upstream_error"}}), answer("ciao")]
    assert xkiro.chat("s", "u", MODELS) == "ciao" and calls == MODELS[:2]


def test_shared_free_quota_stops_at_once(post):
    calls, replies = post
    replies += [Resp(429, {"error": {"code": "free_token_quota_exceeded"}})]
    with pytest.raises(RuntimeError, match="quota giornaliera"):
        xkiro.chat("s", "u", MODELS)
    assert calls == MODELS[:1]


def test_json_in_code_fence_and_missing_key(post, monkeypatch):
    calls, replies = post
    replies += [answer('Ecco:\n```json\n{"notizie": []}\n```')]
    assert xkiro.chat("s", "u", MODELS, want_json=True) == {"notizie": []}
    monkeypatch.delenv("XKIRO_API_KEY")
    with pytest.raises(RuntimeError, match="XKIRO_API_KEY"):
        xkiro.chat("s", "u", MODELS)


def test_unreadable_json_tries_next_model(post):
    calls, replies = post
    replies += [answer("non so rispondere"), answer('{"notizie": [1]}')]
    assert xkiro.chat("s", "u", MODELS, want_json=True) == {"notizie": [1]} and len(calls) == 2


def test_news_from_xkiro_only_valid_items_enter_the_score(post, monkeypatch):
    calls, replies = post
    good = {"id": "1", "tema": "FED", "impatto_oro": "rialzista", "impatto_usd": "ribassista", "importanza": 4,
            "durata_stimata": "lunga", "confidenza": 0.8, "motivo": "taglio dei tassi"}
    bad = {**good, "id": "2", "impatto_oro": "molto rialzista"}  # fuori dallo schema
    replies += [answer(json.dumps({"notizie": [good, bad]}))]
    monkeypatch.setattr(news_ai, "fetch_headlines", lambda: [
        {"id": i, "headline": f"titolo {i}", "summary": "", "source": "x", "published": "2026-12-14T10:00:00+00:00"}
        for i in ("1", "2")])
    db = storage.conn(":memory:")
    news_ai.update(db, {"model": "claude-opus-5-5", "max_headlines_per_run": 20},
                   {"provider": "xkiro", "xkiro_models": MODELS})
    rows = db.execute("select id, impatto_oro from news").fetchall()
    assert [tuple(r) for r in rows] == [("1", "rialzista")] and calls == MODELS[:1]


def test_comment_uses_the_chosen_provider(post):
    calls, replies = post
    replies += [answer("Scenario ribassista finche' il prezzo resta sotto 3.700.")]
    ai = {"provider": "xkiro", "xkiro_models": MODELS, "model": "claude-opus-5-5"}
    assert ai_brief.explain_signal("== XAUUSD ...", "XAUUSD SELL", ai).startswith("Scenario") and calls == MODELS[:1]
