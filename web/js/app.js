// KNIT Universal demo: application shell (run lifecycle, tabs, drawers, routing, shortcuts).
import { $, $$, h, compact, fmt, secs, sleep, debounce, sourceName, toast, copyText, timeAgo, svg, ICONS } from './util.js';
import { api } from './api.js';
import { BuildForm } from './form.js';
import { GraphView } from './graph.js';
import {
  renderKpis, renderWarnings, renderKeywords, OntologyTable, renderStrategies, TriplesView,
  renderExport, ensureTtlPreview, copyTtl, ontologyColors,
} from './views.js';

const STAGES = ['retrieve', 'rank', 'extract', 'merge'];
const state = { config: null, form: null, runId: null, payload: null, follow: 0, tab: 'graph' };

let graph, ontoTable, triples;

// ------------------------------------------------------------------ bootstrap
async function init() {
  if (localStorage.getItem('knit-big') === '1') setBig(true);
  try {
    state.config = await api.config();
  } catch (e) {
    $('#index-status span').textContent = 'Demo server unreachable';
    $('#index-status').className = 'status-pill off';
    toast(e.message, 'err');
    return;
  }
  renderIndexStatus(state.config.index);
  state.form = new BuildForm(state.config, { onSubmit: submit });

  graph = new GraphView({ onShowTriples: (q) => { selectTab('triples'); triples.show(q); }, onSearch: openSearch });
  ontoTable = new OntologyTable();
  triples = new TriplesView({
    onFocus: (iri) => { selectTab('graph'); graph.focus(iri); },
    hasNode: (iri) => !!(graph.cy && graph.cy.getElementById(iri).nonempty()),
  });

  window.__knit = { graph, state }; // handle for automated screenshots and debugging
  $$('#tabs button').forEach((b) => b.addEventListener('click', () => selectTab(b.dataset.tab)));
  $('#copy-link').addEventListener('click', async () => toast((await copyText(location.href)) ? 'Link copied.' : 'Could not copy the link.'));
  $('#copy-ttl').addEventListener('click', () => state.runId && copyTtl(state.runId));
  $('#brand').addEventListener('click', (e) => { e.preventDefault(); goHome(); });
  $('#toggle-big').addEventListener('click', () => setBig(!document.documentElement.classList.contains('big')));
  bindDrawers();
  bindShortcuts();

  window.addEventListener('hashchange', route);
  route();
  setInterval(refreshStatus, 30000);
}

function renderIndexStatus(idx) {
  const pill = $('#index-status');
  pill.className = `status-pill ${idx.online ? 'on' : 'off'}`;
  $('span', pill).textContent = idx.online
    ? `Index online · ${compact(idx.labels)} labels · ${idx.sources.length} repositories`
    : 'Index offline';
  if (idx.online) $('#w-labels').textContent = `${compact(idx.labels)}`;
  state.form?.setOnline(idx.online);
}

async function refreshStatus() {
  try { const c = await api.config(); state.config.index = c.index; renderIndexStatus(c.index); } catch { /* keep last state */ }
}

function setBig(on) {
  document.documentElement.classList.toggle('big', on);
  $('#toggle-big').setAttribute('aria-pressed', String(on));
  localStorage.setItem('knit-big', on ? '1' : '0');
  setTimeout(() => graph?.cy?.resize(), 50);
}

// ------------------------------------------------------------------ routing
function route() {
  const m = location.hash.match(/run=([0-9a-f]{12})/);
  if (m && m[1] !== state.runId) follow(m[1], null, { fromLink: true });
  else if (!m && state.runId) goHome(false);
}

function goHome(clearHash = true) {
  state.follow++; state.runId = null; state.payload = null;
  if (clearHash && location.hash) history.pushState(null, '', location.pathname);
  $('#run').hidden = true; $('#welcome').hidden = false;
  state.form?.setBusy(false);
}

