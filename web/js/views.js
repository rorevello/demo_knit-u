// Result views: KPIs, warnings, keywords, ontology ranking, criteria comparison, triples, export.
import { $, $$, h, fill, fmt, secs, bytes, svg, ICONS, ColorMap, sourceName, debounce, copyText, toast } from './util.js';
import { api } from './api.js';

// ------------------------------------------------------------------ shared bits
export function ontologyColors(payload) {
  const colors = new ColorMap();
  payload.ontologies.filter((o) => o.status === 'used').forEach((o) => colors.assign(o.key));
  for (const s of Object.values(payload.strategies.by_strategy)) s.ontologies.forEach((k) => colors.assign(k));
  return colors;
}

const ontoBadge = (o, colors, { withSource = false } = {}) => h('span', { class: 'onto', title: o.id },
  h('i', { style: { background: colors.get(o.key) } }), h('span', {}, o.name),
  withSource ? h('span', { class: 'src' }, sourceName(o.source)) : null);

const simBar = (s) => h('span', { class: 'sim', title: `cosine similarity ${s}` },
  h('span', { class: 'track' }, h('i', { style: { width: `${Math.max(0, Math.min(1, s)) * 100}%` } })), h('b', {}, s.toFixed(3)));

function iconBtn(icon, title, onclick) {
  return h('button', { class: 'btn ghost icon', type: 'button', title, 'aria-label': title, onclick }, svg(ICONS[icon]));
}

// ------------------------------------------------------------------ KPIs + warnings
export function renderKpis(p) {
  const s = p.summary;
  const t = s.timings;
  const kpi = (value, label, cls = '') => h('div', { class: `kpi ${cls}` }, h('b', {}, value), h('span', {}, label));
  $('#kpis').replaceChildren(
    kpi(fmt(s.classes), 'classes', s.classes ? '' : 'warn'),
    kpi(fmt(s.triples), 'triples'),
    kpi(fmt(s.ontologies_used), s.ontologies_used === 1 ? 'ontology reused' : 'ontologies reused', s.ontologies_used ? '' : 'warn'),
    kpi(`${s.covered}/${s.keywords}`, 'keywords covered', s.covered < s.keywords ? 'warn' : ''),
    kpi(secs(t.total), `retrieve ${secs(t.retrieve)} · rank ${secs(t.rank)} · extract ${secs(t.extract)}`),
  );
}

export function renderWarnings(p) {
  const box = $('#warnings');
  if (!p.warnings.length) { box.hidden = true; return; }
  box.hidden = false;
  fill(box, h('b', {}, p.warnings.length === 1 ? 'One note about this run' : `${p.warnings.length} notes about this run`),
    h('ul', {}, p.warnings.map((w) => h('li', {}, w))),
    p.needs_bioportal_key ? h('div', { class: 'keyhint' }, '🔑 Enter a BioPortal API key in step 3 (Repositories) to download BioPortal ontologies.') : null);
}

// ------------------------------------------------------------------ keywords
export function renderKeywords(p, colors, { onGraph, onSearch }) {
  const byKey = new Map(p.ontologies.map((o) => [o.key, o]));
  const onto = (c) => {
    const o = byKey.get(c.ontology_key) || { key: c.ontology_key, name: c.ontology_name, source: c.source, id: '' };
    return h('div', {}, ontoBadge(o, colors), h('div', { class: 'rank' }, `${sourceName(c.source)} · ranked #${c.rank ?? '–'}`));
  };
  const rows = [];
  for (const k of p.keywords) {
    const c = k.chosen;
    const altRows = k.alternatives.map((a) => h('tr', { class: 'sub', hidden: true },
      h('td', { class: 'muted' }, '↳ alternative'),
      h('td', {}, h('span', { class: 'lbl' }, a.label), h('a', { class: 'qn', href: a.uri, target: '_blank', rel: 'noopener' }, a.qname)),
      h('td', {}, onto(a)), h('td', {}, simBar(a.similarity)), h('td', {})));
    const toggle = k.alternatives.length
      ? h('button', { class: 'btn small', type: 'button', onclick: (e) => {
        const open = altRows[0].hidden;
        altRows.forEach((r) => { r.hidden = !open; });
        e.currentTarget.textContent = open ? 'Hide' : `+${k.alternatives.length}`;
      } }, `+${k.alternatives.length}`)
      : h('span', { class: 'muted' }, '—');
    rows.push(h('tr', { class: c ? '' : 'uncovered' },
      h('td', {}, h('span', { class: 'lbl' }, k.keyword)),
      c ? h('td', {}, h('span', { class: 'lbl' }, c.label), h('a', { class: 'qn', href: c.uri, target: '_blank', rel: 'noopener' }, c.qname))
        : h('td', { class: 'muted' }, k.reason || 'not covered'),
      h('td', {}, c ? onto(c) : '—'),
      h('td', {}, c ? simBar(c.similarity) : ''),
      h('td', {}, h('div', { class: 'row-actions' }, toggle,
        c ? iconBtn('graph', 'Show in the graph', () => onGraph(c.uri)) : null,
        iconBtn('search', 'Search the index for this keyword', () => onSearch(k.keyword)))),
    ), ...altRows);
  }
  $('#kw-table').replaceChildren(
    h('thead', {}, h('tr', {}, h('th', {}, 'Keyword'), h('th', {}, 'Reused class'), h('th', {}, 'Ontology'), h('th', {}, 'Similarity'),
      h('th', { style: { textAlign: 'right' } }, 'Alternatives'))),
    h('tbody', {}, rows));
}

