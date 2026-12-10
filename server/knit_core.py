"""
KNIT Universal - core pipeline (no user interface)
==================================================

keywords --> semantic retrieval (OntoVector API) --> ontology ranking (FOO/TNC/SCD/SCO)
         --> greedy keyword cover --> fragment extraction + enrichment --> cleaning --> OWL

The graph-construction functions (``get_class_info_local``, ``enrich_*``, ``remove_*``,
``clean_ontology``) are kept as in the original implementation so that results stay
comparable with the published experiments.

Configuration (environment variables)
-------------------------------------
KNIT_API_URL            OntoVector Search API              (default: http://localhost:8019)
BIOPORTAL_API_KEY       needed to download BioPortal ontologies
KNIT_CACHE_DIR          downloaded ontologies               (default: ~/.cache/knit_universal)
KNIT_GRAPH_CACHE_SIZE   parsed ontologies kept in memory    (default: 8)
KNIT_MAX_ONTOLOGY_MB    skip larger downloads               (default: 2048)
KNIT_HTTP_TIMEOUT       read timeout in seconds             (default: 600)
KNIT_STORE              auto | oxigraph | memory            (default: auto = Oxigraph if installed)
"""

from __future__ import annotations

import argparse
import datetime as _dt
import gzip
import hashlib
import html
import io
import json
import logging
import os
import re
import shutil
import tempfile
import time
import zipfile
from collections import OrderedDict, defaultdict
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import pandas as pd
import requests
from rdflib import OWL, RDF, RDFS, BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, XSD

logger = logging.getLogger("knit_universal")
# rdflib logs a full traceback for every malformed typed literal in source ontologies
logging.getLogger("rdflib.term").setLevel(logging.ERROR)

# ----------------------------
# Configuration
# ----------------------------

API_URL = os.getenv("KNIT_API_URL", "http://localhost:8019")
BIOPORTAL_API_KEY = os.getenv("BIOPORTAL_API_KEY", "")
CACHE_DIR = os.path.expanduser(os.getenv("KNIT_CACHE_DIR", "~/.cache/knit_universal"))
GRAPH_CACHE_SIZE = int(os.getenv("KNIT_GRAPH_CACHE_SIZE", "8"))
MAX_ONTOLOGY_MB = float(os.getenv("KNIT_MAX_ONTOLOGY_MB", "2048"))
HTTP_TIMEOUT = float(os.getenv("KNIT_HTTP_TIMEOUT", "600"))
STORE_BACKEND = os.getenv("KNIT_STORE", "auto").lower()  # auto | oxigraph | memory
USER_AGENT = "KNIT-Universal/2.0 (+https://github.com/rorevello/knit_universal)"

PROV = Namespace("http://www.w3.org/ns/prov#")
KNIT_NS = Namespace("https://github.com/rorevello/knit_universal#")

# Ranking strategies, named as in the paper. Legacy names are still accepted.
STRATEGIES: "OrderedDict[str, str]" = OrderedDict(
    [
        ("FOO", "Frequency of occurrence: ontologies matching more keywords first"),
        ("TNC", "Total number of classes: larger ontologies first"),
        ("SCD", "Semantic centroid distance: ontologies closest to the keywords first"),
        ("SCO", "Semantic cohesion: ontologies with the most compact label space first"),
    ]
)
LEGACY_STRATEGIES = {"knit": "FOO", "nc": "TNC", "centroid": "SCD", "dsrc": "SCO"}


def normalise_strategy(name: str) -> str:
    key = (name or "FOO").strip()
    if key.upper() in STRATEGIES:
        return key.upper()
    if key.lower() in LEGACY_STRATEGIES:
        return LEGACY_STRATEGIES[key.lower()]
    raise ValueError(f"Unknown strategy '{name}'. Use one of {', '.join(STRATEGIES)}")


# ----------------------------
# Data classes
# ----------------------------

OntoKey = Tuple[str, str]  # (source, ontology id)


@dataclass
class Candidate:
    keyword: str
    label: str
    uri: str
    ontology: str
    source: str
    distance: float

    @property
    def key(self) -> OntoKey:
        return (self.source, self.ontology)


@dataclass
class OntologyStats:
    source: str
    ontology: str
    FOO: int = 0
    TNC: Optional[int] = None
    SCO: Optional[float] = None  # DSRC (lower = more cohesive)
    SCD: Optional[float] = None  # cosine distance keyword centroid <-> ontology centroid
    status: str = ""

    @property
    def key(self) -> OntoKey:
        return (self.source, self.ontology)


@dataclass
class RunResult:
    keywords: List[str]
    sources: List[str]
    strategy: str
    k: int
    excluded: List[str]
    candidates: List[Candidate]
    stats: Dict[OntoKey, OntologyStats]
    ranking: List[OntoKey]
    selection: "OrderedDict[OntoKey, List[Candidate]]"
    uncovered: List[str]
    graph: Graph
    failed: Dict[OntoKey, str] = field(default_factory=dict)
    timings: Dict[str, float] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


# ----------------------------
# Helpers
# ----------------------------

_DOWNLOAD_SUFFIX = re.compile(r"/download(\?.*)?$")


def normalise_ontology_id(ontology: str) -> str:
    return _DOWNLOAD_SUFFIX.sub("", (ontology or "").strip())


