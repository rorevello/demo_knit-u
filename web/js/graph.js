// Interactive class hierarchy (Cytoscape.js + dagre), with class details on click.
import { $, $$, h, fill, ColorMap, svg, ICONS, toast, sourceName } from './util.js';
import { api } from './api.js';

const STYLE = [
  { selector: 'node', style: {
    'background-color': 'data(color)', width: 13, height: 13, label: 'data(label)', 'font-size': 10, color: '#2b3245',
    'text-valign': 'bottom', 'text-halign': 'center', 'text-margin-y': 3, 'text-wrap': 'ellipsis', 'text-max-width': 130,
    'min-zoomed-font-size': 7, 'border-width': 1.5, 'border-color': '#ffffff',
    'text-background-color': '#ffffff', 'text-background-opacity': 0.7, 'text-background-padding': 1, 'text-background-shape': 'roundrectangle',
    'transition-property': 'opacity', 'transition-duration': '120ms' } },
  { selector: 'node.matched', style: {
    shape: 'star', width: 30, height: 30, 'font-size': 13, 'font-weight': 700, 'border-width': 1.5, 'border-color': '#1f2937',
    'z-index': 10, 'text-max-width': 190, 'min-zoomed-font-size': 3 } },
  { selector: 'edge', style: {
    width: 1.2, 'line-color': '#b9bfcc', 'curve-style': 'bezier', 'target-arrow-shape': 'triangle', 'target-arrow-color': '#b9bfcc',
    'arrow-scale': 0.7, 'transition-property': 'opacity', 'transition-duration': '120ms' } },
  { selector: 'edge.equivalent', style: { 'line-style': 'dashed', 'line-color': '#E15759', 'target-arrow-shape': 'none', width: 1.6 } },
  { selector: 'edge.relation', style: {
    'line-style': 'dotted', 'line-color': '#B07AA1', 'target-arrow-color': '#B07AA1', label: 'data(label)', 'font-size': 8, color: '#7a4f74',
    'text-rotation': 'autorotate', 'min-zoomed-font-size': 7, 'text-background-color': '#fff', 'text-background-opacity': 0.8 } },
  { selector: 'node.side', style: { 'text-valign': 'center', 'text-halign': 'right', 'text-margin-x': 5, 'text-margin-y': 0,
    'text-max-width': 150, 'font-size': 11, 'min-zoomed-font-size': 5.5 } },
  { selector: 'node.side.matched', style: { 'font-size': 14, 'text-margin-x': 7, 'min-zoomed-font-size': 3 } },
  { selector: '.hidden', style: { display: 'none' } },
  { selector: '.faded', style: { opacity: 0.1 } },
  { selector: 'node.lineage', style: { 'border-color': '#4f46e5', 'border-width': 2.5, 'min-zoomed-font-size': 0, 'z-index': 9 } },
  { selector: 'edge.lineage', style: { 'line-color': '#4f46e5', 'target-arrow-color': '#4f46e5', width: 2.4, 'z-index': 9 } },
  { selector: 'node:selected', style: { 'border-color': '#4f46e5', 'border-width': 4, 'overlay-opacity': 0 } },
];

export class GraphView {
  constructor({ onShowTriples, onSearch }) {
    this.cy = null;
    this.layoutName = 'dagre';
    this.colors = new ColorMap();
    this.onShowTriples = onShowTriples;
    this.onSearch = onSearch;
    this.needsLayout = false;
    this.pinned = null; // selected node id
    this.groupFilter = null;
    this.bindToolbar();
  }

  bindToolbar() {
    $$('#layout-seg button').forEach((b) => b.addEventListener('click', () => {
      $$('#layout-seg button').forEach((x) => x.classList.toggle('on', x === b));
      this.layoutName = b.dataset.layout;
      this.runLayout();
    }));
    $('#g-fit').addEventListener('click', () => this.cy && this.cy.animate({ fit: { padding: 30 } }, { duration: 300 }));
    $('#g-png').addEventListener('click', () => this.savePng());
    $('#g-full').addEventListener('click', () => {
      const card = $('#graph-card');
      if (document.fullscreenElement) document.exitFullscreen(); else card.requestFullscreen?.();
    });
    document.addEventListener('fullscreenchange', () => setTimeout(() => { if (this.cy) { this.cy.resize(); this.cy.fit(undefined, 30); } }, 120));
    $('#show-relations').addEventListener('change', (e) => this.cy && this.cy.edges('.relation').toggleClass('hidden', !e.target.checked));
    $('#kw-focus').addEventListener('change', (e) => { if (e.target.value) this.focus(e.target.value); });
    const search = $('#node-search');
    const find = () => {
      const q = search.value.trim().toLowerCase();
      if (!q || !this.cy) return;
      const nodes = this.cy.nodes();
      const hit = nodes.filter((n) => n.data('label').toLowerCase() === q)[0]
        || nodes.filter((n) => n.data('label').toLowerCase().includes(q) || n.data('qname').toLowerCase().includes(q))[0];
      if (hit) this.focus(hit.id()); else toast(`No class matching “${search.value}”.`);
    };
    search.addEventListener('change', find);
    search.addEventListener('keydown', (e) => { if (e.key === 'Enter') find(); });
  }