// ------------------------------------------------------------------ run lifecycle
async function submit(req) {
  state.form.setBusy(true);
  try {
    const { id } = await api.createRun(req);
    history.pushState(null, '', `#run=${id}`);
    await follow(id, req);
  } catch (e) {
    toast(e.message, 'err');
    state.form.setBusy(false);
  }
}

function describe(p) {
  const n = p.keywords.length;
  const srcs = p.sources && p.sources.length ? p.sources.map(sourceName).join(' + ') : 'all repositories';
  return { title: `${n} keyword${n === 1 ? '' : 's'} · ${srcs} · ${p.strategy}`,
    sub: p.keywords.slice(0, 8).join(' · ') + (n > 8 ? ` · and ${n - 8} more` : '') + (p.excluded?.length ? `  —  excluded: ${p.excluded.join(', ')}` : '') };
}

async function follow(id, params, { fromLink = false } = {}) {
  const token = ++state.follow;
  state.runId = id; state.payload = null;
  $('#welcome').hidden = true; $('#run').hidden = false;
  $('#results').hidden = true; $('#run-error').hidden = true;
  $('#progress').classList.remove('done');
  resetStepper();
  if (params) { const d = describe(params); $('#run-title').textContent = d.title; $('#run-sub').textContent = d.sub; }
  else { $('#run-title').textContent = 'Loading run…'; $('#run-sub').textContent = ''; }
  state.form.setBusy(true);
  window.scrollTo({ top: 0, behavior: 'smooth' });

  try {
    for (;;) {
      if (token !== state.follow) return;
      let st;
      try { st = await api.status(id); } catch (e) {
        if (e.status === 404) { showError(e.message); return; }
        await sleep(1200); continue;
      }
      if (token !== state.follow) return;
      renderStatus(st);
      if (st.status === 'done') {
        const payload = await api.result(id);
        if (token !== state.follow) return;
        if (fromLink || !params) state.form.setFromParams(payload.params);
        renderResults(payload, st);
        return;
      }
      if (st.status === 'error') { showError(st.error); return; }
      await sleep(st.status === 'queued' ? 900 : 350);
    }
  } finally {
    if (token === state.follow) state.form.setBusy(false);
  }
}

function resetStepper() {
  $$('#stepper li').forEach((li) => { li.className = ''; $('em', li).textContent = ''; });
  $('#progress-bar').style.width = '0%';
  $('#progress-msg').textContent = 'Starting…';
}

function renderStatus(st) {
  const idx = STAGES.indexOf(st.stage);
  $$('#stepper li').forEach((li, i) => {
    const stage = li.dataset.stage;
    li.className = st.status === 'done' || i < idx ? 'done' : i === idx && st.status === 'running' ? 'active' : '';
    if (st.status === 'error' && i === idx) li.className = 'failed';
    const t = st.stage_seconds[stage];
    $('em', li).textContent = t !== undefined ? secs(t) : i === idx && st.status === 'running' ? secs(st.stage_elapsed) : '';
  });
  $('#progress-bar').style.width = `${Math.round(st.progress * 100)}%`;
  $('#progress-msg').textContent = st.status === 'queued'
    ? `Waiting for ${st.queue_position} run${st.queue_position === 1 ? '' : 's'} ahead…`
    : `${st.message} · ${secs(st.elapsed)}`;
}

function showError(msg) {
  const box = $('#run-error');
  box.hidden = false;
  box.replaceChildren(h('b', {}, 'The run could not be completed'), msg || 'Unknown error');
  $('#progress').classList.add('done');
}

