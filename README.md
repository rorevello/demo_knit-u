# KNIT Universal

**Turn a list of keywords into a draft OWL ontology made of classes that already exist**, reused with their original IRIs from BioPortal, OBO Foundry and W3ID-registered ontologies.

**[Live demo](https://khaos.uma.es/knit-u/)** · [OntoVector API docs](https://khaos.uma.es/knit-u/api/docs) · [How it works](#how-it-works) · [Run it yourself](#run-it-yourself) · [Citation](#citation)

![KNIT Universal: four rare-disease keywords resolved against OBO Foundry](docs/knit-universal-network.png)

<sub>Four rare-disease keywords resolved against OBO Foundry. The merged ontology reuses classes from MONDO, HP, OMIT and DOID (one colour per namespace, stars are the matched classes). Selecting *Marfan syndrome* highlights its lineage and shows where it came from: CLO, with its original DOID IRI.</sub>

## Why

Reusing classes from established ontologies saves modelling work and makes data interoperable, so it is recommended practice. In practice it is hard. Candidate terms are spread over thousands of ontologies, in repositories with different access methods and formats, and import tools such as [ROBOT](https://robot.obolibrary.org/) or [OntoFox](https://ontofox.hegroup.org/) expect you to know already which ontology and which terms to reuse.

KNIT Universal does that search for you:

1. You give it the terms of your domain.
2. It finds matching classes across repositories by meaning, not by exact string.
3. It decides which ontologies to reuse with a criterion you choose and can inspect.
4. It assembles an OWL ontology in which every class keeps its IRI, ancestors and axioms.

The result is a starting point that is already aligned with the ontologies your community uses.

## How it works

```mermaid
flowchart LR
    K["Keywords"] --> R["Retrieve<br/>semantic search"]
    R --> RK["Rank<br/>FOO · TNC · SCD · SCO"]
    RK --> E["Extract<br/>download & slice"]
    E --> M["Merge<br/>OWL + provenance"]
    R -.- IDX[("OntoVector<br/>7.1 M label embeddings")]
    E -.- REPO[("BioPortal · OBO Foundry · W3ID")]
```

### OntoVector: semantic search over 7.1 million class labels

OntoVector is the storage component. Every class label (`rdfs:label`, or `name` in OBO files) is embedded with the [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) sentence transformer. Each label is stored with the IRI and the ontology of every class that carries it.

| Repository | Ontology files | Class labels |
|---|---:|---:|
| [OBO Foundry](https://obofoundry.org/) | 267 | 6.2 M |
| [BioPortal](https://bioportal.bioontology.org/) | 459 | 821 K |
| [W3ID](https://w3id.org/)-registered ontologies | 432 | 108 K |
| **Total** | **1,158** | **7.1 M** |

A REST API (FastAPI) searches all 7.1 M vectors for a batch of keywords in under a second on a CPU.

W3ID is a persistent-identifier service, not a repository. Its ontologies were found by parsing the redirection rules of the [w3id.org registry](https://github.com/perma-id/w3id.org) and keeping the targets that serve RDF or OWL. Local ontology files can be indexed with the same script.

### KNIT Universal: from keywords to an ontology

The pipeline has four stages. The web application shows each one as it runs.

1. **Retrieve.** For each keyword, the index returns the closest labels. The best-matching class of each ontology becomes a candidate.
2. **Rank.** The candidate ontologies are ordered by one of four interpretable criteria:

   | | Criterion | Prefers |
   |---|---|---|
   | **FOO** | Frequency of occurrence | the ontologies that match the most keywords |
   | **TNC** | Total number of classes | the largest ontologies (most indexed labels) |
   | **SCD** | Semantic centroid distance | the ontologies whose labels are closest in meaning to the keywords (cosine distance between centroids) |
   | **SCO** | Semantic cohesion | the ontologies with the most compact vocabulary (mean Mahalanobis distance to their centroid, divided by √N) |

3. **Extract.** Each keyword is assigned to the first ranked ontology that covers it. That ontology is downloaded once and kept in an on-disk [Oxigraph](https://github.com/oxigraph/oxigraph) store. From it, the class is extracted with:
   - its `rdfs:subClassOf` ancestors and its annotations;
   - its equivalent and disjoint classes;
   - the object properties that refer to it.
4. **Merge.** The fragments are merged and cleaned. An `owl:Ontology` header records the keywords, the criterion and every reused ontology. If an ontology cannot be downloaded or parsed, its keywords fall back to the next one in the ranking.

## The web application

This repository holds the interactive front end of KNIT Universal. It is a FastAPI server and a single-page interface built with [Cytoscape.js](https://js.cytoscape.org/), with no build step. Each run shows four stages live: **Retrieve**, **Rank**, **Extract** and **Merge**. After a run, the result can be explored in the following ways.

- **Explore the ontology as a tree or a network.**
  - Hover over a class to highlight its lineage.
  - Click it to see its definition, synonyms, parents and children, its annotations, and the keyword, similarity and file it was reused from.
- **Check every match.** For each keyword you see the chosen class, its similarity and the alternatives in other ontologies. Keywords left uncovered come with the reason.
- **Inspect the ranking.** Every candidate ontology is listed with the four criteria side by side.
- **Compare the criteria.** See what each criterion would pick for each keyword and how much they agree. Rebuild the ontology with another criterion in one click.

  ![Compare criteria](docs/compare-criteria.png)

- **Search the index directly.** Press `/`, type any term, see the closest labels across the 7.1 M, and add one as a keyword.
- **Export the result** as OWL (RDF/XML), Turtle, CSV, a standalone interactive HTML graph or a JSON report. The triples can also be browsed and filtered in the app.
- **Share and present.**
  - Every run has its own link, and recent runs are kept in a history.
  - A presentation mode enlarges the text for big screens.
  - Keyboard shortcuts: `Ctrl+Enter` builds, `/` opens the search and `Esc` closes panels.
- **Work offline.** All JavaScript libraries are bundled, so the app needs no external service once the ontologies it uses are cached.

## Try these examples

They are one click away in the app ("Start from an example").

| Example | What to look at |
|---|---|
| **Rare diseases** (OBO Foundry · FOO) | Four disease names. FOO builds the ontology from MONDO alone; switch to TNC and the same terms are spread over four ontologies (MONDO, HP, OMIT, CLO). The four criteria agree on only one of the four keywords. |
| **Rare diseases, all repositories** (3 sources · SCD) | The same terms over BioPortal, OBO Foundry and W3ID at once. |
| **Rebuild PREGONTO** (BioPortal · FOO) | The 39 class labels of the pregnancy ontology PREGONTO are used as keywords, with PREGONTO itself excluded: can it be rebuilt from other ontologies? In our evaluation, 34 of the 39 classes were recovered (validated with LogMap mappings). |
| **Robotics** (W3ID · SCO) | Beyond biomedicine: 14 class names of RoboOntology resolved against W3ID-registered ontologies, reusing 12 of them. |

The examples that use BioPortal need a [BioPortal API key](https://bioportal.bioontology.org/account) to download ontologies that are not cached yet. You can type it in the app when BioPortal is selected. The key is only used for that run: it is not stored, logged or sent back.

## Run it yourself

You need Python 3.11 or later and internet access the first time each ontology is downloaded.

### Option 1: the web app on top of an existing OntoVector API

This is the quickest way: no index to build, no large memory needed.

```bash
python3 -m venv .venv
.venv/bin/pip install -r server/requirements.txt
echo "KNIT_API_URL=https://khaos.uma.es/knit-u/api" > .env
scripts/start.sh            # then open http://localhost:8505
```

### Option 2: everything locally, with your own index

1. Build the index with the vectorisation script of [OntoVector-Search-API](https://github.com/rorevello/OntoVector-Search-API). Put one folder per source in `./data` (e.g. `data/obo_fundry/`), each with `vectors.npy`, `labels.json` and `metadata.parquet`.
2. Install and start:

   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r server/requirements.txt -r api/requirements.txt
   scripts/start.sh            # starts the OntoVector API on :8019 and the web app on :8505
   ```

The full 7.1 M-label index takes about 11 GB of RAM. Set `ONTOVECTOR_MMAP=1` to memory-map it instead.

### Option 3: Docker

```bash
docker compose up --build   # OntoVector (internal) + web app on http://localhost:8505
```

This option also needs the index in `./data`.

### Scripts

| Command | What it does |
|---|---|
| `scripts/start.sh` | Starts the API (or reuses one already running on its port) and the web app. |
| `scripts/stop.sh [web\|api]` | Stops them. It never stops an API it did not start. |
| `scripts/warmup.sh` | Downloads and caches the ontologies of the examples in advance. |

### Configuration (`.env`, see [`.env.example`](.env.example))

| Variable | Default | |
|---|---|---|
| `KNIT_API_URL` | local API | OntoVector API to use. If it does not answer, the local one is used meanwhile. |
| `BIOPORTAL_API_KEY` | *(none)* | Server-side BioPortal key, used when the visitor does not type one. |
| `DEMO_HOST` / `DEMO_PORT` | `127.0.0.1` / `8505` | Where the web app listens. There is no authentication: put it behind a reverse proxy before exposing it. |
| `DEMO_MAX_KEYWORDS` | `200` | Maximum keywords per run. |
| `DEMO_MAX_RUNS` | `20` | Results kept in memory and in `./runs`. |
| `API_HOST` / `API_PORT` | `127.0.0.1` / `8019` | Where the local OntoVector API listens. |
| `ONTOVECTOR_PATH_PREFIX` | *(none)* | Also serve the API under a sub-path, e.g. `/knit-u/api`. |
| `KNIT_MAX_ONTOLOGY_MB` | `2048` | Skip larger ontology downloads. |

The interface uses relative URLs and talks to its server under `backend/`. This lets you publish it under a sub-path of a reverse proxy (e.g. `https://example.org/knit-u/`), with the OntoVector API next to it (`https://example.org/knit-u/api/`, using `ONTOVECTOR_PATH_PREFIX`).

### Project layout

```
web/       single-page interface (HTML, CSS, JavaScript modules; Cytoscape.js and dagre in web/vendor)
server/    app.py (FastAPI: run queue, result views, class details, index search, downloads),
           knit_core.py (the KNIT Universal pipeline) and scenarios.py (the examples)
api/       the OntoVector search API
scripts/   start, stop, warm-up
tests/     server tests with a fake pipeline (no network):  pip install pytest && python -m pytest tests
docs/      screenshots
```

## Related repositories

- [knit_universal](https://github.com/rorevello/knit_universal): the pipeline (`knit_core.py`) as a library and command-line tool, with a Gradio interface.
- [OntoVector-Search-API](https://github.com/rorevello/OntoVector-Search-API): the vectorisation scripts and the semantic search API.

## Citation

KNIT Universal extends KNIT, which reused classes from BioPortal only:

```bibtex
@article{rodriguez2023knit,
  title   = {{KNIT}: Ontology reusability through knowledge graph exploration},
  author  = {Rodr{\'\i}guez-Revello, Jorge and Barba-Gonz{\'a}lez, Crist{\'o}bal and Rybinski, Maciej and Navas-Delgado, Ismael},
  journal = {Expert Systems with Applications},
  volume  = {228},
  pages   = {120239},
  year    = {2023},
  doi     = {10.1016/j.eswa.2023.120239}
}
```

The demo itself is presented as *KNIT Universal: Interactive Ontology Construction by Reusing Classes across BioPortal, OBO Foundry and W3ID* (J. Rodríguez-Revello, C. Barba-González, M. Rybinski, I. Navas-Delgado), SWAT4HCLS 2027.

## Notes

- Retrieved classes are label-based candidates, not validated equivalences: review the draft before using it.
- Reused classes keep the licence of their source ontology.

## Acknowledgements

This work was developed at the University of Málaga. It has been partially funded by:

- grant PREP2024-003190 (MICIU/AEI/10.13039/501100011033 and ESF+);
- project PID2024-155363OB-C41, KOSMOS (MICIU/AEI/10.13039/501100011033 and ERDF, EU);
- grant DGP_PIDI_2024_01174 (Junta de Andalucía and ERDF, Programa FEDER Andalucía 2021–2027);
- the EMERGIA grant DGP_EMEC_2023_00364 (Junta de Andalucía).

## License

MIT. Bundled third-party libraries: Cytoscape.js, dagre and cytoscape-dagre (MIT); see [`web/vendor/THIRD_PARTY.txt`](web/vendor/THIRD_PARTY.txt).
