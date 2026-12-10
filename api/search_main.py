"""
OntoVector Search API
=====================

Semantic search service over pre-computed label embeddings of ontology classes.
It is the *Storage Component* used by KNIT Universal.

Every sub-folder of ``DATA_DIR`` is a *source* (e.g. ``bioportal``, ``obo_fundry``,
``w3id``) holding three files produced by ``vectorisation/main_vect.py``:

* ``vectors.npy``      - float32 matrix, one (unit-norm) embedding per label
* ``labels.json``      - list of labels, row-aligned with ``vectors.npy``
* ``metadata.parquet`` - table ``label | uri | ontology``; a label may appear in
  several rows (one per class/ontology using it)

Configuration (environment variables)
-------------------------------------
ONTOVECTOR_DATA_DIR      folder with one sub-folder per source       (default: data)
ONTOVECTOR_MODEL         sentence-transformers model name or path    (default: all-MiniLM-L6-v2)
ONTOVECTOR_NUM_RESULTS   default top-k                                (default: 10)
ONTOVECTOR_MMAP          1 = memory-map vectors instead of loading    (default: 0)
ONTOVECTOR_SOURCES       comma-separated subset of sources to load    (default: all)
ONTOVECTOR_CACHE_DIR     where ontology-level metrics are cached      (default: <DATA_DIR>/.cache)
ONTOVECTOR_LOG_FILE      optional log file                            (default: none)
ONTOVECTOR_PATH_PREFIX   also serve the API (and /docs) under this sub-path, for reverse
                         proxies that forward it unchanged, e.g. /knit-u/api (default: none)
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

# ----------------------------
# Configuration
# ----------------------------

DATA_DIR = os.getenv("ONTOVECTOR_DATA_DIR", "data")
MODEL_NAME = os.getenv("ONTOVECTOR_MODEL", "all-MiniLM-L6-v2")
NUM_RESULTS = int(os.getenv("ONTOVECTOR_NUM_RESULTS", "10"))
USE_MMAP = os.getenv("ONTOVECTOR_MMAP", "0") == "1"
ONLY_SOURCES = [s.strip() for s in os.getenv("ONTOVECTOR_SOURCES", "").split(",") if s.strip()]
CACHE_DIR = os.getenv("ONTOVECTOR_CACHE_DIR", os.path.join(DATA_DIR, ".cache"))
LOG_FILE = os.getenv("ONTOVECTOR_LOG_FILE")
MAX_ENTRIES_PER_LABEL = int(os.getenv("ONTOVECTOR_MAX_ENTRIES", "100"))

# ----------------------------
# Logging
# ----------------------------

_handlers: List[logging.Handler] = [logging.StreamHandler()]
if LOG_FILE:
    _handlers.append(logging.FileHandler(LOG_FILE))
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=_handlers,
)
logger = logging.getLogger("ontovector")

# ----------------------------
# Response models
# ----------------------------


class Entry(BaseModel):
    uri: str
    ontology: str
    source: str


class SearchResult(BaseModel):
    label: str
    score: float = Field(..., description="Cosine distance (lower is closer)")
    similarity: float = Field(..., description="Cosine similarity (higher is closer)")
    source: str
    entries: List[Entry]


class SearchResponse(BaseModel):
    query: str
    source: str
    results: List[SearchResult]


class BatchSearchRequest(BaseModel):
    queries: List[str] = Field(..., min_length=1)
    k: int = Field(NUM_RESULTS, gt=0, le=100)
    source: Optional[str] = Field(
        None, description="Source name, comma-separated list, 'all' or empty for all sources"
    )


class BatchSearchResponse(BaseModel):
    source: str
    responses: List[SearchResponse]


class OntologyRef(BaseModel):
    source: str
    ontology: str


class MetricsRequest(BaseModel):
    ontologies: List[OntologyRef] = Field(..., min_length=1)
    keywords: Optional[List[str]] = Field(
        None, description="If given, the cosine distance between the keyword centroid and "
        "each ontology centroid (SCD) is returned as well",
    )


class OntologyMetrics(BaseModel):
    source: str
    ontology: str
    Nc: int
    DSC: Optional[float] = None
    DSRC: Optional[float] = None
    centroid_distance: Optional[float] = None
    status: str


# ----------------------------
# Helpers
# ----------------------------

_DOWNLOAD_SUFFIX = re.compile(r"/download(\?.*)?$")


def normalise_ontology_id(ontology: str) -> str:
    """Strip BioPortal download suffixes/API keys so that ids match the index."""
    ontology = ontology.strip()
    ontology = _DOWNLOAD_SUFFIX.sub("", ontology)
    return ontology


def _cosine_distance(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return None
    return float(1.0 - np.dot(a, b) / (na * nb))


# ----------------------------
# Source index
# ----------------------------


class SourceIndex:
    """In-memory index for one source (vectors + label/URI/ontology metadata)."""

    def __init__(self, name: str, path: str):
        t0 = time.time()
        self.name = name
        self.path = path

        vectors = np.load(os.path.join(path, "vectors.npy"), mmap_mode="r" if USE_MMAP else None)
        if vectors.dtype != np.float32 and not USE_MMAP:
            vectors = vectors.astype(np.float32)

        with open(os.path.join(path, "labels.json"), "r", encoding="utf-8") as f:
            labels: List[str] = json.load(f)
        if len(labels) != vectors.shape[0]:
            raise ValueError(
                f"labels.json ({len(labels)}) and vectors.npy ({vectors.shape[0]}) are not aligned"
            )

        # Make sure vectors are unit-norm so that dot product == cosine similarity.
        sample = np.asarray(vectors[: min(2048, vectors.shape[0])])
        norms = np.linalg.norm(sample, axis=1)
        if not np.allclose(norms, 1.0, atol=1e-3):
            if USE_MMAP:
                raise ValueError("Vectors are not normalised; disable ONTOVECTOR_MMAP to normalise them")
            logger.info("   normalising vectors of '%s'", name)
            n = np.linalg.norm(vectors, axis=1, keepdims=True)
            n[n == 0] = 1.0
            vectors /= n
        self.vectors = vectors

        meta = pd.read_parquet(os.path.join(path, "metadata.parquet"), columns=["label", "uri", "ontology"])
        meta.reset_index(drop=True, inplace=True)
        meta["ontology"] = meta["ontology"].astype(str).map(normalise_ontology_id)

        # Map every metadata row to the vector row of its label.
        meta_labels = meta["label"].to_numpy(dtype=object)
        if len(meta) == len(labels) and np.array_equal(meta_labels, np.asarray(labels, dtype=object)):
            row_vec = np.arange(len(meta), dtype=np.int64)
            self.aligned = True
        else:
            pos = pd.Series(np.arange(len(labels), dtype=np.int64), index=pd.Index(labels))
            pos = pos[~pos.index.duplicated(keep="first")]
            row_vec = pos.reindex(meta_labels).to_numpy(dtype=float)
            missing = np.isnan(row_vec)
            if missing.any():
                logger.warning("   %d metadata rows of '%s' have no vector; ignored", int(missing.sum()), name)
            row_vec = np.where(missing, -1, row_vec).astype(np.int64)
            self.aligned = False

        self.labels = labels
        self.row_vec = row_vec
        self.uris = meta["uri"].astype(str).to_numpy(dtype=object)
        cat = pd.Categorical(meta["ontology"])
        self.onto_codes = cat.codes.astype(np.int32)
        self.ontologies: List[str] = [str(c) for c in cat.categories]
        self.onto_lookup: Dict[str, int] = {o: i for i, o in enumerate(self.ontologies)}

        # rows grouped by vector index (for label -> entries look-ups)
        if not self.aligned:
            self._order = np.argsort(row_vec, kind="stable")
            self._sorted_vec = row_vec[self._order]

        self._onto_vec_cache: Dict[int, np.ndarray] = {}
        self._metrics_cache: Dict[str, dict] = {}
        self._centroid_cache: Dict[str, np.ndarray] = {}
        self._lock = threading.Lock()
        self._load_disk_cache()

        logger.info(
            "✅ Source loaded: %s (%d vectors, %d metadata rows, %d ontologies, aligned=%s) in %.1fs",
            name, vectors.shape[0], len(meta), len(self.ontologies), self.aligned, time.time() - t0,
        )

    # ---------- disk cache for ontology-level metrics ----------

    def _cache_file(self) -> str:
        return os.path.join(CACHE_DIR, f"{self.name}_metrics.json")

    def _load_disk_cache(self) -> None:
        try:
            with open(self._cache_file(), "r", encoding="utf-8") as f:
                self._metrics_cache = json.load(f)
        except FileNotFoundError:
            pass
        except Exception as e:  # corrupt cache: ignore
            logger.warning("Could not read metrics cache for %s: %s", self.name, e)

    def _save_disk_cache(self) -> None:
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            tmp = self._cache_file() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._metrics_cache, f)
            os.replace(tmp, self._cache_file())
        except Exception as e:
            logger.warning("Could not write metrics cache for %s: %s", self.name, e)

    # ---------- look-ups ----------

    def entries_for_vector(self, vidx: int) -> List[Entry]:
        if self.aligned:
            rows: Sequence[int] = [vidx]
        else:
            lo = np.searchsorted(self._sorted_vec, vidx, side="left")
            hi = np.searchsorted(self._sorted_vec, vidx, side="right")
            rows = self._order[lo:hi][:MAX_ENTRIES_PER_LABEL]
        seen = set()
        out: List[Entry] = []
        for r in rows:
            key = (self.uris[r], self.ontologies[self.onto_codes[r]])
            if key in seen:
                continue
            seen.add(key)
            out.append(Entry(uri=key[0], ontology=key[1], source=self.name))
        return out

    def ontology_vector_indices(self, ontology: str) -> Optional[np.ndarray]:
        code = self.onto_lookup.get(normalise_ontology_id(ontology))
        if code is None:
            return None
        if code not in self._onto_vec_cache:
            idx = self.row_vec[self.onto_codes == code]
            idx = np.unique(idx[idx >= 0])
            self._onto_vec_cache[code] = idx
        return self._onto_vec_cache[code]

    # ---------- search ----------

    def top_k(self, query_vecs: np.ndarray, k: int) -> List[List[Tuple[int, float]]]:
        """Top-k (vector index, cosine similarity) for each query vector."""
        sims = np.asarray(self.vectors @ query_vecs.T)  # (N, Q)
        k_eff = min(k, sims.shape[0])
        out = []
        for q in range(sims.shape[1]):
            col = sims[:, q]
            top = np.argpartition(-col, k_eff - 1)[:k_eff]
            top = top[np.argsort(-col[top], kind="stable")]
            out.append([(int(i), float(col[i])) for i in top])
        return out

    # ---------- ontology-level metrics ----------

    def centroid(self, ontology: str) -> Optional[np.ndarray]:
        oid = normalise_ontology_id(ontology)
        if oid in self._centroid_cache:
            return self._centroid_cache[oid]
        idx = self.ontology_vector_indices(oid)
        if idx is None or len(idx) == 0:
            return None
        c = np.asarray(self.vectors[idx], dtype=np.float64).mean(axis=0)
        self._centroid_cache[oid] = c
        return c

    def dsr_metrics(self, ontology: str) -> dict:
        """Nc, DSC (mean Mahalanobis distance to the centroid) and DSRC = DSC / sqrt(Nc).

        The computation is kept identical to the version used in the KNIT Universal
        experiments so that the reported rankings remain reproducible.
        """
        oid = normalise_ontology_id(ontology)
        with self._lock:
            cached = self._metrics_cache.get(oid)
        if cached is not None:
            return cached

        idx = self.ontology_vector_indices(oid)
        if idx is None:
            return {"Nc": 0, "DSC": None, "DSRC": None, "status": "ontology_not_found"}

        X = np.asarray(self.vectors[idx], dtype=np.float64)
        Nc = int(X.shape[0])
        result = {"Nc": Nc, "DSC": None, "DSRC": None}
        if Nc < 2:
            result["status"] = "insufficient_classes"
        elif np.allclose(np.var(X, axis=0), 0):
            result["status"] = "degenerate_vectors"
        else:
            mu = X.mean(axis=0)
            Sigma = np.cov(X, rowvar=False)
            try:
                Sigma_inv = np.linalg.inv(Sigma)
            except np.linalg.LinAlgError:
                Sigma = Sigma + np.eye(Sigma.shape[0]) * 1e-6
                Sigma_inv = np.linalg.inv(Sigma)
            diffs = X - mu
            sq = np.einsum("ij,jk,ik->i", diffs, Sigma_inv, diffs)
            if np.any(np.isnan(sq)) or np.any(sq < 0):
                result["status"] = "mahalanobis_invalid"
            else:
                DSC = float(np.mean(np.sqrt(sq)))
                result.update(DSC=round(DSC, 5), DSRC=round(DSC / np.sqrt(Nc), 5), status="ok")

        with self._lock:
            self._metrics_cache[oid] = result
            self._save_disk_cache()
        return result


# ----------------------------
# Global state
# ----------------------------

sources: Dict[str, SourceIndex] = {}
_model = None


def get_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer

        logger.info("🧠 Loading embedding model '%s'", MODEL_NAME)
        _model = SentenceTransformer(MODEL_NAME, device="cpu")
    return _model


def encode(texts: Sequence[str]) -> np.ndarray:
    return np.asarray(
        get_model().encode(list(texts), normalize_embeddings=True, show_progress_bar=False),
        dtype=np.float32,
    )


def load_sources(data_dir: str = DATA_DIR) -> None:
    logger.info("📂 Searching for datasets in '%s'...", data_dir)
    if not os.path.isdir(data_dir):
        logger.error("Data folder '%s' not found", data_dir)
        return
    for subdir in sorted(os.listdir(data_dir)):
        path = os.path.join(data_dir, subdir)
        if not os.path.isdir(path) or subdir.startswith("."):
            continue
        if ONLY_SOURCES and subdir not in ONLY_SOURCES:
            continue
        try:
            sources[subdir] = SourceIndex(subdir, path)
        except Exception as e:
            logger.warning("⚠️ Could not load '%s': %s", subdir, e)


def resolve_sources(source: Optional[str]) -> List[str]:
    """'' / None / 'all' -> every source; 'a,b' -> [a, b]. Unknown names raise 404."""
    if source is None or source.strip().lower() in ("", "all", "*"):
        return list(sources.keys())
    names = [s.strip() for s in source.split(",") if s.strip()]
    unknown = [s for s in names if s not in sources]
    if unknown:
        raise HTTPException(status_code=404, detail=f"Source(s) not available: {', '.join(unknown)}")
    return names


def _search(queries: List[str], k: int, source: Optional[str]) -> List[SearchResponse]:
    names = resolve_sources(source)
    qv = encode(queries)
    merged: List[List[Tuple[float, str, int]]] = [[] for _ in queries]
    for name in names:
        src = sources[name]
        for qi, hits in enumerate(src.top_k(qv, k)):
            merged[qi].extend((sim, name, vidx) for vidx, sim in hits)

    responses = []
    label_source = source or "all"
    for qi, q in enumerate(queries):
        hits = sorted(merged[qi], key=lambda h: -h[0])[:k]
        results = []
        for sim, name, vidx in hits:
            src = sources[name]
            results.append(
                SearchResult(
                    label=src.labels[vidx],
                    score=round(max(0.0, 1.0 - sim), 5),
                    similarity=round(sim, 5),
                    source=name,
                    entries=src.entries_for_vector(vidx),
                )
            )
        responses.append(SearchResponse(query=q, source=label_source, results=results))
    return responses


# ----------------------------
# App
# ----------------------------


@asynccontextmanager
async def lifespan(_: FastAPI):
    load_sources()
    get_model()
    if sources:  # warm-up: touches every vector page once
        _search(["warm-up"], 1, None)
    logger.info("🚀 OntoVector ready with sources: %s", ", ".join(sources) or "(none)")
    yield


app = FastAPI(
    title="OntoVector Search API",
    description="Semantic search over ontology class labels (storage component of KNIT Universal).",
    version="2.0.0",
    lifespan=lifespan,
)


@app.get("/health")
def health():
    return {"status": "ok" if sources else "no_sources", "model": MODEL_NAME, "sources": list(sources)}


@app.get("/sources")
def list_sources() -> List[str]:
    return list(sources.keys())


@app.get("/stats")
def stats():
    return {
        name: {
            "vectors": int(s.vectors.shape[0]),
            "dimension": int(s.vectors.shape[1]),
            "metadata_rows": int(len(s.uris)),
            "ontologies": len(s.ontologies),
        }
        for name, s in sources.items()
    }


@app.get("/ontologies")
def list_ontologies(source: str):
    src = sources.get(source)
    if src is None:
        raise HTTPException(status_code=404, detail=f"Source '{source}' not available.")
    counts = np.bincount(src.onto_codes, minlength=len(src.ontologies))
    return [{"ontology": o, "rows": int(c)} for o, c in zip(src.ontologies, counts)]


@app.get("/search", response_model=SearchResponse)
def search(
    query: str = Query(..., min_length=1),
    k: int = Query(NUM_RESULTS, gt=0, le=100),
    source: Optional[str] = Query(None, description="Source, comma-separated list, or 'all'"),
):
    logger.info("🔎 Query: '%s' in source: '%s'", query, source or "all")
    return _search([query], k, source)[0]


@app.post("/search_batch", response_model=BatchSearchResponse)
def search_batch(req: BatchSearchRequest):
    queries = [q.strip() for q in req.queries if q.strip()]
    if not queries:
        raise HTTPException(status_code=422, detail="No non-empty queries given")
    logger.info("🔎 Batch of %d queries in source: '%s'", len(queries), req.source or "all")
    return BatchSearchResponse(source=req.source or "all", responses=_search(queries, req.k, req.source))


@app.get("/alignments", response_model=List[SearchResult])
def find_alignments(
    label: str = Query(..., min_length=1),
    threshold: float = Query(0.0001, ge=0.0, le=1.0, description="Maximum cosine distance"),
    source: Optional[str] = Query(None),
):
    logger.info("🔗 Finding alignments for '%s' with threshold ≤ %s", label, threshold)
    qv = encode([label])[0]
    grouped: Dict[str, dict] = {}
    for name in resolve_sources(source):
        src = sources[name]
        sims = np.asarray(src.vectors @ qv)
        for vidx in np.flatnonzero(1.0 - sims <= threshold):
            dist = float(1.0 - sims[vidx])
            norm_label = src.labels[vidx].lower()
            g = grouped.setdefault(norm_label, {"score": dist, "source": name, "entries": {}})
            g["score"] = min(g["score"], dist)
            for e in src.entries_for_vector(int(vidx)):
                g["entries"][(e.uri, e.ontology, e.source)] = e
    results = [
        SearchResult(
            label=lbl, score=round(g["score"], 5), similarity=round(1 - g["score"], 5),
            source=g["source"], entries=list(g["entries"].values()),
        )
        for lbl, g in grouped.items()
    ]
    results.sort(key=lambda r: r.score)
    logger.info("🔍 Alignments found: %d", len(results))
    return results


def _get_source(source: str) -> SourceIndex:
    src = sources.get(source)
    if src is None:
        raise HTTPException(status_code=404, detail=f"Source '{source}' not available.")
    return src


@app.get("/dsr_class")
def compute_dsr_class(source: str, ontology: str):
    """Ontology size (Nc) and semantic dispersion (DSC, DSRC) of one ontology."""
    src = _get_source(source)
    m = src.dsr_metrics(ontology)
    return {"source": source, "ontology": normalise_ontology_id(ontology), **m}


@app.get("/centroid")
def get_ontology_centroid(source: str, ontology: str):
    src = _get_source(source)
    c = src.centroid(ontology)
    idx = src.ontology_vector_indices(ontology)
    return {
        "source": source,
        "ontology": normalise_ontology_id(ontology),
        "Nc": 0 if idx is None else int(len(idx)),
        "centroid": None if c is None else c.tolist(),
        "status": "ok" if c is not None else "ontology_not_found",
    }


@app.post("/ontology_metrics", response_model=List[OntologyMetrics])
def ontology_metrics(req: MetricsRequest):
    """All ranking signals for a set of candidate ontologies in one call.

    * Nc   - number of indexed class labels (TNC criterion)
    * DSRC - semantic dispersion normalised by size (SCO criterion, lower = more cohesive)
    * centroid_distance - cosine distance between the keyword centroid and the
      ontology centroid (SCD criterion, lower = closer); only if keywords are given
    """
    kw_centroid = None
    if req.keywords:
        kws = [k for k in req.keywords if k.strip()]
        if kws:
            kw_centroid = encode(kws).astype(np.float64).mean(axis=0)

    out: List[OntologyMetrics] = []
    for ref in req.ontologies:
        src = sources.get(ref.source)
        oid = normalise_ontology_id(ref.ontology)
        if src is None:
            out.append(OntologyMetrics(source=ref.source, ontology=oid, Nc=0, status="source_not_found"))
            continue
        m = src.dsr_metrics(oid)
        cd = None
        if kw_centroid is not None:
            c = src.centroid(oid)
            if c is not None:
                cd = _cosine_distance(kw_centroid, c)
                cd = None if cd is None else round(cd, 6)
        out.append(OntologyMetrics(source=ref.source, ontology=oid, centroid_distance=cd, **m))
    return out


# ----------------------------
# Optional sub-path
# ----------------------------
# With ONTOVECTOR_PATH_PREFIX=/knit-u/api, a proxy can forward https://host/knit-u/api/... unchanged
# to this server: the API answers under the prefix and, as before, at the root (local clients).
# The interactive docs call the prefixed paths, which work from both entry points.
PATH_PREFIX = "/" + os.getenv("ONTOVECTOR_PATH_PREFIX", "").strip().strip("/")
if PATH_PREFIX != "/":
    api = app
    api.servers = [{"url": PATH_PREFIX}]
    api.root_path_in_servers = False
    # mounted apps do not run their own lifespan: the outer app runs it (loads the vectors)
    app = FastAPI(lifespan=lambda _: api.router.lifespan_context(api),
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.mount(PATH_PREFIX, api)
    app.mount("/", api)