def short_name(ontology: str) -> str:
    """Human-friendly name for an ontology id/URL."""
    o = normalise_ontology_id(ontology).rstrip("/")
    m = re.search(r"data\.bioontology\.org/ontologies/([^/?#]+)", o)
    if m:
        return m.group(1)
    path = urlparse(o).path.rstrip("/")
    last = path.rsplit("/", 1)[-1] if path else urlparse(o).netloc
    if last.lower() in ("ontology.owl", "ontology.ttl", "ontology.rdf", "index.owl", "ontology"):
        parts = [p for p in path.split("/") if p]
        last = "/".join(parts[-2:]) if len(parts) >= 2 else urlparse(o).netloc
    return last or o


def parse_keywords(text: str) -> List[str]:
    seen, out = set(), []
    for line in (text or "").splitlines():
        kw = line.strip()
        if kw and kw.lower() not in seen:
            seen.add(kw.lower())
            out.append(kw)
    return out


def parse_list(text: str) -> List[str]:
    return [l.strip() for l in (text or "").replace(",", "\n").splitlines() if l.strip()]


def _is_excluded(ontology: str, excluded: Sequence[str]) -> bool:
    o = normalise_ontology_id(ontology).rstrip("/").lower()
    for ex in excluded:
        e = normalise_ontology_id(ex).rstrip("/").lower()
        if e and (o == e or short_name(o).lower() == e or o.endswith("/" + e)):
            return True
    return False


# ----------------------------
# OntoVector API client
# ----------------------------


