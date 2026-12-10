// Build panel: scenarios, keyword tokens, repositories, BioPortal key, criterion, advanced options.
import { $, $$, h, compact, sourceName, toast } from './util.js';

const MAX_LEN = 200;

export class BuildForm {
  constructor(config, { onSubmit }) {
    this.config = config;
    this.onSubmit = onSubmit;
    this.keywords = [];
    this.sources = new Set(['obo_fundry']);
    this.strategy = 'FOO';
    this.scenario = null;
    this.textMode = false;
    this.busy = false;
    this.online = config.index.online;

    this.renderScenarios();
    this.renderSources();
    this.renderStrategies();
    this.bindKeywords();
    this.bindAdvanced();
    this.bindKey();
    $('#build').addEventListener('click', () => this.submit());
    this.applyScenario(config.scenarios[0], { quiet: true });
  }

  // ------------------------------------------------------------------ scenarios
  renderScenarios() {
    const box = $('#scenarios');
    box.replaceChildren(...this.config.scenarios.map((s) =>
      h('button', { type: 'button', class: 'scenario', 'data-id': s.id, title: s.description, onclick: () => this.applyScenario(s) },
        h('b', {}, s.title), h('span', {}, s.tag))));
  }

  applyScenario(s, { quiet = false } = {}) {
    this.keywords = [...s.keywords];
    this.sources = new Set(s.sources);
    this.strategy = s.strategy;
    $('#excluded').value = (s.excluded || []).join('\n');
    $('#k').value = 10; $('#k-value').textContent = '10';
    if (this.textMode) $('#kw-text').value = this.keywords.join('\n');
    this.renderTokens(); this.syncSources(); this.syncStrategies();
    this.scenario = s.id;
    $$('.scenario').forEach((b) => b.classList.toggle('on', b.dataset.id === s.id));
    const note = $('#scenario-note');
    note.textContent = s.description; note.hidden = false;
    if (s.excluded && s.excluded.length) $('.advanced').open = true;
    if (!quiet) $('#token-input').blur();
    this.update();
  }

  touch() {
    if (!this.scenario) return;
    this.scenario = null;
    $$('.scenario').forEach((b) => b.classList.remove('on'));
    $('#scenario-note').hidden = true;
  }

  // ------------------------------------------------------------------ keywords
  bindKeywords() {
    const input = $('#token-input');
    $('#tokens').addEventListener('click', (e) => { if (e.target.id === 'tokens') input.focus(); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !(e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        if (input.value.trim()) { this.addKeywords([input.value]); input.value = ''; }
      } else if (e.key === 'Backspace' && !input.value && this.keywords.length) {
        this.removeKeyword(this.keywords.length - 1);
      }
    });
    input.addEventListener('paste', (e) => {
      const text = (e.clipboardData || window.clipboardData).getData('text');
      if (/[\n\r\t]/.test(text)) {
        e.preventDefault();
        this.addKeywords(text.split(/[\n\r\t]+/));
      }
    });
    input.addEventListener('blur', () => { if (input.value.trim()) { this.addKeywords([input.value]); input.value = ''; } });

    $('#kw-clear').addEventListener('click', () => {
      this.keywords = []; $('#kw-text').value = ''; this.touch(); this.renderTokens(); this.update();
      (this.textMode ? $('#kw-text') : input).focus();
    });
    $('#kw-mode').addEventListener('click', () => this.setTextMode(!this.textMode));
    $('#kw-text').addEventListener('input', () => {
      this.keywords = this.parse($('#kw-text').value.split('\n'));
      this.touch(); $('#kw-count').textContent = this.keywords.length; this.update();
    });
  }

  setTextMode(on) {
    this.textMode = on;
    $('#tokens').hidden = on;
    $('#kw-text').hidden = !on;
    $('#kw-mode').textContent = on ? 'Edit as tags' : 'Edit as text';
    if (on) { $('#kw-text').value = this.keywords.join('\n'); $('#kw-text').focus(); }
    else { this.renderTokens(); $('#token-input').focus(); }
  }

  parse(list) {
    const out = [];
    for (let raw of list) {
      let kw = String(raw || '').trim().replace(/\s+/g, ' ');
      if (!kw) continue;
      if (kw.length > MAX_LEN) kw = kw.slice(0, MAX_LEN);
      if (!out.some((k) => k.toLowerCase() === kw.toLowerCase())) out.push(kw);
    }
    return out;
  }

  addKeywords(list) {
    const before = this.keywords.length;
    this.keywords = this.parse([...this.keywords, ...list]);
    const max = this.config.max_keywords;
    if (this.keywords.length > max) { this.keywords = this.keywords.slice(0, max); toast(`At most ${max} keywords per run.`, 'err'); }
    if (this.keywords.length !== before) this.touch();
    if (this.textMode) $('#kw-text').value = this.keywords.join('\n');
    this.renderTokens(); this.update();
    return this.keywords.length - before;
  }

  removeKeyword(i) {
    this.keywords.splice(i, 1);
    this.touch(); this.renderTokens(); this.update();
  }

