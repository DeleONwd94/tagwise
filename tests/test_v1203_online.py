"""1.2.0.3: fonte que recusa a chave fica desligada; 'falhou' só se nenhuma fonte respondeu; MusicBrainz 503."""
import httpx
import pytest

from mlo import online


class FakeClient:
    def __init__(self, *responses):
        self.responses = list(responses)

    def get(self, url, params=None):
        code, body, headers = self.responses.pop(0)
        return httpx.Response(code, json=body, headers=headers or {}, request=httpx.Request("GET", url))


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    online.DISABLED.clear()
    monkeypatch.setattr(online, "_sleep", lambda s: None)
    for v in ("_mb_cool", "_mb_block"):
        if hasattr(online, v):
            getattr(online, v)[0] = 0.0
    yield
    online.DISABLED.clear()
    for v in ("_mb_cool", "_mb_block"):
        if hasattr(online, v):
            getattr(online, v)[0] = 0.0


@pytest.fixture
def sleeps(monkeypatch):
    got = []
    monkeypatch.setattr(online, "_sleep", got.append)
    return got


def _status(code):
    req = httpx.Request("GET", "http://x")
    return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req))


def test_lastfm_pro_required_disables(monkeypatch):
    monkeypatch.setattr(online, "client", lambda: FakeClient(
        (403, {"error": 33, "message": "Pro Required - subscription"}, None)))
    monkeypatch.setitem(online.KEYS, "lastfm_key", "k")
    with pytest.raises(online.SourceDisabled):
        online.search_lastfm("x")
    assert "lastfm" in online.DISABLED
    assert "Pro Required" in online.DISABLED["lastfm"]
    assert "lastfm" not in online.active_sources()


def test_lastfm_other_error_does_not_disable(monkeypatch):
    monkeypatch.setattr(online, "client", lambda: FakeClient((200, {"error": 8, "message": "Operation failed"}, None)))
    monkeypatch.setitem(online.KEYS, "lastfm_key", "k")
    with pytest.raises(ValueError):
        online.search_lastfm("x")
    assert "lastfm" not in online.DISABLED


def test_discogs_401_disables(monkeypatch):
    monkeypatch.setattr(online, "client", lambda: FakeClient((401, {"message": "Invalid consumer token"}, None)))
    with pytest.raises(online.SourceDisabled):
        online._discogs_get("database/search", {"q": "x"})
    assert "discogs" in online.DISABLED


def test_discogs_500_does_not_disable(monkeypatch):
    monkeypatch.setattr(online, "client", lambda: FakeClient((500, {}, None)))
    with pytest.raises(httpx.HTTPStatusError):
        online._discogs_get("database/search", {"q": "x"})
    assert "discogs" not in online.DISABLED


def test_set_keys_reenables():
    online.disable("lastfm", "Pro Required")
    online.set_keys({"lastfm_key": "nova"})
    assert online.DISABLED == {}


def _sources(monkeypatch, behaviour):
    """behaviour: {fonte: função(q, limit)} — deezer usa best_match."""
    monkeypatch.setattr(online, "active_sources", lambda: list(behaviour))
    if "deezer" in behaviour:
        monkeypatch.setattr(online, "best_match", lambda prop, dur: behaviour["deezer"]())
    monkeypatch.setattr(online, "SEARCHERS", {**online.SEARCHERS,
                                              **{k: (lambda f: lambda q, n: f())(v) for k, v in behaviour.items()}})


def test_find_match_notfound_when_one_answers(monkeypatch):
    def dead():
        raise online.SourceDisabled("lastfm")

    def busy():
        raise _status(503)

    _sources(monkeypatch, {"deezer": lambda: None, "musicbrainz": busy, "lastfm": dead})
    assert online.find_match({"artist": "A", "title": "T"}, 100) is None


def test_find_match_failed_when_none_answer(monkeypatch):
    def busy():
        raise _status(503)

    _sources(monkeypatch, {"deezer": busy, "musicbrainz": busy})
    with pytest.raises(online.SearchError):
        online.find_match({"artist": "A", "title": "T"}, 100)


def test_find_match_only_disabled_is_notfound(monkeypatch):
    def dead():
        raise online.SourceDisabled("lastfm")

    _sources(monkeypatch, {"lastfm": dead})
    assert online.find_match({"artist": "A", "title": "T"}, 100) is None


def test_mb_503_honours_retry_after(monkeypatch, sleeps):
    monkeypatch.setattr(online, "client", lambda: fake)
    fake = FakeClient((503, {}, {"Retry-After": "7"}), (200, {"recordings": []}, None))
    assert online._mb_get("recording", {"query": "x"}) == {"recordings": []}
    assert any(abs(s - 7) < 0.01 for s in sleeps)


def test_mb_503_backoff_without_header(monkeypatch, sleeps):
    fake = FakeClient((503, {}, None), (503, {}, None), (200, {"ok": 1}, None))
    monkeypatch.setattr(online, "client", lambda: fake)
    assert online._mb_get("recording", {"query": "x"}) == {"ok": 1}
    assert any(abs(s - 5) < 0.01 for s in sleeps) and any(abs(s - 15) < 0.01 for s in sleeps)


def test_test_key_lastfm_pro(monkeypatch):
    monkeypatch.setattr(online, "client", lambda: FakeClient((403, {"error": 33, "message": "Pro Required"}, None)))
    monkeypatch.setitem(online.KEYS, "lastfm_key", "k")
    assert "assinatura Pro" in online.test_key("lastfm")


# ---------- revisão final ----------
class CountingClient(FakeClient):
    def __init__(self, *responses):
        super().__init__(*responses)
        self.calls = 0

    def get(self, url, params=None):
        self.calls += 1
        return super().get(url, params)


def test_mb_outage_fails_fast_then_cools_down(monkeypatch, sleeps):
    fake = CountingClient(*[(503, {}, None)] * 10)
    monkeypatch.setattr(online, "client", lambda: fake)
    with pytest.raises(online.SourceBusy):
        online._mb_get("recording", {"query": "x"})
    first = fake.calls
    assert first == len(online.MB_BACKOFF) + 1
    with pytest.raises(online.SourceBusy):  # em descanso: nem pergunta, falha na hora
        online._mb_get("recording", {"query": "y"})
    assert fake.calls == first
    assert sum(sleeps) < 60  # um MusicBrainz fora do ar não segura a busca por minutos a cada música


def test_mb_busy_is_not_retried(monkeypatch, sleeps):
    calls = []

    def fn():
        calls.append(1)
        raise online.SourceBusy("MusicBrainz")

    with pytest.raises(online.SourceBusy):
        online.retrying(fn)
    assert len(calls) == 1


def test_discogs_html_403_does_not_disable(monkeypatch):
    class Html(FakeClient):
        def get(self, url, params=None):
            return httpx.Response(403, text="<html>blocked</html>", request=httpx.Request("GET", url))

    monkeypatch.setattr(online, "client", lambda: Html())
    with pytest.raises(httpx.HTTPStatusError):
        online._discogs_get("database/search", {"q": "x"})
    assert "discogs" not in online.DISABLED