class OntoVectorClient:
    def __init__(self, base_url: str = API_URL, timeout: float = 300):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT

    def _get(self, path: str, **params):
        r = self.session.get(f"{self.base_url}{path}", params=params, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, payload: dict):
        r = self.session.post(f"{self.base_url}{path}", json=payload, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def sources(self) -> List[str]:
        return list(self._get("/sources"))

    def stats(self) -> Dict[str, dict]:
        try:
            return self._get("/stats")
        except requests.HTTPError:
            return {s: {} for s in self.sources()}

    def search(self, keywords: List[str], k: int, sources: Optional[List[str]]) -> Dict[str, list]:
        source_param = ",".join(sources) if sources else None
        try:
            data = self._post("/search_batch", {"queries": keywords, "k": k, "source": source_param})
            return {resp["query"]: resp["results"] for resp in data["responses"]}
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code not in (404, 405):
                raise
        # Fallback for the original API (one source per call, no batch endpoint)
        out: Dict[str, list] = {}
        for kw in keywords:
            results = []
            for src in sources or [None]:
                params = {"query": kw, "k": k}
                if src:
                    params["source"] = src
                results.extend(self._get("/search", **params).get("results", []))
            results.sort(key=lambda r: r.get("score", 1.0))
            out[kw] = results[:k]
        return out

    def metrics(self, keys: Iterable[OntoKey], keywords: List[str]) -> Dict[OntoKey, dict]:
        keys = list(keys)
        if not keys:
            return {}
        payload = {
            "ontologies": [{"source": s, "ontology": o} for s, o in keys],
            "keywords": keywords,
        }
        try:
            data = self._post("/ontology_metrics", payload)
            return {(m["source"], normalise_ontology_id(m["ontology"])): m for m in data}
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code not in (404, 405):
                raise
        # Fallback for the original API: no keyword-centroid distance available server-side
        out = {}
        for s, o in keys:
            m = self._get("/dsr_class", source=s, ontology=o)
            m["centroid_distance"] = None
            out[(s, o)] = m
        return out


# ----------------------------
# Retrieval, ranking and selection
# ----------------------------


def collect_candidates(
    results: Dict[str, list], keywords: List[str], excluded: Sequence[str] = ()
) -> List[Candidate]:
    """One candidate per (keyword, ontology): the best-scoring class of that ontology."""
    cands: List[Candidate] = []
    for kw in keywords:
        seen: set = set()
        for res in results.get(kw, []):
            for e in res.get("entries", []):
                uri = str(e.get("uri", ""))
                if not uri.startswith(("http://", "https://")):
                    continue  # CURIEs / local ids cannot be dereferenced in the source graph
                onto = normalise_ontology_id(e.get("ontology", ""))
                if not onto or _is_excluded(onto, excluded):
                    continue
                src = e.get("source") or res.get("source") or ""
                if (src, onto) in seen:
                    continue
                seen.add((src, onto))
                cands.append(Candidate(kw, res.get("label", ""), uri, onto, src, float(res.get("score", 1.0))))
    return cands


def group_by_ontology(cands: List[Candidate]) -> "OrderedDict[OntoKey, List[Candidate]]":
    """Ontology -> candidates, keeping a URI only once per ontology (as in the original KNIT)."""
    groups: "OrderedDict[OntoKey, List[Candidate]]" = OrderedDict()
    for c in cands:
        lst = groups.setdefault(c.key, [])
        if c.uri not in {x.uri for x in lst}:
            lst.append(c)
    return groups


def rank_ontologies(stats: Dict[OntoKey, OntologyStats], order: List[OntoKey], strategy: str) -> List[OntoKey]:
    """Stable sort: ties keep retrieval order, ontologies without a value go last."""
    strategy = normalise_strategy(strategy)
    inf = float("inf")
    if strategy == "FOO":
        key = lambda k: -stats[k].FOO
    elif strategy == "TNC":
        key = lambda k: (stats[k].TNC is None, -(stats[k].TNC or 0))
    elif strategy == "SCO":
        key = lambda k: (stats[k].SCO is None, stats[k].SCO if stats[k].SCO is not None else inf)
    else:  # SCD
        key = lambda k: (stats[k].SCD is None, stats[k].SCD if stats[k].SCD is not None else inf)
    return sorted(order, key=key)


def greedy_cover(
    ranking: List[OntoKey], groups: Dict[OntoKey, List[Candidate]], keywords: List[str],
    skip: Iterable[OntoKey] = (),
) -> Tuple["OrderedDict[OntoKey, List[Candidate]]", List[str]]:
    """Walk the ranking and assign each keyword to the first ontology that covers it."""
    skip = set(skip)
    selection: "OrderedDict[OntoKey, List[Candidate]]" = OrderedDict()
    covered: set = set()
    target = set(keywords)
    for key in ranking:
        if key in skip:
            continue
        for c in groups.get(key, []):
            if c.keyword not in covered:
                selection.setdefault(key, []).append(c)
                covered.add(c.keyword)
        if covered >= target:
            break
    return selection, [k for k in keywords if k not in covered]


# ----------------------------
# Ontology download & parsing (with caches)
# ----------------------------


class OntologyLoadError(Exception):
    pass


BIOPORTAL_KEY_MISSING = "a BioPortal API key is needed to download it"


def download_urls(source: str, ontology: str, api_key: Optional[str] = None) -> List[Tuple[str, dict]]:
    """Candidate (url, params) pairs to fetch an ontology, most preferred first.

    BioPortal downloads use ``api_key`` (e.g. typed by the user in the web interface) or, if
    it is empty, the BIOPORTAL_API_KEY environment variable. The key never takes part in the
    cache path, so an ontology downloaded once is served from disk even without a key.
    """
    onto = normalise_ontology_id(ontology)
    if "data.bioontology.org/ontologies/" in onto:
        key = (api_key or "").strip() or BIOPORTAL_API_KEY
        base = onto.rstrip("/") + "/download"
        return [(base, {"apikey": key}),
                (base, {"apikey": key, "download_format": "rdf"})]
    if "obolibrary.org/obo/" in onto and onto.endswith(".obo"):
        owl = re.sub(r"\.obo$", ".owl", onto)
        return [(owl, {}), (onto, {})]
    return [(onto, {})]


def _cache_path(url: str, params: dict) -> str:
    safe = {k: v for k, v in params.items() if k != "apikey"}
    h = hashlib.sha1((url + json.dumps(safe, sort_keys=True)).encode()).hexdigest()[:20]
    return os.path.join(CACHE_DIR, "ontologies", h)


def fetch_ontology_file(url: str, params: dict) -> str:
    """Download once to the on-disk cache; returns the local path (decompressed)."""
    path = _cache_path(url, params)
    if os.path.exists(path):
        return path
    if "apikey" in params and not params["apikey"]:
        raise OntologyLoadError(BIOPORTAL_KEY_MISSING)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if url.startswith("file://") or os.path.exists(url):
        shutil.copyfile(url.replace("file://", ""), path)
        return path

    max_bytes = MAX_ONTOLOGY_MB * 1024 * 1024
    tmp = path + ".part"
    with requests.get(
        url, params=params, stream=True, timeout=(30, HTTP_TIMEOUT), allow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "application/rdf+xml, text/turtle;q=0.9, */*;q=0.5"},
    ) as r:
        r.raise_for_status()
        size = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                size += len(chunk)
                if size > max_bytes:
                    f.close()
                    os.remove(tmp)
                    raise OntologyLoadError(f"larger than KNIT_MAX_ONTOLOGY_MB={MAX_ONTOLOGY_MB:g}")
                f.write(chunk)

    with open(tmp, "rb") as f:
        magic = f.read(4)
    if magic[:2] == b"\x1f\x8b":  # gzip
        with gzip.open(tmp, "rb") as src, open(path, "wb") as dst:
            shutil.copyfileobj(src, dst)
        os.remove(tmp)
    elif magic == b"PK\x03\x04":  # zip: keep the largest ontology-looking member
        with zipfile.ZipFile(tmp) as z:
            members = [m for m in z.infolist() if not m.is_dir()]
            pref = [m for m in members if m.filename.lower().endswith((".owl", ".rdf", ".ttl", ".nt", ".xml", ".jsonld", ".obo"))]
            member = max(pref or members, key=lambda m: m.file_size)
            with z.open(member) as src, open(path, "wb") as dst:
                shutil.copyfileobj(src, dst)
        os.remove(tmp)
    else:
        os.replace(tmp, path)
    return path


def sniff_format(path: str) -> Optional[str]:
    with open(path, "rb") as f:
        head = f.read(8192).decode("utf-8", errors="ignore").lstrip("﻿ \t\r\n")
    low = head.lower()
    if low.startswith(("<!doctype html", "<html")) or "<html" in low[:300]:
        return "html"  # e.g. a landing page or login wall instead of the ontology
    if head.startswith(("{", "[")):
        return "json-ld"
    if "<rdf:rdf" in low or ("<?xml" in low and "owl:ontology" in low):
        return "xml"
    if "<ontology" in low and 'xmlns="http://www.w3.org/2002/07/owl#"' in low:
        return "owlxml"  # OWL/XML: not supported by rdflib
    if low.startswith("format-version:") or "\n[term]" in low:
        return "obo"  # not supported by rdflib
    if low.startswith(("prefix(", "ontology(")):
        return "ofn"  # OWL functional syntax: not supported
    if "@prefix" in low or "@base" in low or low.startswith("prefix "):
        return "turtle"
    if head.startswith("<http") and " .\n" in head:
        return "nt"
    if "<?xml" in low:
        return "xml"
    return None