  // ------------------------------------------------------------------ render
  render(payload, runId) {
    this.runId = runId;
    this.payload = payload;
    this.pinned = null;
    this.groupFilter = null;
    this.closePanel();
    const { nodes, edges } = payload.graph;

    // colour by IRI namespace, most frequent groups first (matched groups take the first colours)
    this.colors = new ColorMap();
    const counts = new Map();
    for (const n of nodes) counts.set(n.group, (counts.get(n.group) || 0) + 1);
    const matchedGroups = [...new Set(nodes.filter((n) => n.matched.length).map((n) => n.group))];
    const groups = [...matchedGroups, ...[...counts.keys()].filter((g) => !matchedGroups.includes(g)).sort((a, b) => counts.get(b) - counts.get(a))];
    groups.forEach((g) => this.colors.assign(g));

    const elements = [
      ...nodes.map((n) => ({
        group: 'nodes',
        data: { id: n.id, label: n.label, qname: n.qname, group: n.group, color: this.colors.get(n.group),
          kw: n.matched.map((m) => m.keyword).join(', ') },
        classes: n.matched.length ? 'matched' : '',
      })),
      ...edges.map((e) => ({ group: 'edges', data: { id: e.id, source: e.source, target: e.target, label: e.label || '' }, classes: e.kind })),
    ];
    if (this.cy) this.cy.destroy();
    this.cy = cytoscape({ container: $('#cy'), elements, style: STYLE, minZoom: 0.03, maxZoom: 3.5,
      boxSelectionEnabled: false });
    this.cy.edges('.relation').toggleClass('hidden', !$('#show-relations').checked);
    this.bindEvents();
    this.renderLegend(groups, counts, nodes.filter((n) => n.matched.length).length);
    this.renderPickers(payload);
    this.needsLayout = true;
    if ($('#cy').offsetWidth > 0) this.onShow();
  }

  onShow() {
    if (!this.cy) return;
    this.cy.resize();
    if (this.needsLayout) { this.needsLayout = false; this.runLayout(); }
  }

  runLayout() {
    if (!this.cy) return;
    const eles = this.cy.elements().not('.relation');
    const n = this.cy.nodes().length;
    const big = n > 700;
    // for readable graphs dagre reserves room for the labels; very large ones stay compact
    // hierarchy: horizontal tree, root on the left, labels on the right (like an ontology editor)
    this.cy.nodes().toggleClass('side', this.layoutName === 'dagre');
    const opts = this.layoutName === 'dagre'
      ? { name: 'dagre', rankDir: 'RL', nodeDimensionsIncludeLabels: n <= 500, nodeSep: big ? 3 : 5, rankSep: big ? 24 : 32,
        edgeSep: 4, fit: true, padding: 30, animate: false }
      : { name: 'cose', animate: false, fit: false, randomize: true, nodeRepulsion: () => 4000,
        idealEdgeLength: () => 40, edgeElasticity: () => 100, gravity: 1.2, componentSpacing: 30, numIter: big ? 600 : 1500 };
    try {
      const layout = eles.layout(opts);
      // network: a compact layout is roughly round; widen it to the (wide) canvas so it uses the space
      if (opts.name === 'cose') layout.one('layoutstop', () => { this.stretchToCanvas(2.2); this.cy.fit(undefined, 30); });
      layout.run();
    } catch (e) { console.error(e); this.cy.layout({ name: 'breadthfirst', directed: true, fit: true }).run(); }
    // with very wide hierarchies, start zoomed on the matched classes rather than on a tiny overview
    const matched = this.cy.nodes('.matched');
    if (this.layoutName === 'dagre' && matched.length && this.cy.zoom() < 0.35) this.cy.fit(matched.closedNeighborhood(), 60);
  }