// ------------------------------------------------------------------ ontologies
export class OntologyTable {
  constructor() {
    this.sortKey = 'rank'; this.sortDir = 1; this.filter = ''; this.show = 'all'; this.showAll = false;
    $('#onto-filter').addEventListener('input', debounce((e) => { this.filter = e.target.value.trim().toLowerCase(); this.render(); }, 150));
    $$('#onto-seg button').forEach((b) => b.addEventListener('click', () => {
      $$('#onto-seg button').forEach((x) => x.classList.toggle('on', x === b)); this.show = b.dataset.show; this.render();
    }));
    $('#onto-more').addEventListener('click', () => { this.showAll = true; this.render(); });
  }

  load(p, colors) {
    this.p = p; this.colors = colors; this.sortKey = 'rank'; this.sortDir = 1; this.showAll = false;
    this.render();
  }

  render() {
    const { p, colors } = this;
    if (!p) return;
    const strat = p.params.strategy;
    let rows = p.ontologies.filter((o) => (this.show === 'all' || o.status === this.show)
      && (!this.filter || o.name.toLowerCase().includes(this.filter) || o.id.toLowerCase().includes(this.filter) || o.source.includes(this.filter)));
    const key = this.sortKey, dir = this.sortDir;
    rows = [...rows].sort((a, b) => {
      const x = a[key], y = b[key];
      if (x === null || x === undefined) return 1;
      if (y === null || y === undefined) return -1;
      return (typeof x === 'string' ? x.localeCompare(y) : x - y) * dir;
    });
    const total = rows.length;
    const shown = this.showAll ? rows : rows.slice(0, 100);
    $('#onto-more').hidden = shown.length >= total;
    $('#onto-more').textContent = `Show all ${fmt(total)}`;

    const max = {};
    for (const c of ['FOO', 'TNC', 'SCO', 'SCD']) max[c] = Math.max(...p.ontologies.map((o) => (o[c] ?? 0)), 1e-9);
    const scale = (c, v) => (v === null || v === undefined ? 0 : c === 'TNC' ? Math.log10(v + 1) / Math.log10(max.TNC + 1) : v / max[c]);
    const num = (c, v, digits) => h('td', { class: `num ${c === strat ? 'active-col' : ''}` },
      h('span', { class: 'mini' }, v === null || v === undefined ? '—' : digits === undefined ? fmt(v) : Number(v).toPrecision(digits),
        h('span', { class: 'track' }, h('i', { style: { width: `${scale(c, v) * 100}%` } }))));
    const th = (label, k, cls = '') => h('th', { class: `sortable ${cls}`, title: 'Sort', onclick: () => {
      if (this.sortKey === k) this.sortDir *= -1; else { this.sortKey = k; this.sortDir = ['FOO', 'TNC'].includes(k) ? -1 : 1; }
      this.render();
    } }, label, this.sortKey === k ? (this.sortDir === 1 ? ' ▲' : ' ▼') : '');

    $('#onto-table').replaceChildren(
      h('thead', {}, h('tr', {},
        th('#', 'rank', 'num'), th('Ontology', 'name'), th('Source', 'source'),
        th('FOO', 'FOO', `num ${strat === 'FOO' ? 'active-col' : ''}`), th('TNC', 'TNC', `num ${strat === 'TNC' ? 'active-col' : ''}`),
        th('SCO ↓', 'SCO', `num ${strat === 'SCO' ? 'active-col' : ''}`), th('SCD ↓', 'SCD', `num ${strat === 'SCD' ? 'active-col' : ''}`),
        h('th', {}, 'Status'), h('th', {}, 'Keywords assigned'))),
      h('tbody', {}, shown.map((o) => h('tr', {},
        h('td', { class: 'num' }, o.rank),
        h('td', {}, o.link ? h('a', { href: o.link, target: '_blank', rel: 'noopener', title: o.id }, ontoBadge(o, colors)) : ontoBadge(o, colors)),
        h('td', {}, h('span', { class: 'src' }, sourceName(o.source))),
        num('FOO', o.FOO), num('TNC', o.TNC), num('SCO', o.SCO, 3), num('SCD', o.SCD, 3),
        h('td', {}, o.status === 'used' ? h('span', { class: 'pill used' }, 'reused')
          : o.status === 'failed' ? h('span', { class: 'pill failed', title: o.error || '' }, 'failed') : h('span', { class: 'pill cand' }, 'candidate'),
        o.status === 'failed' && o.error ? h('div', { class: 'rank' }, o.error) : null),
        h('td', {}, h('div', { class: 'kwchips' }, o.keywords.slice(0, 6).map((k) => h('span', { class: 'kwchip' }, k)),
          o.keywords.length > 6 ? h('span', { class: 'kwchip' }, `+${o.keywords.length - 6}`) : null))))));
  }
}