_OXIGRAPH_FORMATS = {"xml": "RDF_XML", "turtle": "TURTLE", "nt": "N_TRIPLES",
                     "json-ld": "JSON_LD", "n3": "N3", "trig": "TRIG"}


def _oxigraph_available() -> bool:
    if STORE_BACKEND == "memory":
        return False
    try:
        import oxrdflib  # noqa: F401
        import pyoxigraph  # noqa: F401
        return True
    except ImportError:
        if STORE_BACKEND == "oxigraph":
            logger.warning("KNIT_STORE=oxigraph but pyoxigraph/oxrdflib are not installed; using memory")
        return False


def load_with_oxigraph(path: str, fmt: str, base_iri: Optional[str] = None) -> Graph:
    """Parse once into an on-disk Oxigraph store next to the cached file, then open it
    read-only. Re-opening a store takes ~0.1 s instead of minutes of rdflib parsing."""
    import pyoxigraph as ox
    from oxrdflib import OxigraphStore
    from rdflib.graph import DATASET_DEFAULT_GRAPH_ID

    db, marker = path + ".oxigraph", path + ".oxigraph.complete"
    if not os.path.exists(marker):
        shutil.rmtree(db, ignore_errors=True)
        store = ox.Store(db)
        store.bulk_load(path=path, format=getattr(ox.RdfFormat, _OXIGRAPH_FORMATS[fmt]),
                        base_iri=base_iri, lenient=True)
        store.flush()
        del store  # releases the write lock before re-opening read-only
        open(marker, "w").close()
    store = ox.Store.read_only(db)
    if next(iter(store.quads_for_pattern(None, None, None)), None) is None:
        raise OntologyLoadError("empty graph")
    # NB: len() on this graph scans every triple from Python; avoid it on large ontologies
    return Graph(store=OxigraphStore(store=store), identifier=DATASET_DEFAULT_GRAPH_ID)


def parse_ontology_file(path: str, base_iri: Optional[str] = None) -> Graph:
    fmt = sniff_format(path)
    if fmt == "html":
        raise OntologyLoadError("the URL returned an HTML page, not an ontology")
    if fmt in ("owlxml", "obo", "ofn"):
        raise OntologyLoadError(f"unsupported serialisation ({fmt})")
    if fmt in _OXIGRAPH_FORMATS and _oxigraph_available():
        try:
            return load_with_oxigraph(path, fmt, base_iri)
        except Exception as e:  # stricter parser: fall back to rdflib in memory
            logger.info("Oxigraph could not load %s (%s); falling back to rdflib", os.path.basename(path), e)
            shutil.rmtree(path + ".oxigraph", ignore_errors=True)
    formats = ([fmt] if fmt else []) + [f for f in ("xml", "turtle", "nt", "json-ld", "n3", "trig") if f != fmt]
    last = None
    for f in formats:
        g = Graph()
        try:
            g.parse(path, format=f)
            if len(g):
                return g
        except Exception as e:  # try next format
            last = e
    raise OntologyLoadError(f"could not parse ({last})")


def _short_error(e: Exception) -> str:
    """One-line, user-facing description of a download/parse error."""
    if isinstance(e, requests.HTTPError) and e.response is not None:
        host = urlparse(e.response.url).netloc
        if host == "data.bioontology.org" and e.response.status_code in (401, 403):
            return f"BioPortal rejected the API key (HTTP {e.response.status_code})"
        return f"HTTP {e.response.status_code} from {host}"
    if isinstance(e, requests.ConnectionError):
        return "host unreachable"
    if isinstance(e, requests.Timeout):
        return "download timed out"
    msg = str(e).splitlines()[0] if str(e) else type(e).__name__
    msg = re.sub(r"(apikey=)[^&\s'\"]+", r"\1***", msg)  # never show an API key
    return msg if len(msg) <= 140 else msg[:137] + "..."


class GraphCache:
    """Small LRU cache of parsed ontologies (parsing large ontologies is the slow step)."""

    def __init__(self, size: int = GRAPH_CACHE_SIZE):
        self.size = size
        self._data: "OrderedDict[OntoKey, Graph]" = OrderedDict()

    def get(self, key: OntoKey, api_key: Optional[str] = None) -> Graph:
        if key in self._data:
            self._data.move_to_end(key)
            return self._data[key]
        g = self._load(key, api_key)
        if self.size > 0:
            self._data[key] = g
            while len(self._data) > self.size:
                self._data.popitem(last=False)
        return g

    @staticmethod
    def _load(key: OntoKey, api_key: Optional[str] = None) -> Graph:
        source, ontology = key
        errors = []
        for url, params in download_urls(source, ontology, api_key):
            try:
                t0 = time.time()
                path = fetch_ontology_file(url, params)
                g = parse_ontology_file(path, base_iri=url)
                logger.info("Loaded %s (%s) in %.1fs", short_name(ontology),
                            type(g.store).__name__, time.time() - t0)
                return g
            except Exception as e:
                errors.append(_short_error(e))
                # a cached-but-unparseable file is removed so the next variant / retry is clean
                p = _cache_path(url, params)
                if isinstance(e, OntologyLoadError) and os.path.exists(p):
                    os.remove(p)
                    shutil.rmtree(p + ".oxigraph", ignore_errors=True)
                    if os.path.exists(p + ".oxigraph.complete"):
                        os.remove(p + ".oxigraph.complete")
        raise OntologyLoadError("; ".join(dict.fromkeys(errors)))  # same error once


GRAPH_CACHE = GraphCache()


