"""
KNIT Universal - demo web server (Demostracion2)
=================================================

FastAPI backend for the single-page demo in ../web. It reuses the KNIT Universal pipeline
(knit_core.py, synchronised from the knit_universal repository) and adds what an
interactive demo needs:

* a run queue with live progress per pipeline stage (one run at a time),
* JSON views of a result: graph (classes + hierarchy), keyword matches with alternatives,
  ontology ranking with the four criteria, what each criterion would select, triples,
* class details on demand, a search box over the semantic index, and downloads.

The storage component (OntoVector API) is internal: its URL comes from KNIT_API_URL and is
never sent to the browser. If KNIT_API_FALLBACK_URL is set, it is used while KNIT_API_URL does
not answer as an OntoVector API (checked every 30 s), e.g. a public URL behind a proxy that is
not set up yet, with the local API as fallback.

The browser talks to this server under backend/ (relative URLs), so the app can be published
under a sub-path (e.g. https://host/knit-u/) next to the OntoVector API (https://host/knit-u/api/). A BioPortal API key typed by a visitor is passed to the run that
needs it and is not stored, logged or echoed back.

Run:  uvicorn app:app --host 127.0.0.1 --port 8505   (from this folder)
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
import uuid
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import requests
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from rdflib import OWL, RDF, RDFS, Literal, URIRef

import knit_core as kc
from scenarios import SCENARIOS

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("knit_demo")

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.abspath(os.getenv("DEMO_WEB_DIR", os.path.join(HERE, "..", "web")))
RUNS_DIR = os.path.abspath(os.getenv("DEMO_RUNS_DIR", os.path.join(HERE, "..", "runs")))
MAX_RUNS = int(os.getenv("DEMO_MAX_RUNS", "20"))
MAX_KEYWORDS = int(os.getenv("DEMO_MAX_KEYWORDS", "200"))
MAX_KEYWORD_LEN = 200
VERSION = "2.0-demo"

STRATEGY_INFO = {
    "FOO": {"name": "Frequency of occurrence", "short": "Most keywords matched",
            "better": "higher", "metric": "keywords with a match in the ontology"},
    "TNC": {"name": "Total number of classes", "short": "Largest ontology",
            "better": "higher", "metric": "indexed class labels"},
    "SCD": {"name": "Semantic centroid distance", "short": "Closest in meaning",
            "better": "lower", "metric": "cosine distance between keyword and ontology centroids"},
    "SCO": {"name": "Semantic cohesion", "short": "Most compact vocabulary",
            "better": "lower", "metric": "mean Mahalanobis distance to the centroid / sqrt(N)"},
}

STAGES = ["retrieve", "rank", "extract", "merge"]

# ----------------------------------------------------------------------------- vocabulary

PREFIXES = [
    ("obo", "http://purl.obolibrary.org/obo/"),
    ("oboInOwl", "http://www.geneontology.org/formats/oboInOwl#"),
    ("rdf", str(RDF)),
    ("rdfs", str(RDFS)),
    ("owl", str(OWL)),
    ("xsd", "http://www.w3.org/2001/XMLSchema#"),
    ("skos", "http://www.w3.org/2004/02/skos/core#"),
    ("dcterms", "http://purl.org/dc/terms/"),
    ("dc", "http://purl.org/dc/elements/1.1/"),
    ("prov", "http://www.w3.org/ns/prov#"),
    ("knit", str(kc.KNIT_NS)),
    ("foaf", "http://xmlns.com/foaf/0.1/"),
    ("schema", "http://schema.org/"),
]
_LOCAL_OK = re.compile(r"[A-Za-z0-9_.\-]+")

OBO = "http://purl.obolibrary.org/obo/"
OIO = "http://www.geneontology.org/formats/oboInOwl#"
SKOS = "http://www.w3.org/2004/02/skos/core#"
DEFINITION_PREDICATES = [URIRef(OBO + "IAO_0000115"), URIRef(SKOS + "definition"),
                         URIRef("http://purl.org/dc/terms/description"),
                         URIRef("http://purl.org/dc/elements/1.1/description")]
SYNONYM_PREDICATES = [URIRef(OIO + p) for p in ("hasExactSynonym", "hasRelatedSynonym",
                                                 "hasBroadSynonym", "hasNarrowSynonym")] + [URIRef(SKOS + "altLabel")]
FRIENDLY = {
    OBO + "IAO_0000115": "definition",
    OBO + "IAO_0100001": "term replaced by",
    OBO + "IAO_0000233": "term tracker item",
    OIO + "hasDbXref": "cross-reference",
    OIO + "hasOBONamespace": "OBO namespace",
    OIO + "id": "OBO id",
    OIO + "inSubset": "in subset",
    OIO + "hasExactSynonym": "exact synonym",
    OIO + "hasRelatedSynonym": "related synonym",
    OIO + "hasBroadSynonym": "broad synonym",
    OIO + "hasNarrowSynonym": "narrow synonym",
    str(RDFS.comment): "comment",
    str(RDFS.seeAlso): "see also",
    str(OWL.deprecated): "deprecated",
    str(OWL.disjointWith): "disjoint with",
}


def qname(iri: str) -> str:
    for prefix, ns in PREFIXES:
        if iri.startswith(ns) and len(iri) > len(ns) and _LOCAL_OK.fullmatch(iri[len(ns):]):
            return f"{prefix}:{iri[len(ns):]}"
    return iri


def label_of(g, node) -> str:
    """English or untagged label first (multilingual ontologies such as hp-international)."""
    labels = list(g.objects(node, RDFS.label))
    if not labels:
        return kc._local_name(str(node))
    rank = lambda l: (0 if getattr(l, "language", None) in (None, "en") else
                      1 if str(getattr(l, "language", "") or "").startswith("en") else 2)
    return str(min(labels, key=rank))


def ontology_link(ontology: str) -> str:
    m = re.search(r"data\.bioontology\.org/ontologies/([^/?#]+)", ontology)
    if m:
        return f"https://bioportal.bioontology.org/ontologies/{m.group(1)}"
    return ontology if ontology.startswith(("http://", "https://")) else ""


def okey(key) -> str:
    return f"{key[0]}|{key[1]}"


_SECRET_RE = re.compile(r"(apikey=)[^&\s'\"]+", re.I)
_URL_RE = re.compile(r"https?://(localhost|127\.0\.0\.1|0\.0\.0\.0|[\w.-]+:\d+)\S*")


def public_error(e: Exception) -> str:
    """Error text safe to show to a visitor: no API key, no internal URLs."""
    if isinstance(e, requests.ConnectionError):
        return "The semantic index is not reachable right now. Please try again in a moment."
    if isinstance(e, requests.RequestException):
        return "The semantic index returned an error. Please try again."
    msg = str(e).splitlines()[0] if str(e) else type(e).__name__
    msg = _URL_RE.sub("<internal>", _SECRET_RE.sub(r"\1***", msg))
    return msg[:300]


# ----------------------------------------------------------------------------- runs


@dataclass
class Run:
    id: str
    params: dict
    created: float = field(default_factory=time.time)
    status: str = "queued"  # queued | running | done | error
    progress: float = 0.0
    message: str = "Waiting in the queue"
    stage: str = "queued"
    stage_started: Dict[str, float] = field(default_factory=dict)
    stage_seconds: Dict[str, float] = field(default_factory=dict)
    started: Optional[float] = None
    finished: Optional[float] = None
    error: Optional[str] = None
    result: Optional[kc.RunResult] = None
    payload: Optional[dict] = None
    files: Dict[str, str] = field(default_factory=dict)
    triples: Optional[List[tuple]] = None

    def set_stage(self, stage: str) -> None:
        now = time.time()
        if stage == self.stage:
            return
        if self.stage in self.stage_started:
            self.stage_seconds[self.stage] = round(now - self.stage_started[self.stage], 2)
        self.stage = stage
        self.stage_started[stage] = now


class RunStore:
    """In-memory runs (newest last), files under RUNS_DIR/<id>; the oldest are evicted."""

    def __init__(self, max_runs: int = MAX_RUNS):
        self.max_runs = max_runs
        self._runs: "OrderedDict[str, Run]" = OrderedDict()
        self._lock = threading.Lock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="knit-run")

    def add(self, run: Run) -> None:
        with self._lock:
            self._runs[run.id] = run
            while len(self._runs) > self.max_runs:
                old_id, old = next(iter(self._runs.items()))
                if old.status in ("queued", "running"):
                    break
                self._runs.pop(old_id)
                shutil.rmtree(os.path.join(RUNS_DIR, old_id), ignore_errors=True)

    def get(self, run_id: str) -> Run:
        if not re.fullmatch(r"[0-9a-f]{12}", run_id or ""):
            raise HTTPException(404, "Unknown run")
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            raise HTTPException(404, "This run is no longer available (the server keeps the latest runs only).")
        return run

    def all(self) -> List[Run]:
        with self._lock:
            return list(self._runs.values())

    def queue_position(self, run: Run) -> int:
        with self._lock:
            ahead = 0
            for r in self._runs.values():
                if r is run:
                    break
                if r.status in ("queued", "running"):
                    ahead += 1
            return ahead


STORE = RunStore()


def _stage_of(message: str) -> Optional[str]:
    m = message.lower()
    if m.startswith("searching"):
        return "retrieve"
    if m.startswith("ranking"):
        return "rank"
    if m.startswith("loading"):
        return "extract"
    if m.startswith("cleaning"):
        return "merge"
    return None


def execute_run(run: Run, api_key: Optional[str]) -> None:
    run.status = "running"
    run.started = time.time()
    run.message = "Starting"

    def progress(frac: float, msg: str) -> None:
        run.progress = round(min(max(frac, 0.0), 1.0) * 0.94, 3)
        run.message = msg
        stage = _stage_of(msg)
        if stage:
            run.set_stage(stage)

    p = run.params
    try:
        res = kc.run_pipeline(
            p["keywords"], p["sources"] or None, p["strategy"], p["k"], p["excluded"],
            api_url=index_url(), progress=progress, bioportal_api_key=api_key,
        )
        run.message = "Preparing the results"
        run.files = kc.export_result(res, os.path.join(RUNS_DIR, run.id))
        run.result = res
        run.payload = build_payload(run, res)
        run.set_stage("done")
        run.progress = 1.0
        run.message = "Done"
        run.status = "done"
        logger.info("Run %s finished in %.1fs: %d triples", run.id, time.time() - run.started, len(res.graph))
    except Exception as e:  # noqa: BLE001 - every failure must reach the visitor as a message
        logger.warning("Run %s failed: %s", run.id, public_error(e))
        if not isinstance(e, (requests.RequestException, ValueError, kc.OntologyLoadError)):
            logger.exception("Unexpected error in run %s", run.id)
        run.error = public_error(e)
        run.status = "error"
        run.message = "Failed"
    finally:
        api_key = None  # noqa: F841 - drop the reference as soon as possible
        run.finished = time.time()


# ----------------------------------------------------------------------------- payloads


def _cand(c: kc.Candidate, rank_pos: Dict) -> dict:
    return {
        "label": c.label, "uri": c.uri, "qname": qname(c.uri),
        "ontology_key": okey(c.key), "ontology_name": kc.short_name(c.ontology), "source": c.source,
        "similarity": round(1.0 - c.distance, 3), "rank": rank_pos.get(c.key),
    }


def graph_payload(res: kc.RunResult) -> dict:
    g = res.graph
    classes = {s for s in g.subjects(RDF.type, OWL.Class) if isinstance(s, URIRef)}
    for s, o in g.subject_objects(RDFS.subClassOf):
        if isinstance(s, URIRef) and isinstance(o, URIRef):
            classes.update((s, o))
    matched: Dict[str, list] = defaultdict(list)
    for key, cs in res.selection.items():
        for c in cs:
            matched[c.uri].append({"keyword": c.keyword, "similarity": round(1.0 - c.distance, 3),
                                   "ontology_key": okey(key)})
    nodes = []
    for c in sorted(classes, key=str):
        iri = str(c)
        nodes.append({"id": iri, "label": label_of(g, c), "qname": qname(iri),
                      "group": kc._namespace_group(iri), "matched": matched.get(iri, [])})
    edges, n_rel = [], 0
    skip = {RDF.type, RDFS.subClassOf, OWL.equivalentClass}
    for s, p, o in g:
        if not (isinstance(s, URIRef) and isinstance(o, URIRef)) or s not in classes or o not in classes or s == o:
            continue
        if p == RDFS.subClassOf:
            edges.append({"source": str(s), "target": str(o), "kind": "subclass"})
        elif p == OWL.equivalentClass:
            edges.append({"source": str(s), "target": str(o), "kind": "equivalent"})
        elif p not in skip and n_rel < 3000:
            n_rel += 1
            edges.append({"source": str(s), "target": str(o), "kind": "relation",
                          "label": FRIENDLY.get(str(p), kc._local_name(str(p)))})
    for i, e in enumerate(edges):
        e["id"] = f"e{i}"
    return {"nodes": nodes, "edges": edges}


def strategies_payload(res: kc.RunResult) -> dict:
    groups = kc.group_by_ontology(res.candidates)
    order = list(groups.keys())
    out = {}
    for s in kc.STRATEGIES:
        ranking = kc.rank_ontologies(res.stats, order, s)
        sel, unc = kc.greedy_cover(ranking, groups, res.keywords, skip=res.failed)
        out[s] = {
            "ontologies": [okey(k) for k in sel],
            "covered": len(res.keywords) - len(unc),
            "assign": {c.keyword: okey(k) for k, cs in sel.items() for c in cs},
        }
    agree = sum(1 for kw in res.keywords if len({out[s]["assign"].get(kw) for s in out}) == 1)
    return {"by_strategy": out, "agreement": agree}


def build_payload(run: Run, res: kc.RunResult) -> dict:
    g = res.graph
    rank_pos = {key: i for i, key in enumerate(res.ranking, 1)}
    chosen = {c.keyword: c for cs in res.selection.values() for c in cs}
    cands_by_kw: Dict[str, List[kc.Candidate]] = defaultdict(list)
    for c in res.candidates:
        cands_by_kw[c.keyword].append(c)

    keywords = []
    for kw in res.keywords:
        c = chosen.get(kw)
        alts = sorted(cands_by_kw.get(kw, []), key=lambda x: x.distance)
        reason = None
        if c is None:
            if not alts:
                reason = "No class label close enough in the selected repositories."
            elif all(a.key in res.failed for a in alts):
                if all(res.failed[a.key] == kc.BIOPORTAL_KEY_MISSING for a in alts):
                    reason = "Its matches are in BioPortal ontologies: a BioPortal API key is needed to download them."
                else:
                    reason = "Every ontology with a match could not be downloaded or parsed."
            else:
                reason = "Not assigned."
        keywords.append({
            "keyword": kw, "status": "covered" if c else "uncovered", "reason": reason,
            "chosen": _cand(c, rank_pos) if c else None,
            "alternatives": [_cand(a, rank_pos) for a in alts if not (c and a.key == c.key)][:12],
            "n_candidates": len(alts),
        })

    ontologies = []
    for i, key in enumerate(res.ranking, 1):
        st = res.stats[key]
        ontologies.append({
            "key": okey(key), "id": st.ontology, "name": kc.short_name(st.ontology), "source": st.source,
            "link": ontology_link(st.ontology), "rank": i, "FOO": st.FOO, "TNC": st.TNC,
            "SCO": None if st.SCO is None else round(st.SCO, 5),
            "SCD": None if st.SCD is None else round(st.SCD, 5),
            "status": "used" if key in res.selection else "failed" if key in res.failed else "candidate",
            "error": res.failed.get(key),
            "keywords": [c.keyword for c in res.selection.get(key, [])],
        })

    n_classes = len({s for s in g.subjects(RDF.type, OWL.Class) if isinstance(s, URIRef)})
    t = res.timings
    files = {fmt: {"name": os.path.basename(p), "size": os.path.getsize(p)} for fmt, p in run.files.items()}
    return {
        "id": run.id,
        "params": run.params,
        "created": run.created,
        "summary": {
            "classes": n_classes, "triples": len(g), "ontologies_used": len(res.selection),
            "keywords": len(res.keywords), "covered": len(res.keywords) - len(res.uncovered),
            "candidates": len(res.candidates), "candidate_ontologies": len(res.ranking),
            "timings": {"retrieve": round(t.get("retrieval", 0), 2), "rank": round(t.get("ranking", 0), 2),
                        "extract": round(t.get("construction", 0), 2),
                        "total": round((time.time() - run.started) if run.started else 0, 2)},
        },
        "warnings": res.warnings,
        "needs_bioportal_key": any(kc.BIOPORTAL_KEY_MISSING in w for w in res.warnings),
        "keywords": keywords,
        "ontologies": ontologies,
        "strategies": strategies_payload(res),
        "graph": graph_payload(res),
        "files": files,
    }


def run_brief(run: Run) -> dict:
    p = run.params
    s = (run.payload or {}).get("summary", {})
    return {
        "id": run.id, "created": run.created, "status": run.status, "strategy": p["strategy"],
        "sources": p["sources"], "n_keywords": len(p["keywords"]), "keywords": p["keywords"][:4],
        "scenario": p.get("scenario"), "classes": s.get("classes"), "triples": s.get("triples"),
        "ontologies_used": s.get("ontologies_used"), "covered": s.get("covered"),
    }


# ----------------------------------------------------------------------------- index API (with fallback)

API_FALLBACK_URL = os.getenv("KNIT_API_FALLBACK_URL", "").strip().rstrip("/")
_api_choice = {"t": 0.0, "url": None}
_api_lock = threading.Lock()


def _answers_as_ontovector(url: str) -> bool:
    try:
        r = requests.get(f"{url.rstrip('/')}/health", timeout=4, headers={"User-Agent": kc.USER_AGENT})
        return r.ok and "sources" in r.json()
    except Exception:  # noqa: BLE001
        return False


def index_url(max_age: float = 30.0) -> str:
    """OntoVector API to use: KNIT_API_URL, or KNIT_API_FALLBACK_URL while the first one does not answer."""
    primary = kc.API_URL.rstrip("/")
    if not API_FALLBACK_URL or API_FALLBACK_URL == primary:
        return kc.API_URL
    with _api_lock:
        if _api_choice["url"] and time.time() - _api_choice["t"] < max_age:
            return _api_choice["url"]
    url = primary if _answers_as_ontovector(primary) else API_FALLBACK_URL
    with _api_lock:
        if url != _api_choice["url"]:
            logger.warning("Index API: %s", "primary (KNIT_API_URL)" if url == primary
                           else "fallback (KNIT_API_FALLBACK_URL): KNIT_API_URL does not answer")
        _api_choice.update(t=time.time(), url=url)
    return url


def index_api_in_use() -> str:
    return "fallback" if API_FALLBACK_URL and index_url() == API_FALLBACK_URL else "primary"


# ----------------------------------------------------------------------------- index status

_status_cache = {"t": 0.0, "value": None}
_status_lock = threading.Lock()


def index_status(max_age: float = 20.0) -> dict:
    with _status_lock:
        if _status_cache["value"] is not None and time.time() - _status_cache["t"] < max_age:
            return _status_cache["value"]
    try:
        stats = kc.OntoVectorClient(index_url(), timeout=8).stats()
        sources = [{"name": n, "ontologies": (st or {}).get("ontologies"), "labels": (st or {}).get("vectors")}
                   for n, st in stats.items()]
        value = {"online": True, "sources": sources,
                 "labels": sum(s["labels"] or 0 for s in sources)}
    except Exception as e:  # noqa: BLE001
        logger.warning("Storage component unreachable: %s", e)
        value = {"online": False, "sources": [{"name": n, "ontologies": None, "labels": None}
                                              for n in ("bioportal", "obo_fundry", "w3id")], "labels": 0}
    with _status_lock:
        _status_cache.update(t=time.time(), value=value)
    return value


# ----------------------------------------------------------------------------- API


class RunRequest(BaseModel):
    keywords: List[str] = Field(..., description="One keyword per item")
    sources: List[str] = Field(default_factory=list, max_length=10)
    strategy: str = "FOO"
    k: int = Field(10, ge=1, le=50)
    excluded: List[str] = Field(default_factory=list, max_length=50)
    bioportal_api_key: Optional[str] = Field(None, max_length=200)
    scenario: Optional[str] = Field(None, max_length=40)

    @field_validator("keywords")
    @classmethod
    def _keywords(cls, v: List[str]) -> List[str]:
        out = kc.parse_keywords("\n".join(x.replace("\n", " ") for x in v if isinstance(x, str)))
        if not out:
            raise ValueError("Enter at least one keyword.")
        if len(out) > MAX_KEYWORDS:
            raise ValueError(f"At most {MAX_KEYWORDS} keywords per run.")
        if any(len(x) > MAX_KEYWORD_LEN for x in out):
            raise ValueError(f"Keywords can have at most {MAX_KEYWORD_LEN} characters.")
        return out

    @field_validator("strategy")
    @classmethod
    def _strategy(cls, v: str) -> str:
        return kc.normalise_strategy(v)

    @field_validator("sources")
    @classmethod
    def _sources(cls, v: List[str]) -> List[str]:
        out = []
        for s in v:
            s = s.strip().lower()
            if not re.fullmatch(r"[a-z0-9_\-]{1,40}", s):
                raise ValueError(f"Invalid source name '{s}'.")
            if s not in out:
                out.append(s)
        return out

    @field_validator("excluded")
    @classmethod
    def _excluded(cls, v: List[str]) -> List[str]:
        return [x.strip()[:300] for x in v if x and x.strip()]


@asynccontextmanager
async def lifespan(app: FastAPI):
    # runs live in memory: files left by a previous server process are orphans
    if os.path.isdir(RUNS_DIR):
        for name in os.listdir(RUNS_DIR):
            if re.fullmatch(r"[0-9a-f]{12}", name):
                shutil.rmtree(os.path.join(RUNS_DIR, name), ignore_errors=True)
    os.makedirs(RUNS_DIR, exist_ok=True)
    logger.info("KNIT Universal demo ready (web: %s)", WEB_DIR)
    yield
    STORE.executor.shutdown(wait=False, cancel_futures=True)


app = FastAPI(title="KNIT Universal demo", version=VERSION, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, exc: RequestValidationError):
    # never echo the submitted values back (they may include an API key)
    msgs = []
    for err in exc.errors():
        field_name = ".".join(str(x) for x in err.get("loc", [])[1:]) or "request"
        msgs.append(f"{field_name}: {str(err.get('msg', 'invalid value')).removeprefix('Value error, ')}")
    return JSONResponse({"detail": "; ".join(msgs)}, status_code=422)


@app.middleware("http")
async def _no_stale_client(request: Request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith("/backend/runs/") or request.url.path.endswith("/status"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@app.get("/backend/health")
def health():
    return {"status": "ok", "version": VERSION, "index_api": index_api_in_use()}


@app.get("/backend/config")
def config():
    status = index_status()
    return {
        "version": VERSION,
        "index": status,
        "strategies": [{"code": c, "description": d, **STRATEGY_INFO[c]} for c, d in kc.STRATEGIES.items()],
        "bioportal_server_key": bool(kc.BIOPORTAL_API_KEY),
        "max_keywords": MAX_KEYWORDS,
        "scenarios": SCENARIOS,
    }


@app.get("/backend/search")
def search(q: str = Query(..., min_length=1, max_length=MAX_KEYWORD_LEN),
           sources: str = Query("", max_length=200), k: int = Query(15, ge=1, le=40)):
    srcs = [s for s in (x.strip().lower() for x in sources.split(",")) if re.fullmatch(r"[a-z0-9_\-]{1,40}", s)]
    t0 = time.time()
    try:
        results = kc.OntoVectorClient(index_url(), timeout=30).search([q.strip()], k, srcs or None)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, public_error(e))
    rows = []
    for r in next(iter(results.values()), []):
        entries = []
        for e in r.get("entries", [])[:8]:
            onto = kc.normalise_ontology_id(e.get("ontology", ""))
            entries.append({"uri": e.get("uri"), "qname": qname(str(e.get("uri", ""))),
                            "ontology": kc.short_name(onto), "ontology_link": ontology_link(onto),
                            "source": e.get("source") or r.get("source")})
        rows.append({"label": r.get("label"), "similarity": round(1.0 - float(r.get("score", 1.0)), 3),
                     "source": r.get("source"), "entries": entries, "n_entries": len(r.get("entries", []))})
    return {"query": q, "results": rows, "seconds": round(time.time() - t0, 3)}


@app.post("/backend/runs", status_code=202)
def create_run(req: RunRequest):
    params = req.model_dump(exclude={"bioportal_api_key"})
    run = Run(id=uuid.uuid4().hex[:12], params=params)
    STORE.add(run)
    key = (req.bioportal_api_key or "").strip() or None
    STORE.executor.submit(execute_run, run, key)
    return {"id": run.id, "status": run.status}


@app.get("/backend/runs")
def list_runs():
    return [run_brief(r) for r in reversed(STORE.all())]


@app.get("/backend/runs/{run_id}/status")
def run_status(run_id: str):
    run = STORE.get(run_id)
    now = time.time()
    return {
        "id": run.id, "status": run.status, "progress": run.progress, "message": run.message,
        "stage": run.stage, "stage_seconds": run.stage_seconds,
        "stage_elapsed": round(now - run.stage_started[run.stage], 1) if run.stage in run.stage_started else 0,
        "queue_position": STORE.queue_position(run) if run.status == "queued" else 0,
        "elapsed": round((run.finished or now) - (run.started or now), 1),
        "error": run.error,
    }


@app.get("/backend/runs/{run_id}")
def run_result(run_id: str):
    run = STORE.get(run_id)
    if run.status != "done":
        raise HTTPException(409, run.error or "The run has not finished yet.")
    return run.payload


@app.get("/backend/runs/{run_id}/node")
def node_details(run_id: str, iri: str = Query(..., max_length=2000)):
    run = STORE.get(run_id)
    if run.result is None:
        raise HTTPException(409, "The run has not finished yet.")
    g = run.result.graph
    n = URIRef(iri)
    if (n, None, None) not in g and (None, None, n) not in g:
        raise HTTPException(404, "This IRI is not in the generated ontology.")

    def ref(x):
        return {"iri": str(x), "label": label_of(g, x), "qname": qname(str(x))}

    shown = {RDFS.label, RDF.type, RDFS.subClassOf, OWL.equivalentClass, *DEFINITION_PREDICATES, *SYNONYM_PREDICATES}
    labels = sorted({(str(l), getattr(l, "language", None) or "") for l in g.objects(n, RDFS.label)})
    other = []
    for p, o in sorted(g.predicate_objects(n), key=lambda po: (str(po[0]), str(po[1]))):
        if p in shown or len(other) >= 80:
            continue
        item = {"predicate": qname(str(p)), "predicate_label": FRIENDLY.get(str(p)), "value": str(o)}
        if isinstance(o, URIRef):
            item.update(iri=str(o), value=label_of(g, o) if (o, None, None) in g else qname(str(o)))
        elif isinstance(o, Literal) and o.language:
            item["lang"] = o.language
        other.append(item)
    matched = []
    for key, cs in run.result.selection.items():
        for c in cs:
            if c.uri == iri:
                matched.append({"keyword": c.keyword, "similarity": round(1.0 - c.distance, 3),
                                "ontology": kc.short_name(key[1]), "source": key[0], "label": c.label})
    return {
        "iri": iri, "qname": qname(iri), "label": label_of(g, n),
        "labels": [{"value": v, "lang": lang} for v, lang in labels][:12],
        "group": kc._namespace_group(iri),
        "types": [qname(str(t)) for t in g.objects(n, RDF.type)],
        "definitions": [str(o) for p in DEFINITION_PREDICATES for o in g.objects(n, p)][:4],
        "synonyms": sorted({str(o) for p in SYNONYM_PREDICATES for o in g.objects(n, p)})[:20],
        "parents": [ref(o) for o in g.objects(n, RDFS.subClassOf) if isinstance(o, URIRef)],
        "children": [ref(s) for s in g.subjects(RDFS.subClassOf, n) if isinstance(s, URIRef)][:50],
        "equivalents": [ref(o) for o in set(g.objects(n, OWL.equivalentClass)) | set(g.subjects(OWL.equivalentClass, n))
                        if isinstance(o, URIRef)],
        "other": other,
        "n_triples": sum(1 for _ in g.triples((n, None, None))),
        "matched": matched,
    }


@app.get("/backend/runs/{run_id}/triples")
def run_triples(run_id: str, q: str = Query("", max_length=200),
                offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
    run = STORE.get(run_id)
    if run.result is None:
        raise HTTPException(409, "The run has not finished yet.")
    if run.triples is None:
        rows = []
        for s, p, o in run.result.graph:
            rows.append((qname(str(s)), qname(str(p)),
                         qname(str(o)) if isinstance(o, URIRef) else str(o),
                         str(s), str(o) if isinstance(o, URIRef) else None, isinstance(o, Literal)))
        rows.sort(key=lambda r: (r[0], r[1], r[2]))
        run.triples = rows
    rows = run.triples
    if q.strip():
        needle = q.strip().lower()
        rows = [r for r in rows if needle in r[0].lower() or needle in r[1].lower() or needle in r[2].lower()
                or needle in r[3].lower() or (r[4] and needle in r[4].lower())]
    page = rows[offset: offset + limit]
    return {"total": len(rows), "offset": offset, "rows": [
        {"s": r[0], "p": r[1], "o": r[2], "s_iri": r[3], "o_iri": r[4], "literal": r[5]} for r in page]}


_MEDIA = {"owl": "application/rdf+xml", "ttl": "text/turtle", "csv": "text/csv",
          "html": "text/html", "json": "application/json"}
_EXT = {"owl": "owl", "ttl": "ttl", "csv": "csv", "html": "html", "json": "json"}


@app.get("/backend/runs/{run_id}/download/{fmt}")
def download(run_id: str, fmt: str):
    run = STORE.get(run_id)
    if fmt not in _MEDIA or fmt not in run.files:
        raise HTTPException(404, "Unknown format")
    name = f"knit_{run.params.get('scenario') or 'ontology'}_{run.params['strategy']}_{run.id[:6]}.{_EXT[fmt]}"
    return FileResponse(run.files[fmt], media_type=_MEDIA[fmt], filename=name)


@app.get("/backend/runs/{run_id}/preview/ttl", response_class=PlainTextResponse)
def preview_ttl(run_id: str, lines: int = Query(150, ge=10, le=2000)):
    run = STORE.get(run_id)
    if "ttl" not in run.files:
        raise HTTPException(409, "The run has not finished yet.")
    out = []
    with open(run.files["ttl"], encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i >= lines:
                out.append(f"# … truncated: download the full file ({os.path.getsize(run.files['ttl']):,} bytes)\n")
                break
            out.append(line)
    return "".join(out)


# static single-page app (mounted last so that /backend/* wins)
if os.path.isdir(WEB_DIR):
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