  // scale x positions so the layout's aspect ratio approaches the canvas's (at most maxFactor)
  stretchToCanvas(maxFactor) {
    const nodes = this.cy.nodes(':visible');
    if (nodes.length < 3 || !this.cy.height()) return;
    const bb = nodes.boundingBox({ includeLabels: false });
    if (!bb.w || !bb.h) return;
    const k = Math.min(Math.max((this.cy.width() / this.cy.height()) / (bb.w / bb.h), 1), maxFactor);
    if (k === 1) return;
    const cx = bb.x1 + bb.w / 2;
    this.cy.batch(() => nodes.positions((n) => ({ x: cx + (n.position('x') - cx) * k, y: n.position('y') })));
  }

  bindEvents() {
    const cy = this.cy;
    cy.on('mouseover', 'node', (e) => { if (!this.pinned) this.highlight(e.target); $('#cy').style.cursor = 'pointer'; });
    cy.on('mouseout', 'node', () => { if (!this.pinned) this.clearHighlight(); $('#cy').style.cursor = ''; });
    cy.on('tap', 'node', (e) => this.select(e.target));
    cy.on('tap', (e) => { if (e.target === cy) { this.pinned = null; this.clearHighlight(); this.closePanel(); cy.$(':selected').unselect(); } });
  }

  lineage(node) {
    let col = node;
    const seen = new Set([node.id()]);
    const stack = [node];
    while (stack.length) {
      const n = stack.pop();
      n.outgoers('edge.subclass, edge.equivalent').forEach((e) => {
        col = col.union(e);
        const t = e.target();
        if (!seen.has(t.id())) { seen.add(t.id()); col = col.union(t); stack.push(t); }
      });
    }
    node.incomers('edge.subclass').forEach((e) => { col = col.union(e).union(e.source()); });
    return col;
  }

  highlight(node) {
    this.cy.batch(() => {
      this.cy.elements().removeClass('lineage').addClass('faded');
      this.lineage(node).removeClass('faded').addClass('lineage');
    });
  }

  clearHighlight() {
    this.cy.batch(() => this.cy.elements().removeClass('faded lineage'));
    if (this.groupFilter) this.applyGroupFilter(this.groupFilter);
  }

  select(node, { recentre = true } = {}) {
    this.pinned = node.id();
    this.cy.$(':selected').unselect();
    node.select();
    this.highlight(node);
    const wasOpen = !$('#node-panel').hidden;
    this.openPanel(node.id());
    if (!wasOpen) {
      this.cy.resize(); // the docked panel narrows the graph
      const x = node.renderedPosition().x;
      if (recentre && (x < 0 || x > this.cy.width())) this.cy.animate({ center: { eles: node } }, { duration: 250 });
    }
  }

  focus(iri) {
    if (!this.cy) return;
    const node = this.cy.getElementById(iri);
    if (!node || node.empty()) { toast('This class is not in the graph.'); return; }
    this.select(node, { recentre: false });
    this.cy.animate({ center: { eles: node }, zoom: Math.max(this.cy.zoom(), 1.15) }, { duration: 380 });
  }

  // ------------------------------------------------------------------ legend + pickers
  renderLegend(groups, counts, nMatched) {
    const box = $('#legend');
    const items = groups.slice(0, 14).map((g) => h('button', { type: 'button', title: `Highlight the ${counts.get(g)} classes with ${g} IRIs`,
      onclick: (e) => this.toggleGroup(g, e.currentTarget) }, h('i', { style: { background: this.colors.get(g) } }), `${g} · ${counts.get(g)}`));
    if (groups.length > 14) items.push(h('button', { type: 'button', class: 'star' }, `+${groups.length - 14} more`));
    box.replaceChildren(h('button', { type: 'button', class: 'star', title: 'Classes matched to a keyword' }, `★ ${nMatched} matched`), ...items);
  }

  toggleGroup(g, btn) {
    const on = this.groupFilter !== g;
    $$('#legend button').forEach((b) => b.classList.remove('on'));
    this.groupFilter = on ? g : null;
    this.pinned = null;
    this.cy.$(':selected').unselect();
    this.cy.batch(() => this.cy.elements().removeClass('faded lineage'));
    if (on) { btn.classList.add('on'); this.applyGroupFilter(g); }
  }

  applyGroupFilter(g) {
    this.cy.batch(() => {
      this.cy.elements().addClass('faded');
      this.cy.nodes().filter((n) => n.data('group') === g).removeClass('faded');
    });
  }