# ----------------------------
# Graph construction (original KNIT Universal functions)
# ----------------------------

_class_warnings: List[str] = []


def get_class_info_local(graph: Graph, class_uri) -> Graph:
    result_graph = Graph()
    class_ref = URIRef(class_uri)
    count = 0
    label = next(graph.objects(class_ref, RDFS.label), None)
    if label:
        result_graph.add((class_ref, RDFS.label, label))
    if (class_ref, RDF.type, OWL.Class) in graph:
        result_graph.add((class_ref, RDF.type, OWL.Class))
    for p, o in graph.predicate_objects(subject=class_ref):
        result_graph.add((class_ref, p, o))
        count += 1
        if isinstance(o, URIRef):
            for pp, oo in graph.predicate_objects(subject=o):
                result_graph.add((o, pp, oo))
            if (o, RDF.type, OWL.Class) in graph:
                result_graph.add((o, RDF.type, OWL.Class))
            lbl = next(graph.objects(o, RDFS.label), None)
            if lbl:
                result_graph.add((o, RDFS.label, lbl))
    for s, p in graph.subject_predicates(object=class_ref):
        if isinstance(s, URIRef) and (s, RDF.type, OWL.ObjectProperty) in graph:
            result_graph.add((s, p, class_ref))
            count += 1
            for pp, oo in graph.predicate_objects(subject=s):
                result_graph.add((s, pp, oo))
    for rel in (OWL.equivalentClass, OWL.disjointWith, OWL.complementOf):
        for _, _, related in graph.triples((class_ref, rel, None)):
            if not isinstance(related, URIRef):
                continue
            uri_str = str(related).strip()
            if not uri_str or uri_str.startswith("http://org.semanticweb.owlapi/error#"):
                _class_warnings.append(f"{rel} of {class_ref} points to an error/empty node")
                continue
            result_graph.add((class_ref, rel, related))
            result_graph.add((related, RDF.type, OWL.Class))
            lbl = next(graph.objects(related, RDFS.label), None)
            if lbl:
                result_graph.add((related, RDFS.label, lbl))
            for pp, oo in graph.predicate_objects(subject=related):
                result_graph.add((related, pp, oo))
    return result_graph if count > 0 else Graph()


def enrich_class_and_ancestors(class_uri, source_graph: Graph, result_graph: Graph, visited=None) -> None:
    """Class + rdfs:subClassOf ancestors up to the root (iterative, cycle-safe)."""
    visited = set() if visited is None else visited
    stack = [URIRef(class_uri)]
    while stack:
        ref = stack.pop()
        if ref in visited:
            continue
        visited.add(ref)
        result_graph += get_class_info_local(source_graph, ref)
        for parent in source_graph.objects(ref, RDFS.subClassOf):
            if isinstance(parent, URIRef):
                stack.append(parent)


def enrich_missing_classes(graph: Graph, source_graph: Graph) -> int:
    enriched = 0
    for cls in set(graph.subjects(RDF.type, OWL.Class)):
        if not any(graph.objects(cls, RDFS.label)) or not any(graph.predicate_objects(cls)):
            for p, o in source_graph.predicate_objects(cls):
                graph.add((cls, p, o))
            lbl = next(source_graph.objects(cls, RDFS.label), None)
            if lbl:
                graph.add((cls, RDFS.label, lbl))
            if (cls, RDF.type, OWL.Class) in source_graph:
                graph.add((cls, RDF.type, OWL.Class))
            enriched += 1
    return enriched


def remove_empty_property_chains(graph: Graph) -> Graph:
    to_remove = []
    for s, p, o in graph.triples((None, OWL.propertyChainAxiom, None)):
        if o == RDF.nil or not list(graph.objects(o, RDF.first)):
            to_remove.append((s, p, o))
    for s, p, o in to_remove:
        graph.remove((s, p, o))
        current = o
        while current and current != RDF.nil:
            for pred, obj in list(graph.predicate_objects(current)):
                graph.remove((current, pred, obj))
            rest = list(graph.objects(current, RDF.rest))
            current = rest[0] if rest else None
    return graph


def remove_all_blank_nodes(graph: Graph) -> Graph:
    blanks = {n for n in graph.all_nodes() if isinstance(n, BNode)}
    for b in blanks:
        for t in list(graph.triples((b, None, None))) + list(graph.triples((None, None, b))):
            graph.remove(t)
    return graph


def clean_ontology(graph: Graph) -> Graph:
    to_rm_cls = set()
    for cls in graph.subjects(RDF.type, OWL.Class):
        if str(cls).startswith("http://org.semanticweb.owlapi/error#") or not list(graph.predicate_objects(cls)):
            to_rm_cls.add(cls)
    for cls in to_rm_cls:
        graph.remove((cls, None, None))
    to_rm_prop = {p for p in graph.subjects(RDF.type, RDF.Property) if not list(graph.predicate_objects(p))}
    for p in to_rm_prop:
        graph.remove((p, None, None))
    return graph


