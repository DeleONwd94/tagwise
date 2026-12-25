"""v1.2: AcoustID escolhe a gravação como o Picard (fontes, duração) e consulta em lote."""
import httpx

from mlo import fingerprint, online


def rec(id, sources=None, duration=None, title="T", rgs=None):
    d = {"id": id, "title": title, "artists": [{"name": "A"}],
         "releasegroups": rgs if rgs is not None else [{"id": "rg" + id, "type": "Album", "title": "Alb" + id}]}
    if sources is not None:
        d["sources"] = sources
    if duration is not None:
        d["duration"] = duration
    return d


def test_rank_prefers_sources():
    res = [{"score": 0.95, "recordings": [rec("A", 1, 230), rec("B", 40, 231)]}]
    assert fingerprint.rank(res, 231)[0]["id"] == "B"


def test_rank_drops_wrong_duration():
    res = [{"score": 0.95, "recordings": [rec("X", 50, 180), rec("Y", 10, 240)]}]
    out = fingerprint.rank(res, 241)
    assert out[0]["id"] == "Y"
    assert all(h["id"] != "X" for h in out)


def test_rank_ignores_low_score():
    assert fingerprint.rank([{"score": 0.5, "recordings": [rec("A", 5, 200)]}], 200) == []


def test_rank_merges_results():
    res = [{"score": 0.98, "recordings": [rec("A", 2, 200)]}, {"score": 0.9, "recordings": [rec("B", 30, 200)]}]
    out = fingerprint.rank(res, 200)
    assert out[0]["id"] == "B"


def test_lookup_missing_durations(monkeypatch):
    res = [{"score": 0.95, "recordings": [rec("A", 3), rec("B", 9)]}]
    out = fingerprint.rank(res, 200)
    assert [h["id"] for h in out] == ["B", "A"]
    assert out[0]["link"].endswith("/B") and out[0]["source"] == "acoustid"


class FakeResp:
    def __init__(self, d):
        self.d = d

    def json(self):
        return self.d


class FakeClient:
    """Modela a API real: lê só `fingerprint`/`duration` e responde só aquela impressão (results plano)."""
    def __init__(self):
        self.posts = []

    def post(self, url, data=None):
        self.posts.append(data)
        assert not any("." in k for k in data), "AcoustID não tem lote (fingerprint.N)"
        fp = data["fingerprint"]
        if fp == "fpBAD":
            raise httpx.ConnectError("x")
        if fp == "fpX":
            return FakeResp({"status": "ok", "results": []})
        return FakeResp({"status": "ok", "results": [{"score": 0.9, "recordings": [rec("R" + fp, 5, 100)]}]})


def test_lookup_many_one_request_per_item(monkeypatch):
    fc = FakeClient()
    monkeypatch.setattr(online, "client", lambda: fc)
    monkeypatch.setattr(fingerprint.RATE, "wait", lambda: None)
    monkeypatch.setattr(online, "_sleep", lambda s: None)
    items = [(100.0, "fp%d" % i) for i in range(23)]
    items[4] = (100.0, "fpX")
    items[7] = (100.0, "fpBAD")
    out = fingerprint.lookup_many(items, key="k")
    assert len(out) == 23 and out[4] is None and out[7] is None
    assert out[0]["id"] == "Rfp0" and out[22]["id"] == "Rfp22" and out[8]["id"] == "Rfp8"
    assert len([p for p in fc.posts if p["fingerprint"] != "fpBAD"]) == 22
    assert all(p["meta"] == "recordings releasegroups releases tracks compress sources" and p["client"] == "k"
               for p in fc.posts)


def test_lookup_single(monkeypatch):
    class C:
        def post(self, url, data=None):
            return FakeResp({"status": "ok", "results": [
                {"score": 0.9, "recordings": [rec("A", 1, 100), rec("B", 9, 100), rec("C", 8, 100)]}]})
    monkeypatch.setattr(online, "client", lambda: C())
    monkeypatch.setattr(fingerprint.RATE, "wait", lambda: None)
    h = fingerprint.lookup(100, "fp")
    assert h["id"] == "B" and [a["id"] for a in h["alternatives"]] == ["C"]


def test_lookup_many_one_bad_reply_does_not_stop_others(monkeypatch):
    """Uma resposta de erro do AcoustID (ex.: impressão inválida de um arquivo estranho) custa só aquele."""
    monkeypatch.setattr(online, "_sleep", lambda s: None)

    def post(data, key):
        if data["fingerprint"] == "fpODD":
            raise ValueError("invalid fingerprint")
        return {"status": "ok", "results": [{"score": 0.9, "recordings": [rec("R" + data["fingerprint"], 5, 100)]}]}
    monkeypatch.setattr(fingerprint, "_post", post)
    out = fingerprint.lookup_many([(100.0, "fp1"), (100.0, "fpODD"), (100.0, "fp3")], key="k")
    assert out[0]["id"] == "Rfp1" and out[1] is None and out[2]["id"] == "Rfp3"


def test_lookup_many_bad_key_stops(monkeypatch):
    """Chave recusada: para com a mensagem clara (todas falhariam igual)."""
    import pytest
    monkeypatch.setattr(online, "_sleep", lambda s: None)
    monkeypatch.setattr(fingerprint.RATE, "wait", lambda: None)

    class C:
        def post(self, url, data=None):
            return FakeResp({"status": "error", "error": {"code": 4, "message": "invalid API key"}})
    monkeypatch.setattr(online, "client", lambda: C())
    with pytest.raises(ValueError, match="invalid API key"):
        fingerprint.lookup_many([(100.0, "fp1"), (100.0, "fp2")], key="k")