function renderResults(p, st) {
  state.payload = p;
  const d = describe(p.params);
  $('#run-title').textContent = d.title;
  $('#run-sub').textContent = d.sub;
  // final timings per stage
  const t = { ...st.stage_seconds, retrieve: p.summary.timings.retrieve, rank: p.summary.timings.rank };
  $$('#stepper li').forEach((li) => { li.className = 'done'; $('em', li).textContent = t[li.dataset.stage] !== undefined ? secs(t[li.dataset.stage]) : ''; });
  $('#progress').classList.add('done');

  $('#results').hidden = false;
  renderKpis(p);
  renderWarnings(p);
  $('#tb-keywords').textContent = `${p.summary.covered}/${p.summary.keywords}`;
  $('#tb-ontologies').textContent = fmt(p.ontologies.length);
  $('#tb-triples').textContent = compact(p.summary.triples);

  // point at the key field when BioPortal ontologies were skipped for lack of a key
  $('#bp-key').classList.toggle('attention', !!p.needs_bioportal_key);
  if (p.needs_bioportal_key && !$('#bp-key').hidden) $('#bp-key').scrollIntoView({ behavior: 'smooth', block: 'center' });

  const colors = ontologyColors(p);
  renderKeywords(p, colors, { onGraph: (iri) => { selectTab('graph'); graph.focus(iri); }, onSearch: openSearch });
  ontoTable.load(p, colors);
  renderStrategies(p, colors, state.config, { onRebuild: rebuildWith });
  triples.reset(p.id, p.summary.triples);
  renderExport(p);

  selectTab(state.tab === 'triples' || state.tab === 'export' ? 'graph' : state.tab);
  graph.render(p, p.id);
  if (!p.graph.nodes.length) {
    $('#legend').replaceChildren(h('button', { class: 'star' }, 'No classes were produced: see the notes above.'));
  }
}

function rebuildWith(code) {
  state.form.setStrategy(code);
  toast(`Rebuilding with ${code}…`);
  state.form.submit();
}