def add_ontology_header(graph: Graph, result: "RunResult", iri: Optional[str] = None) -> URIRef:
    """owl:Ontology node with provenance (sources, strategy, keywords, reused ontologies)."""
    now = _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)
    onto = URIRef(iri or f"https://w3id.org/knit-universal/generated/{now.strftime('%Y%m%dT%H%M%SZ')}")
    graph.bind("dcterms", DCTERMS)
    graph.bind("prov", PROV)
    graph.bind("knit", KNIT_NS)
    graph.add((onto, RDF.type, OWL.Ontology))
    graph.add((onto, DCTERMS.title, Literal("Ontology generated with KNIT Universal", lang="en")))
    graph.add((onto, DCTERMS.created, Literal(now.isoformat(), datatype=XSD.dateTime)))
    graph.add((onto, DCTERMS.description, Literal(
        f"Built from {len(result.keywords)} keywords with strategy {result.strategy} over "
        f"source(s): {', '.join(result.sources) or 'all'}. Reused classes keep their original IRIs.",
        lang="en",
    )))
    graph.add((onto, PROV.wasGeneratedBy, URIRef("https://github.com/rorevello/knit_universal")))
    graph.add((onto, KNIT_NS.strategy, Literal(result.strategy)))
    for kw in result.keywords:
        graph.add((onto, KNIT_NS.keyword, Literal(kw)))
    for (_, o) in result.selection:
        graph.add((onto, DCTERMS.source, URIRef(o)))
    return onto


# ----------------------------
# Pipeline
# ----------------------------

ProgressCb = Callable[[float, str], None]


def _noop(_: float, __: str) -> None:
    pass


def compute_stats(
    client: OntoVectorClient, groups: Dict[OntoKey, List[Candidate]], keywords: List[str]
) -> Dict[OntoKey, OntologyStats]:
    stats = {k: OntologyStats(source=k[0], ontology=k[1], FOO=len(v)) for k, v in groups.items()}
    for key, m in client.metrics(groups.keys(), keywords).items():
        st = stats.get(key)
        if st is None:
            continue
        st.TNC = m.get("Nc")
        st.SCO = m.get("DSRC")
        st.SCD = m.get("centroid_distance")
        st.status = m.get("status", "")
    return stats


def run_pipeline(
    keywords: List[str],
    sources: Optional[List[str]] = None,
    strategy: str = "FOO",
    k: int = 10,
    excluded: Sequence[str] = (),
    api_url: str = API_URL,
    progress: ProgressCb = _noop,
    graph_cache: GraphCache = GRAPH_CACHE,
    bioportal_api_key: Optional[str] = None,
) -> RunResult:
    """Run the whole pipeline. ``bioportal_api_key`` overrides BIOPORTAL_API_KEY for this run."""
    strategy = normalise_strategy(strategy)
    keywords = parse_keywords("\n".join(keywords))
    if not keywords:
        raise ValueError("Please provide at least one keyword.")
    client = OntoVectorClient(api_url)
    timings: Dict[str, float] = {}
    warnings: List[str] = []
    _class_warnings.clear()

    # 1) semantic retrieval
    progress(0.05, f"Searching {len(keywords)} keywords in the vector index")
    t0 = time.time()
    results = client.search(keywords, k, sources or None)
    cands = collect_candidates(results, keywords, excluded)
    groups = group_by_ontology(cands)
    timings["retrieval"] = time.time() - t0

    # 2) ontology metrics + ranking
    progress(0.15, f"Ranking {len(groups)} candidate ontologies ({strategy})")
    t0 = time.time()
    stats = compute_stats(client, groups, keywords)
    ranking = rank_ontologies(stats, list(groups.keys()), strategy)
    timings["ranking"] = time.time() - t0

    # 3) selection + fragment extraction. If an ontology cannot be loaded, the
    #    keywords it covered are re-assigned to the next ontologies in the ranking.
    t0 = time.time()
    failed: Dict[OntoKey, str] = {}
    need_key: List[str] = []  # BioPortal ontologies skipped because no API key was given
    done: Dict[OntoKey, set] = defaultdict(set)
    knit_graph = Graph()
    while True:
        selection, uncovered = greedy_cover(ranking, groups, keywords, skip=failed)
        pending = [(key, [c for c in cs if c.uri not in done[key]]) for key, cs in selection.items()]
        pending = [(key, cs) for key, cs in pending if cs]
        if not pending:
            break
        restart = False
        for i, (key, cs) in enumerate(pending):
            progress(0.25 + 0.6 * i / max(1, len(pending)), f"Loading {short_name(key[1])} ({key[0]})")
            try:
                g = graph_cache.get(key, api_key=bioportal_api_key)
            except Exception as e:
                failed[key] = str(e)
                if str(e) == BIOPORTAL_KEY_MISSING:
                    need_key.append(short_name(key[1]))
                else:
                    warnings.append(f"Could not load {short_name(key[1])} ({key[0]}): {e}")
                restart = True
                break
            for c in cs:
                enrich_class_and_ancestors(c.uri, g, knit_graph)
                enrich_missing_classes(knit_graph, g)
                done[key].add(c.uri)
        if not restart:
            break
    timings["construction"] = time.time() - t0
    if need_key:
        shown = ", ".join(need_key[:5]) + (f" and {len(need_key) - 5} more" if len(need_key) > 5 else "")
        warnings.insert(0, f"{len(need_key)} BioPortal {'ontology was' if len(need_key) == 1 else 'ontologies were'} "
                           f"skipped ({shown}): {BIOPORTAL_KEY_MISSING}")

    # 4) cleaning
    progress(0.9, "Cleaning the merged graph")
    knit_graph = remove_empty_property_chains(knit_graph)
    knit_graph = remove_all_blank_nodes(knit_graph)
    knit_graph = clean_ontology(knit_graph)

    if _class_warnings:
        warnings.append(f"{len(_class_warnings)} malformed axioms skipped during enrichment")

    result = RunResult(
        keywords=keywords, sources=list(sources or []), strategy=strategy, k=k,
        excluded=list(excluded), candidates=cands, stats=stats, ranking=ranking,
        selection=selection, uncovered=uncovered, graph=knit_graph, failed=failed,
        timings=timings, warnings=warnings,
    )
    add_ontology_header(knit_graph, result)
    progress(1.0, "Done")
    return result