// ------------------------------------------------------------------ criteria comparison
export function renderStrategies(p, colors, config, { onRebuild }) {
  const byKey = new Map(p.ontologies.map((o) => [o.key, o]));
  const cur = p.params.strategy;
  const by = p.strategies.by_strategy;
  const name = (k) => (byKey.get(k) || { name: k.split('|').pop() }).name;
  const badge = (k) => ontoBadge(byKey.get(k) || { key: k, name: name(k), source: k.split('|')[0], id: k }, colors);

  $('#agreement').replaceChildren('All four criteria agree on ', h('b', {}, `${p.strategies.agreement} of ${p.keywords.length}`), ' keywords.');
  $('#strategy-cards').replaceChildren(...config.strategies.map((s) => {
    const d = by[s.code];
    const counts = {};
    Object.values(d.assign).forEach((k) => { counts[k] = (counts[k] || 0) + 1; });
    return h('article', { class: `scard ${s.code === cur ? 'current' : ''}` },
      h('header', {}, h('b', {}, s.code), h('span', {}, s.name), s.code === cur ? h('span', { class: 'pill cur' }, 'used in this run') : null),
      h('div', { class: 'stats' }, `${d.ontologies.length} ${d.ontologies.length === 1 ? 'ontology' : 'ontologies'} · ${d.covered}/${p.keywords.length} keywords`),
      h('ol', {}, d.ontologies.slice(0, 8).map((k) => h('li', {}, badge(k), h('span', { class: 'muted small' }, ` ${counts[k] || 0} kw`))),
        d.ontologies.length > 8 ? h('li', { class: 'muted' }, `and ${d.ontologies.length - 8} more`) : null),
      s.code === cur ? null : h('button', { class: 'btn small', type: 'button', onclick: () => onRebuild(s.code) }, `Build with ${s.code}`));
  }));

  const codes = config.strategies.map((s) => s.code);
  $('#strategy-matrix').replaceChildren(
    h('thead', {}, h('tr', {}, h('th', {}, 'Keyword'), codes.map((c) => h('th', { class: c === cur ? 'active-col' : '' }, c)))),
    h('tbody', {}, p.keywords.map((k) => h('tr', {}, h('td', {}, h('span', { class: 'lbl' }, k.keyword)),
      codes.map((c) => {
        const v = by[c].assign[k.keyword];
        const differs = c !== cur && v !== by[cur].assign[k.keyword];
        return h('td', { class: `${c === cur ? 'active-col' : ''} ${differs ? 'diff' : ''} ${v ? '' : 'none'}`,
          title: differs ? `Differs from ${cur}` : '' }, v ? badge(v) : '—');
      })))));
}