// ------------------------------------------------------------------ tabs
function selectTab(tab) {
  state.tab = tab;
  $$('#tabs button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === tab)));
  $$('.tab-panel').forEach((p) => { p.hidden = p.dataset.panel !== tab; });
  if (tab === 'graph') requestAnimationFrame(() => graph.onShow());
  if (tab === 'triples') triples.ensure();
  if (tab === 'export' && state.runId) ensureTtlPreview(state.runId);
}

// ------------------------------------------------------------------ drawers
function openDrawer(id) {
  closeDrawers();
  $('#scrim').hidden = false;
  $(id).hidden = false;
}
function closeDrawers() {
  $('#scrim').hidden = true;
  $$('.drawer').forEach((d) => { d.hidden = true; });
}

function bindDrawers() {
  $('#scrim').addEventListener('click', closeDrawers);
  $$('.drawer [data-close]').forEach((b) => b.addEventListener('click', closeDrawers));
  $('#open-search').addEventListener('click', () => openSearch());
  $('#open-history').addEventListener('click', openHistory);

  const srcBox = $('#search-sources');
  srcBox.replaceChildren(...state.config.index.sources.map((s) =>
    h('button', { class: 'chip on', type: 'button', 'data-src': s.name, onclick: (e) => {
      const on = !e.currentTarget.classList.contains('on');
      if (!on && $$('.chip.on', srcBox).length === 1) return;
      e.currentTarget.classList.toggle('on', on); runSearch();
    } }, sourceName(s.name))));
  $('#search-q').addEventListener('input', debounce(runSearch, 260));
}

function openSearch(q) {
  openDrawer('#search-drawer');
  const input = $('#search-q');
  if (typeof q === 'string') { input.value = q; runSearch(); }
  input.focus(); input.select();
}

let searchSeq = 0;
async function runSearch() {
  const q = $('#search-q').value.trim();
  const list = $('#search-results');
  if (!q) { list.replaceChildren(); $('#search-meta').textContent = ''; return; }
  const seq = ++searchSeq;
  const sources = $$('#search-sources .chip.on').map((c) => c.dataset.src);
  $('#search-meta').textContent = 'Searching…';
  let d;
  try { d = await api.search(q, sources, 15); } catch (e) { if (seq === searchSeq) $('#search-meta').textContent = e.message; return; }
  if (seq !== searchSeq) return;
  const already = new Set(state.form.keywords.map((k) => k.toLowerCase()));
  $('#search-meta').replaceChildren(`${d.results.length} closest labels in ${secs(d.seconds)}. `,
    already.has(q.toLowerCase()) ? '' : h('button', { class: 'link', type: 'button', onclick: (e) => addKeyword(q, e.currentTarget) }, `Add “${q}” as a keyword`));
  list.replaceChildren(...d.results.map((r) => h('li', {},
    h('div', { class: 'top' }, h('b', {}, r.label),
      h('span', { class: 'sim' }, h('span', { class: 'track' }, h('i', { style: { width: `${Math.max(0, r.similarity) * 100}%` } })), h('b', {}, r.similarity.toFixed(3))),
      h('span', { class: 'src' }, sourceName(r.source)),
      already.has(String(r.label).toLowerCase()) ? null
        : h('button', { class: 'btn ghost icon', type: 'button', title: 'Add this label as a keyword', onclick: (e) => addKeyword(r.label, e.currentTarget) }, svg(ICONS.plus))),
    h('ul', { class: 'entries' }, r.entries.map((e) => h('li', {}, h('span', { class: 'onto' }, h('span', {}, e.ontology)),
      h('a', { href: e.uri, target: '_blank', rel: 'noopener' }, e.qname))),
      r.n_entries > r.entries.length ? h('li', { class: 'muted' }, `and ${r.n_entries - r.entries.length} more classes with this label`) : null))));
}

function addKeyword(kw, btn) {
  const added = state.form.addKeywords([kw]);
  toast(added ? `Added “${kw}” to the keywords.` : `“${kw}” is already a keyword.`);
  if (btn) btn.remove();
}

async function openHistory() {
  openDrawer('#history-drawer');
  const list = $('#history-list');
  list.replaceChildren(h('li', { class: 'empty' }, 'Loading…'));
  let runs;
  try { runs = await api.runs(); } catch (e) { list.replaceChildren(h('li', { class: 'empty' }, e.message)); return; }
  if (!runs.length) { list.replaceChildren(h('li', { class: 'empty' }, 'No runs yet.')); return; }
  list.replaceChildren(...runs.map((r) => h('li', { class: r.id === state.runId ? 'current' : '' },
    h('button', { type: 'button', onclick: () => { closeDrawers(); if (r.id !== state.runId) { history.pushState(null, '', `#run=${r.id}`); follow(r.id, null, { fromLink: true }); } } },
      h('span', { class: 'h-top' }, h('span', { class: 'pill cur' }, r.strategy),
        (r.sources.length ? r.sources.map(sourceName).join(' + ') : 'all repositories'), ' · ', timeAgo(r.created),
        r.status !== 'done' ? h('span', { class: `pill ${r.status === 'error' ? 'failed' : 'cand'}` }, r.status) : null),
      h('span', { class: 'h-kw' }, r.keywords.join(' · ') + (r.n_keywords > r.keywords.length ? ` · +${r.n_keywords - r.keywords.length}` : '')),
      r.status === 'done' ? h('span', { class: 'h-stats' },
        `${fmt(r.classes)} classes · ${fmt(r.triples)} triples · ${r.ontologies_used} ontolog${r.ontologies_used === 1 ? 'y' : 'ies'} · ${r.covered}/${r.n_keywords} covered`) : null))));
}

// ------------------------------------------------------------------ shortcuts
function bindShortcuts() {
  document.addEventListener('keydown', (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || '');
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); state.form.submit(); return; }
    if (e.key === 'Escape') {
      if (!$('#scrim').hidden) closeDrawers();
      else if (!$('#node-panel').hidden) $('#node-panel .close')?.click();
      return;
    }
    if (e.key === '/' && !typing) { e.preventDefault(); openSearch(); }
  });
}

init();