# ----------------------------
# Tabular views of a result
# ----------------------------


def selection_table(result: RunResult) -> pd.DataFrame:
    rows = []
    by_kw = {c.keyword: c for cs in result.selection.values() for c in cs}
    for kw in result.keywords:
        c = by_kw.get(kw)
        if c is None:
            rows.append({"Keyword": kw, "Matched label": "—", "Class IRI": "", "Ontology": "not covered",
                         "Source": "", "Similarity": None})
        else:
            rows.append({"Keyword": kw, "Matched label": c.label, "Class IRI": c.uri,
                         "Ontology": short_name(c.ontology), "Source": c.source,
                         "Similarity": round(1.0 - c.distance, 3)})
    return pd.DataFrame(rows)


def ranking_table(result: RunResult, top: int = 50) -> pd.DataFrame:
    selected = set(result.selection)
    rows = []
    for i, key in enumerate(result.ranking[:top], 1):
        st = result.stats[key]
        rows.append({
            "Rank": i,
            "Ontology": short_name(st.ontology),
            "Source": st.source,
            "FOO": st.FOO,
            "TNC": st.TNC,
            "SCO ↓": st.SCO,
            "SCD ↓": None if st.SCD is None else round(st.SCD, 4),
            "Selected": "✔" if key in selected else ("✖ failed" if key in result.failed else ""),
            "Keywords": len(result.selection.get(key, [])),
            "IRI": st.ontology,
        })
    return pd.DataFrame(rows)


def strategy_comparison(result: RunResult) -> pd.DataFrame:
    """What every strategy would select for the same candidates (no download needed)."""
    groups = group_by_ontology(result.candidates)
    order = list(groups.keys())
    rows = []
    for s in STRATEGIES:
        ranking = rank_ontologies(result.stats, order, s)
        sel, unc = greedy_cover(ranking, groups, result.keywords, skip=result.failed)
        rows.append({
            "Strategy": s + (" (current)" if s == result.strategy else ""),
            "Ontologies selected": len(sel),
            "Keywords covered": f"{len(result.keywords) - len(unc)}/{len(result.keywords)}",
            "Selected ontologies (ranking order)": ", ".join(
                f"{short_name(o)} ({len(cs)})" for (_, o), cs in sel.items()
            ),
        })
    return pd.DataFrame(rows)


def triples_table(graph: Graph) -> pd.DataFrame:
    rows = [(str(s), str(p), str(o)) for s, p, o in graph]
    return pd.DataFrame(rows, columns=["subject", "predicate", "object"]).sort_values(
        ["subject", "predicate"], kind="stable"
    ).reset_index(drop=True)


# ----------------------------
# Visualisation
# ----------------------------

_PALETTE = [
    "#4C78A8", "#F58518", "#54A24B", "#E45756", "#72B7B2", "#B279A2",
    "#FF9DA6", "#9D755D", "#EECA3B", "#BAB0AC", "#2F4B7C", "#A05195",
]


def _local_name(uri: str) -> str:
    return re.split(r"[/#]", uri.rstrip("/#"))[-1] or uri


def _namespace_group(uri: str) -> str:
    ln = _local_name(uri)
    m = re.match(r"([A-Za-z][A-Za-z0-9]*)[_:]\d", ln)  # OBO-style ids: MONDO_0001, HP_0000118
    if m:
        return m.group(1).upper()
    p = urlparse(uri)
    return p.netloc or "other"


