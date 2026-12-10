"""Offline tests for the demo server (fake pipeline and fake index, no network)."""

import os
import sys
import time

import pytest
from rdflib import OWL, RDF, RDFS, Graph, Literal, URIRef

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "server"))

import knit_core as kc  # noqa: E402

EX = "http://purl.obolibrary.org/obo/"
IAO_DEF = URIRef(EX + "IAO_0000115")


def U(x):
    return URIRef(EX + x)


def fake_result(keywords, sources, strategy, k, excluded):
    g = Graph()
    for c, parent, label in [("MONDO_1", "MONDO_0", "heart disease"), ("MONDO_0", None, "disease"),
                             ("HP_1", "HP_0", "lung finding"), ("HP_0", None, "phenotype")]:
        g.add((U(c), RDF.type, OWL.Class))
        g.add((U(c), RDFS.label, Literal(label)))
        if parent:
            g.add((U(c), RDFS.subClassOf, U(parent)))
    g.add((U("MONDO_1"), IAO_DEF, Literal("A disease of the heart.")))
    g.add((U("MONDO_1"), RDFS.label, Literal("Herzkrankheit", lang="de")))
    o1, o2 = ("s", "http://x/O1.owl"), ("s", "http://x/O2.owl")
    c1 = kc.Candidate("heart", "heart disease", EX + "MONDO_1", o1[1], "s", 0.1)
    c2 = kc.Candidate("lung", "lung finding", EX + "HP_1", o2[1], "s", 0.2)
    c3 = kc.Candidate("heart", "cardiac thing", EX + "HP_9", o2[1], "s", 0.3)
    stats = {o1: kc.OntologyStats("s", o1[1], FOO=1, TNC=100, SCO=0.5, SCD=0.2),
             o2: kc.OntologyStats("s", o2[1], FOO=2, TNC=10, SCO=0.1, SCD=0.4)}
    res = kc.RunResult(
        keywords=list(keywords), sources=list(sources or []), strategy=strategy, k=k, excluded=list(excluded),
        candidates=[c1, c2, c3], stats=stats, ranking=[o1, o2],
        selection={o1: [c1], o2: [c2]}, uncovered=[], graph=g,
        timings={"retrieval": 0.1, "ranking": 0.2, "construction": 0.3},
        warnings=[f"2 BioPortal ontologies were skipped (A, B): {kc.BIOPORTAL_KEY_MISSING}"],
    )
    return res


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DEMO_RUNS_DIR", str(tmp_path / "runs"))
    seen = {}

    def fake_pipeline(keywords, sources, strategy, k, excluded, api_url=None, progress=None, bioportal_api_key=None, **_):
        seen["key"] = bioportal_api_key
        progress(0.05, "Searching 2 keywords")
        progress(0.15, "Ranking 2 candidate ontologies")
        progress(0.5, "Loading O1.owl (s)")
        progress(0.9, "Cleaning the merged graph")
        return fake_result(keywords, sources, strategy, k, excluded)

    monkeypatch.setattr(kc, "run_pipeline", fake_pipeline)
    monkeypatch.setattr(kc.OntoVectorClient, "stats",
                        lambda self: {"s": {"ontologies": 2, "vectors": 1000}})
    monkeypatch.setattr(kc.OntoVectorClient, "search", lambda self, kws, k, sources: {kws[0]: [
        {"label": "heart disease", "score": 0.05, "source": "s",
         "entries": [{"uri": EX + "MONDO_1", "ontology": "http://x/O1.owl/download?apikey=SECRET", "source": "s"}]}]})

    import importlib
    import app as app_module
    importlib.reload(app_module)
    from fastapi.testclient import TestClient
    with TestClient(app_module.app) as c:
        c.seen = seen
        yield c


def _wait(client, run_id):
    for _ in range(100):
        st = client.get(f"/backend/runs/{run_id}/status").json()
        if st["status"] in ("done", "error"):
            return st
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_config_and_static(client):
    cfg = client.get("/backend/config").json()
    assert cfg["index"]["online"] and cfg["index"]["labels"] == 1000
    assert [s["code"] for s in cfg["strategies"]] == ["FOO", "TNC", "SCD", "SCO"]
    assert len(cfg["scenarios"]) == 4
    assert "8019" not in str(cfg) and "localhost" not in str(cfg)  # the index URL is never exposed
    page = client.get("/")
    assert page.status_code == 200 and "KNIT Universal" in page.text