  renderTokens() {
    const box = $('#tokens');
    const input = $('#token-input');
    $$('.token', box).forEach((t) => t.remove());
    this.keywords.forEach((kw, i) => {
      const chip = h('span', { class: 'token', title: 'Click to edit' },
        h('span', {}, kw),
        h('button', { type: 'button', 'aria-label': `Remove ${kw}`, onclick: (e) => { e.stopPropagation(); this.removeKeyword(i); } }, '×'));
      chip.addEventListener('click', () => { this.removeKeyword(i); input.value = kw; input.focus(); });
      box.insertBefore(chip, input);
    });
    $('#kw-count').textContent = this.keywords.length;
  }

  // ------------------------------------------------------------------ repositories + key
  renderSources() {
    const box = $('#sources');
    box.replaceChildren(...this.config.index.sources.map((s) =>
      h('button', { type: 'button', class: 'source', 'data-src': s.name, 'aria-pressed': 'false', onclick: (e) => this.toggleSource(s.name, e.currentTarget) },
        h('span', { class: 'box' }),
        h('span', {}, h('b', {}, sourceName(s.name)),
          h('small', {}, s.ontologies ? `${compact(s.ontologies)} ontologies · ${compact(s.labels)} labels` : 'not available')))));
  }

  toggleSource(name, btn) {
    if (this.sources.has(name)) {
      if (this.sources.size === 1) {
        btn.classList.remove('shake'); void btn.offsetWidth; btn.classList.add('shake');
        toast('Select at least one repository.');
        return;
      }
      this.sources.delete(name);
    } else this.sources.add(name);
    this.touch(); this.syncSources(); this.update();
  }

  syncSources() {
    $$('.source').forEach((b) => {
      const on = this.sources.has(b.dataset.src);
      b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on));
    });
    $('#bp-key').hidden = !this.sources.has('bioportal');
  }

  bindKey() {
    const input = $('#bp-key-input');
    $('#bp-key-show').addEventListener('click', () => { input.type = input.type === 'password' ? 'text' : 'password'; });
    input.addEventListener('input', () => $('#bp-key').classList.remove('attention'));
    if (this.config.bioportal_server_key) {
      $('#bp-key-hint').append(' Optional here: the demo server has its own key.');
    }
  }

  // ------------------------------------------------------------------ criterion
  renderStrategies() {
    const box = $('#strategies');
    box.replaceChildren(...this.config.strategies.map((s) =>
      h('button', { type: 'button', class: 'strategy', role: 'radio', 'data-code': s.code, title: s.description,
        onclick: () => { this.strategy = s.code; this.touch(); this.syncStrategies(); } },
        h('b', {}, s.code), h('em', {}, s.name), h('span', {}, s.short))));
  }

  syncStrategies() {
    $$('.strategy').forEach((b) => {
      const on = b.dataset.code === this.strategy;
      b.classList.toggle('on', on); b.setAttribute('aria-checked', String(on));
    });
  }

  setStrategy(code) { this.strategy = code; this.syncStrategies(); }

  // ------------------------------------------------------------------ advanced + submit
  bindAdvanced() {
    $('#k').addEventListener('input', () => { $('#k-value').textContent = $('#k').value; });
    $('#excluded').addEventListener('input', () => this.touch());
  }

  setFromParams(p) {
    this.keywords = [...p.keywords];
    this.sources = new Set(p.sources && p.sources.length ? p.sources : this.config.index.sources.map((s) => s.name));
    this.strategy = p.strategy;
    $('#k').value = p.k; $('#k-value').textContent = p.k;
    $('#excluded').value = (p.excluded || []).join('\n');
    if (this.textMode) $('#kw-text').value = this.keywords.join('\n');
    this.renderTokens(); this.syncSources(); this.syncStrategies();
    const sc = this.config.scenarios.find((s) => s.id === p.scenario);
    if (sc) {
      this.scenario = sc.id;
      $$('.scenario').forEach((b) => b.classList.toggle('on', b.dataset.id === sc.id));
      $('#scenario-note').textContent = sc.description; $('#scenario-note').hidden = false;
    } else this.touch();
    this.update();
  }

  request() {
    const key = $('#bp-key-input').value.trim();
    return {
      keywords: [...this.keywords],
      sources: [...this.sources],
      strategy: this.strategy,
      k: Number($('#k').value),
      excluded: $('#excluded').value.split('\n').map((x) => x.trim()).filter(Boolean),
      bioportal_api_key: this.sources.has('bioportal') && key ? key : null,
      scenario: this.scenario,
    };
  }

  setOnline(online) { this.online = online; this.update(); }

  setBusy(busy) {
    this.busy = busy;
    const btn = $('#build');
    btn.lastChild.textContent = busy ? 'Building…' : 'Build ontology';
    this.update();
  }

  update() {
    const btn = $('#build');
    btn.disabled = this.busy || !this.online || this.keywords.length === 0;
    btn.title = !this.online ? 'The semantic index is offline' : this.keywords.length === 0 ? 'Add at least one keyword' : '';
  }

  submit() {
    const input = $('#token-input');
    if (input.value.trim()) { this.addKeywords([input.value]); input.value = ''; }
    if (this.busy) return;
    if (!this.keywords.length) { toast('Add at least one keyword.'); input.focus(); return; }
    if (!this.online) { toast('The semantic index is offline.', 'err'); return; }
    this.onSubmit(this.request());
  }
}