def graph_to_html(result: RunResult, mode: str = "hierarchy", height: str = "680px") -> str:
    """Interactive vis-network graph (standalone HTML, works offline)."""
    from pyvis.network import Network

    g = result.graph
    net = Network(height=height, width="100%", directed=True, bgcolor="#ffffff",
                  font_color="#222222", cdn_resources="in_line", notebook=False)
    keyword_of = {}
    for cs in result.selection.values():
        for c in cs:
            keyword_of.setdefault(c.uri, []).append(c.keyword)

    def label_of(node) -> str:
        # prefer English / untagged labels (multilingual ontologies such as hp-international)
        labels = list(g.objects(node, RDFS.label))
        if not labels:
            return _local_name(str(node))
        rank = lambda l: (0 if getattr(l, "language", None) in (None, "en") else
                          1 if str(getattr(l, "language", "") or "").startswith("en") else 2)
        return str(min(labels, key=rank))

    colors: Dict[str, str] = {}

    def color_of(uri: str) -> str:
        grp = _namespace_group(uri)
        if grp not in colors:
            colors[grp] = _PALETTE[len(colors) % len(_PALETTE)]
        return colors[grp]

    added = set()

    def add_node(node, literal=False):
        key = str(node)
        if key in added:
            return
        added.add(key)
        if literal:
            text = key if len(key) <= 40 else key[:37] + "…"
            net.add_node(key, label=text, title=html.escape(key), shape="box", color="#eeeeee", size=8)
            return
        kws = keyword_of.get(key)
        title = f"{html.escape(label_of(node))}\n{html.escape(key)}"
        if kws:
            title += "\nkeyword: " + html.escape(", ".join(kws))
        net.add_node(
            key, label=label_of(node), title=title, color=color_of(key),
            size=26 if kws else 14, shape="star" if kws else "dot",
            borderWidth=3 if kws else 1, font={"size": 18 if kws else 13},
        )

    if mode == "hierarchy":
        classes = {s for s in g.subjects(RDF.type, OWL.Class) if isinstance(s, URIRef)}
        for s, o in g.subject_objects(RDFS.subClassOf):
            if isinstance(s, URIRef) and isinstance(o, URIRef):
                classes.update((s, o))
        for c in classes:
            add_node(c)
        for s, p, o in g:
            if not (isinstance(s, URIRef) and isinstance(o, URIRef)) or s not in classes or o not in classes:
                continue
            if p == RDFS.subClassOf:
                net.add_edge(str(s), str(o), title="rdfs:subClassOf", color="#888888", width=1.5)
            elif p == OWL.equivalentClass:
                net.add_edge(str(s), str(o), title="owl:equivalentClass", color="#E45756", dashes=True)
            elif p not in (RDF.type,):
                net.add_edge(str(s), str(o), title=_local_name(str(p)), label=_local_name(str(p)),
                             color="#B279A2", width=0.8, font={"size": 9})
    else:  # all triples
        for s, p, o in g:
            add_node(s)
            add_node(o, literal=isinstance(o, Literal))
            net.add_edge(str(s), str(o), title=_local_name(str(p)), label=_local_name(str(p)),
                         font={"size": 9}, width=0.8)

    net.set_options(json.dumps({
        "physics": {
            "solver": "forceAtlas2Based",
            "forceAtlas2Based": {"gravitationalConstant": -60, "springLength": 120, "avoidOverlap": 0.4},
            "stabilization": {"iterations": 250},
        },
        "edges": {"arrows": {"to": {"enabled": True, "scaleFactor": 0.5}}, "smooth": {"type": "continuous"}},
        "interaction": {"hover": True, "navigationButtons": True, "keyboard": True, "tooltipDelay": 120},
    }))
    page = net.generate_html(notebook=False)
    legend = "".join(
        f'<span style="display:inline-block;margin:2px 8px 2px 0;font:12px sans-serif">'
        f'<span style="display:inline-block;width:10px;height:10px;border-radius:5px;background:{c};margin-right:4px"></span>'
        f'{html.escape(grp)}</span>'
        for grp, c in colors.items()
    )
    legend_html = (
        '<div style="position:absolute;top:6px;left:8px;z-index:10;background:rgba(255,255,255,.85);'
        f'padding:4px 8px;border-radius:6px;max-width:90%">★ = class matched to a keyword &nbsp; {legend}</div>'
    )
    return page.replace("<body>", "<body>" + legend_html, 1)


# ----------------------------
# Exports
# ----------------------------


def export_result(result: RunResult, out_dir: Optional[str] = None, html_mode: str = "hierarchy") -> Dict[str, str]:
    out_dir = out_dir or tempfile.mkdtemp(prefix="knit_")
    os.makedirs(out_dir, exist_ok=True)
    paths = {
        "owl": os.path.join(out_dir, "knit_ontology.owl"),
        "ttl": os.path.join(out_dir, "knit_ontology.ttl"),
        "csv": os.path.join(out_dir, "knit_triples.csv"),
        "html": os.path.join(out_dir, "knit_graph.html"),
        "json": os.path.join(out_dir, "knit_report.json"),
    }
    result.graph.serialize(destination=paths["owl"], format="xml")
    result.graph.serialize(destination=paths["ttl"], format="turtle")
    triples_table(result.graph).to_csv(paths["csv"], index=False)
    with open(paths["html"], "w", encoding="utf-8") as f:
        f.write(graph_to_html(result, mode=html_mode, height="95vh"))
    report = {
        "keywords": result.keywords,
        "sources": result.sources or "all",
        "strategy": result.strategy,
        "k": result.k,
        "excluded_ontologies": result.excluded,
        "triples": len(result.graph),
        "classes": len(set(result.graph.subjects(RDF.type, OWL.Class))),
        "uncovered_keywords": result.uncovered,
        "failed_ontologies": {f"{s}|{o}": e for (s, o), e in result.failed.items()},
        "selection": selection_table(result).to_dict(orient="records"),
        "ranking": ranking_table(result, top=10**6).to_dict(orient="records"),
        "timings_s": {k: round(v, 2) for k, v in result.timings.items()},
    }
    with open(paths["json"], "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)
    return paths


# ----------------------------
# Command line
# ----------------------------


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="KNIT Universal (command line)")
    p.add_argument("--keywords", required=True, help="Text file with one keyword per line")
    p.add_argument("--sources", default="", help="Comma-separated sources (default: all)")
    p.add_argument("--strategy", default="FOO", help="FOO | TNC | SCD | SCO")
    p.add_argument("-k", type=int, default=10, help="Candidates per keyword")
    p.add_argument("--exclude", default="", help="Comma-separated ontology ids to exclude (held-out)")
    p.add_argument("--api", default=API_URL, help="OntoVector API URL")
    p.add_argument("--out", default="knit_output", help="Output folder")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    with open(a.keywords, encoding="utf-8") as f:
        kws = parse_keywords(f.read())
    res = run_pipeline(
        kws, parse_list(a.sources), a.strategy, a.k, parse_list(a.exclude), a.api,
        progress=lambda f, m: logger.info("[%3d%%] %s", int(f * 100), m),
    )
    paths = export_result(res, a.out)
    print(json.dumps({"triples": len(res.graph), "uncovered": res.uncovered, "files": paths}, indent=2))


if __name__ == "__main__":
    main()