// ------------------------------------------------------------------ triples
export class TriplesView {
  constructor({ onFocus, hasNode }) {
    this.onFocus = onFocus; this.hasNode = hasNode;
    this.offset = 0; this.q = ''; this.runId = null; this.loaded = false;
    $('#triples-filter').addEventListener('input', debounce((e) => { this.q = e.target.value; this.offset = 0; this.fetch(); }, 280));
  }

  reset(runId, total) {
    this.runId = runId; this.total = total; this.offset = 0; this.q = ''; this.loaded = false;
    $('#triples-filter').value = '';
  }

  show(q) { $('#triples-filter').value = q; this.q = q; this.offset = 0; this.fetch(); }

  ensure() { if (!this.loaded) this.fetch(); }

  async fetch() {
    this.loaded = true;
    const runId = this.runId;
    let d;
    try { d = await api.triples(runId, this.q, this.offset, 100); } catch (e) { toast(e.message, 'err'); return; }
    if (runId !== this.runId) return;
    const cell = (text, iri) => (iri && this.hasNode(iri)
      ? h('button', { type: 'button', title: 'Show in the graph', onclick: () => this.onFocus(iri) }, text) : text);
    $('#triples-count').textContent = this.q
      ? `${fmt(d.total)} of ${fmt(this.total)} triples match “${this.q}”.`
      : `${fmt(this.total)} triples in the generated ontology. Click a subject to see it in the graph.`;
    $('#triples-table').replaceChildren(
      h('thead', {}, h('tr', {}, h('th', {}, 'Subject'), h('th', {}, 'Predicate'), h('th', {}, 'Object'))),
      h('tbody', {}, d.rows.map((r) => h('tr', {},
        h('td', {}, cell(r.s, r.s_iri)), h('td', {}, r.p), h('td', { class: r.literal ? 'lit' : '' }, cell(r.o, r.o_iri))))));
    const pager = $('#triples-pager');
    const from = d.total ? d.offset + 1 : 0, to = Math.min(d.offset + 100, d.total);
    pager.replaceChildren(
      h('button', { class: 'btn small', type: 'button', disabled: d.offset === 0, onclick: () => { this.offset = Math.max(0, this.offset - 100); this.fetch(); } }, '← Previous'),
      h('span', {}, `${fmt(from)}–${fmt(to)} of ${fmt(d.total)}`),
      h('button', { class: 'btn small', type: 'button', disabled: to >= d.total, onclick: () => { this.offset += 100; this.fetch(); } }, 'Next →'));
  }
}

// ------------------------------------------------------------------ export
const FORMATS = [
  ['owl', 'OWL (RDF/XML)', 'Open it in Protégé or any OWL tool.'],
  ['ttl', 'Turtle', 'Compact, readable RDF.'],
  ['csv', 'CSV', 'One triple per row, for spreadsheets.'],
  ['html', 'HTML graph', 'Standalone interactive graph, works offline.'],
  ['json', 'JSON report', 'Keywords, selection, ranking and timings.'],
];

export function renderExport(p) {
  $('#downloads').replaceChildren(...FORMATS.filter(([f]) => p.files[f]).map(([f, title, desc]) =>
    h('a', { class: 'dl', href: api.downloadUrl(p.id, f), download: p.files[f].name },
      h('b', {}, svg(ICONS.down), title), h('span', {}, desc), h('em', {}, `${p.files[f].name} · ${bytes(p.files[f].size)}`))));
  $('#ttl-preview').textContent = '…';
  $('#ttl-preview').dataset.loaded = '';
}

export async function ensureTtlPreview(runId) {
  const pre = $('#ttl-preview');
  if (pre.dataset.loaded === runId) return;
  pre.dataset.loaded = runId;
  try { pre.textContent = await api.previewTtl(runId); } catch (e) { pre.textContent = e.message; }
}

export async function copyTtl(runId) {
  try {
    const text = await (await fetch(api.downloadUrl(runId, 'ttl'))).text();
    toast((await copyText(text)) ? `Copied ${fmt(text.split('\n').length)} lines of Turtle.` : 'Could not copy.');
  } catch { toast('Could not copy.', 'err'); }
}