def test_run_lifecycle_and_views(client):
    r = client.post("/backend/runs", json={"keywords": ["heart", " lung ", "Heart"], "sources": ["s"], "strategy": "tnc",
                                       "bioportal_api_key": "MY-SECRET-KEY", "scenario": "rare-obo"})
    assert r.status_code == 202
    run_id = r.json()["id"]
    st = _wait(client, run_id)
    assert st["status"] == "done" and set(st["stage_seconds"]) >= {"retrieve", "rank", "extract", "merge"}
    assert client.seen["key"] == "MY-SECRET-KEY"

    p = client.get(f"/backend/runs/{run_id}").json()
    assert "MY-SECRET-KEY" not in str(p) and "bioportal_api_key" not in p["params"]
    assert p["params"]["keywords"] == ["heart", "lung"] and p["params"]["strategy"] == "TNC"
    assert p["summary"]["classes"] == 4 and p["summary"]["covered"] == 2
    assert p["needs_bioportal_key"] is True
    kw = {k["keyword"]: k for k in p["keywords"]}
    assert kw["heart"]["chosen"]["qname"] == "obo:MONDO_1" and kw["heart"]["alternatives"][0]["label"] == "cardiac thing"
    assert [o["status"] for o in p["ontologies"]] == ["used", "used"]
    assert set(p["strategies"]["by_strategy"]) == {"FOO", "TNC", "SCD", "SCO"}
    assert p["strategies"]["by_strategy"]["FOO"]["ontologies"][0] == "s|http://x/O2.owl"
    nodes = {n["id"]: n for n in p["graph"]["nodes"]}
    assert nodes[EX + "MONDO_1"]["label"] == "heart disease"  # English label preferred
    assert nodes[EX + "MONDO_1"]["matched"][0]["keyword"] == "heart"
    assert {e["kind"] for e in p["graph"]["edges"]} == {"subclass"}

    d = client.get(f"/backend/runs/{run_id}/node", params={"iri": EX + "MONDO_1"}).json()
    assert d["definitions"] == ["A disease of the heart."]
    assert d["parents"][0]["label"] == "disease" and d["matched"][0]["keyword"] == "heart"
    assert client.get(f"/backend/runs/{run_id}/node", params={"iri": "http://nope"}).status_code == 404

    t = client.get(f"/backend/runs/{run_id}/triples", params={"q": "heart"}).json()
    assert t["total"] >= 2 and all("heart" in (r["s"] + r["o"]).lower() or "heart" in r["s_iri"].lower() for r in t["rows"])
    for fmt in ("owl", "ttl", "csv", "html", "json"):
        dl = client.get(f"/backend/runs/{run_id}/download/{fmt}")
        assert dl.status_code == 200 and len(dl.content) > 100
    assert client.get(f"/backend/runs/{run_id}/download/exe").status_code == 404
    assert "@prefix" in client.get(f"/backend/runs/{run_id}/preview/ttl").text

    runs = client.get("/backend/runs").json()
    assert runs[0]["id"] == run_id and runs[0]["classes"] == 4


def test_validation_never_echoes_the_key(client):
    r = client.post("/backend/runs", json={"keywords": ["x"], "bioportal_api_key": "K" * 500})
    assert r.status_code == 422 and "KKKK" not in r.text
    assert client.post("/backend/runs", json={"keywords": ["  "]}).status_code == 422
    assert client.post("/backend/runs", json={"keywords": ["x"], "strategy": "magic"}).status_code == 422
    assert client.post("/backend/runs", json={"keywords": ["x"], "sources": ["../etc"]}).status_code == 422
    assert client.post("/backend/runs", json={"keywords": [f"k{i}" for i in range(500)]}).status_code == 422
    assert client.get("/backend/runs/../../etc/status").status_code == 404
    assert client.get("/backend/runs/abcdefabcdef/status").status_code == 404


def test_search_hides_api_keys(client):
    d = client.get("/backend/search", params={"q": "heart"}).json()
    assert d["results"][0]["similarity"] == 0.95
    assert d["results"][0]["entries"][0]["ontology"] == "O1.owl"
    assert "SECRET" not in str(d)


def test_public_error_hides_internal_details():
    import app as app_module
    msg = app_module.public_error(ValueError("failed http://127.0.0.1:8019/search_batch?apikey=abc"))
    assert "8019" not in msg and "abc" not in msg
    import requests
    assert "not reachable" in app_module.public_error(requests.ConnectionError("http://127.0.0.1:8019"))