  renderPickers(payload) {
    const sel = $('#kw-focus');
    sel.replaceChildren(h('option', { value: '' }, 'Focus on a keyword…'),
      ...payload.keywords.filter((k) => k.chosen).map((k) => h('option', { value: k.chosen.uri }, k.keyword)));
    const list = $('#node-list');
    const labels = [...new Set(payload.graph.nodes.map((n) => n.label))].sort().slice(0, 4000);
    list.replaceChildren(...labels.map((l) => h('option', { value: l })));
    $('#node-search').value = '';
  }

  savePng() {
    if (!this.cy) return;
    const uri = this.cy.png({ full: true, scale: 2, bg: '#ffffff', maxWidth: 8000, maxHeight: 8000 });
    const a = h('a', { href: uri, download: `knit_graph_${this.runId.slice(0, 6)}.png` });
    document.body.append(a); a.click(); a.remove();
  }

  // ------------------------------------------------------------------ details panel
  closePanel() {
    const p = $('#node-panel');
    const wasOpen = !p.hidden;
    p.hidden = true; p.replaceChildren();
    if (wasOpen && this.cy) this.cy.resize();
  }

  async openPanel(iri) {
    const panel = $('#node-panel');
    panel.hidden = false;
    panel.replaceChildren(h('p', { class: 'muted' }, 'Loading…'));
    let d;
    try { d = await api.node(this.runId, iri); } catch (e) { panel.replaceChildren(h('p', {}, e.message)); return; }
    if (this.pinned !== iri) return; // another node was selected meanwhile

    const nav = (r) => h('li', {}, h('button', { class: 'nav', type: 'button', title: r.qname, onclick: () => this.focus(r.iri) }, r.label));
    const list = (items, max = 12) => h('ul', {}, items.slice(0, max).map(nav),
      items.length > max ? h('li', { class: 'muted' }, `and ${items.length - max} more`) : null);
    const section = (title, ...content) => [h('h4', {}, title), ...content];

    const otherRows = d.other.map((o) => h('tr', {},
      h('td', { title: o.predicate }, o.predicate_label || o.predicate),
      h('td', {}, o.iri && this.cy.getElementById(o.iri).nonempty()
        ? h('button', { class: 'nav', type: 'button', onclick: () => this.focus(o.iri) }, o.value)
        : o.iri ? h('a', { href: o.iri, target: '_blank', rel: 'noopener' }, o.value) : o.value)));

    fill(panel,
      h('button', { class: 'btn ghost icon close', type: 'button', title: 'Close', onclick: () => {
        this.pinned = null; this.clearHighlight(); this.cy.$(':selected').unselect(); this.closePanel(); } }, svg(ICONS.close)),
      h('h3', {}, d.label),
      h('a', { class: 'iri', href: d.iri, target: '_blank', rel: 'noopener', title: 'Open the IRI' }, d.qname !== d.iri ? `${d.qname}  ·  ${d.iri}` : d.iri),
      h('div', { class: 'kwchips' }, h('span', { class: 'kwchip' }, `${d.group} IRI`), h('span', { class: 'kwchip' }, `${d.n_triples} triples`)),
      d.matched.map((m) => h('div', { class: 'match' }, '★ Reused for keyword ', h('b', {}, `“${m.keyword}”`),
        h('br'), h('span', { class: 'muted small' }, `label “${m.label}” · similarity ${m.similarity.toFixed(3)} · from ${m.ontology} (${sourceName(m.source)})`))),
      d.definitions.length ? section('Definition', ...d.definitions.map((x) => h('p', {}, x))) : null,
      d.synonyms.length ? section('Synonyms', h('div', { class: 'kwchips' }, d.synonyms.map((s) => h('span', { class: 'kwchip' }, s)))) : null,
      d.parents.length ? section('Parent classes', list(d.parents)) : section('Parent classes', h('p', { class: 'muted' }, 'none (top of the hierarchy)')),
      d.children.length ? section(`Subclasses in this ontology (${d.children.length})`, list(d.children)) : null,
      d.equivalents.length ? section('Equivalent classes', list(d.equivalents)) : null,
      otherRows.length ? section('Other annotations and axioms', h('table', {}, h('tbody', {}, otherRows))) : null,
      h('div', { class: 'panel-actions' },
        h('button', { class: 'btn small', type: 'button', onclick: () => this.onShowTriples(d.qname !== d.iri ? d.qname : d.iri) }, 'Show triples'),
        h('button', { class: 'btn small', type: 'button', onclick: () => this.onSearch(d.label) }, svg(ICONS.search), 'Search index')),
    );
  }
}
