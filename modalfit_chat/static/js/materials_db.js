/* ============================================================================
   ModalFit -- materials database panel
   Builds a slab model from the server's read-only materials-db snapshot
   (via /api/materials/*) and loads it exactly like an uploaded model.

   Self-contained: injects its own button (next to "Load model") and modal,
   and reuses app.js globals api(), toast(), state, applyModelPayload(),
   runPredictForActive(). Loaded by app.js at init.
   ============================================================================ */
(function () {
  'use strict';

  const mdb = {
    status: null,
    materials: [],
    variantsCache: new Map(),   // name -> variants payload (or Error)
    layers: [],                 // [{uid, material, choice, thickness, rough, tmin, tmax}]
    substrate: { material: '', choice: '', rough: '4' },   // '' until defaults load
    substrateOptions: null,     // {library:[{value,label}], default}
    nextUid: 1,
  };

  // ── DOM scaffolding ───────────────────────────────────────────────────────

  function el(tag, attrs = {}, ...children) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') e.className = v;
      else if (k === 'text') e.textContent = v;
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? '' : v);
    }
    children.flat().forEach(c => c != null && e.appendChild(typeof c === 'string' ? document.createTextNode(c) : c));
    return e;
  }

  function buildModal() {
    const overlay = el('div', { class: 'modal-overlay', id: 'modal-materials', hidden: true });
    const modal = el('div', { class: 'modal modal-wide mdb-modal', role: 'dialog', 'aria-labelledby': 'mdb-title' });

    const header = el('div', { class: 'modal-header' },
      el('h3', { id: 'mdb-title', text: 'Build from materials database' }),
      el('button', { class: 'modal-close', 'aria-label': 'Close', text: '\u00d7', onclick: close }));

    const body = el('div', { class: 'modal-body' },
      el('div', { class: 'mdb-status', id: 'mdb-status' }),
      el('div', { class: 'mdb-ids' },
        el('label', { class: 'mdb-field' }, el('span', { class: 'field-label', text: 'Stack ID' }),
          el('input', { id: 'mdb-stack-id', class: 'mdb-text', placeholder: 'auto' })),
        el('label', { class: 'mdb-field' }, el('span', { class: 'field-label', text: 'Sample ID' }),
          el('input', { id: 'mdb-sample-id', class: 'mdb-text', placeholder: 'same as stack ID' }))),
      el('div', { class: 'mdb-stack' },
        el('div', { class: 'mdb-boundary', text: 'Ambient \u2014 air (SLD 0, n = 1)' }),
        el('div', { class: 'mdb-colhead' },
          el('span', { text: '' }), el('span', { text: 'Material' }), el('span', { text: 'Phase / optical data' }),
          el('span', { text: 'd (\u00c5)' }), el('span', { text: '\u03c3 above (\u00c5)' }),
          el('span', { text: 'd min\u2013max' }), el('span', { text: '' })),
        el('div', { id: 'mdb-layers' }),
        el('button', { class: 'btn btn-mini mdb-add', text: '+ Add layer', onclick: () => { addLayer(); renderLayers(); } }),
        el('div', { class: 'mdb-substrate', id: 'mdb-substrate' })),
      el('p', { class: 'hint', text:
        'Top row sits against the ambient. Roughness belongs to the interface above each layer; ' +
        'the substrate roughness is the film/substrate interface. Tabulated n,k and SLDs come from ' +
        'the database; densities marked verified stay fixed during fits.' }),
      el('datalist', { id: 'mdb-material-names' }));

    const footer = el('div', { class: 'modal-footer' },
      el('button', { class: 'btn btn-ghost', text: 'Cancel', onclick: close }),
      el('button', { class: 'btn btn-accent', id: 'mdb-build', text: 'Build & load model', onclick: build }));

    modal.append(header, body, footer);
    overlay.appendChild(modal);
    overlay.addEventListener('click', e => { if (e.target === overlay) close(); });
    document.body.appendChild(overlay);
  }

  function injectButton() {
    const anchor = document.getElementById('btn-load-model');
    if (!anchor || document.getElementById('btn-materials-db')) return;
    const btn = el('button', {
      id: 'btn-materials-db', class: anchor.className || 'btn',
      text: 'Materials DB\u2026', onclick: open,
    });
    anchor.insertAdjacentElement('afterend', btn);
  }

  // ── Status / data ─────────────────────────────────────────────────────────

  async function refreshStatus() {
    try {
      mdb.status = await api('/api/materials/status');
    } catch (err) {
      mdb.status = { available: false, reason: err.message };
    }
    const btn = document.getElementById('btn-materials-db');
    if (btn) {
      btn.disabled = !mdb.status.available;
      btn.title = mdb.status.available
        ? `Materials database ${mdb.status.release} \u2014 ${mdb.status.n_materials} materials`
        : (mdb.status.reason || 'Materials database unavailable');
    }
  }

  function renderStatus() {
    const s = mdb.status || {};
    const box = document.getElementById('mdb-status');
    if (!s.available) {
      box.className = 'mdb-status bad';
      box.textContent = s.reason || 'Materials database unavailable.';
      return;
    }
    const verified = s.sha256_verified === true ? ' \u2713 checksum'
      : s.sha256_verified === false ? ' \u2717 checksum mismatch' : '';
    box.className = 'mdb-status';
    box.textContent = `release ${s.release} \u00b7 ${s.n_materials} materials \u00b7 sha256 ${String(s.sha256).slice(0, 12)}${verified}`;
    box.title = s.path;
  }

  async function loadMaterials() {
    if (mdb.materials.length) return;
    const data = await api('/api/materials/list');
    mdb.materials = data.materials || [];
    const dl = document.getElementById('mdb-material-names');
    dl.innerHTML = '';
    mdb.materials.forEach(m => dl.appendChild(el('option', { value: m.name, label: m.formula })));
  }

  async function getVariants(name) {
    if (!name) return null;
    if (mdb.variantsCache.has(name)) return mdb.variantsCache.get(name);
    let v;
    try {
      v = await api(`/api/materials/variants?name=${encodeURIComponent(name)}`);
    } catch (err) {
      v = new Error(err.message);
    }
    mdb.variantsCache.set(name, v);
    return v;
  }

  // Options for the phase/optical-data select. The exporter takes ONE
  // dataset_label that picks the polymorph and, if it is a full optical
  // label, the optical axis too. Polymorph-less materials take none (the
  // exporter picks isotropic -> o-ray and says so in the load log).
  function choicesFor(v) {
    const out = [];
    v.polymorphs.forEach(p => {
      const dens = p.density_g_cm3 != null ? `${Number(p.density_g_cm3).toFixed(3)} g/cm\u00b3` : 'no density';
      const tag = p.density_confidence === 'verified' ? 'verified'
        : p.density_confidence === 'bulk_approximation' ? 'bulk approx.' : '';
      const base = p.polymorph || '';
      if (p.optical_axes.length > 1) {
        // One option per optical axis (o/e-ray, alpha/beta/gamma): the
        // layer is modeled isotropically with the chosen axis.
        p.optical_axes.forEach(a => {
          const parts = a.split(' | ');
          const rest = (p.polymorph ? parts.slice(1) : parts).join(' \u00b7 ');
          out.push({ value: a, text: base ? `${base} \u00b7 ${rest}` : rest,
                     poly: p, disabled: !p.exportable, dens, tag });
        });
      } else {
        const only = p.optical_axes[0] ? ` \u00b7 ${p.optical_axes[0].split(' | ').pop()}` : '';
        out.push({ value: p.polymorph || '', text: (base || 'single phase') + only, poly: p,
                   disabled: !p.exportable, dens, tag });
      }
    });
    return out;
  }

  // ── Layer model ───────────────────────────────────────────────────────────

  function addLayer(init = {}) {
    mdb.layers.push({ uid: mdb.nextUid++, material: '', choice: '', thickness: '', rough: '3',
                      tmin: '', tmax: '', ...init });
  }

  function move(i, delta) {
    const j = i + delta;
    if (j < 0 || j >= mdb.layers.length) return;
    [mdb.layers[i], mdb.layers[j]] = [mdb.layers[j], mdb.layers[i]];
    renderLayers();
  }

  function numInput(value, onchange, attrs = {}) {
    return el('input', { class: 'num-mini', type: 'number', min: '0', step: 'any', value,
                         onchange: e => onchange(e.target.value), ...attrs });
  }

  async function phaseCell(rec, badge) {
    const sel = el('select', { class: 'mdb-select', disabled: true },
      el('option', { value: '', text: rec.material ? 'loading\u2026' : '\u2014' }));
    badge.textContent = '';
    if (!rec.material) return sel;
    getVariants(rec.material).then(v => {
      sel.innerHTML = '';
      if (!v || v instanceof Error) {
        sel.appendChild(el('option', { value: '', text: 'not found' }));
        badge.className = 'mdb-badge bad';
        badge.textContent = v ? v.message : '';
        return;
      }
      const choices = choicesFor(v);
      choices.forEach(c => sel.appendChild(el('option', { value: c.value, text: c.text, disabled: c.disabled })));
      if (!choices.some(c => c.value === rec.choice && !c.disabled)) {
        const first = choices.find(c => !c.disabled);
        rec.choice = first ? first.value : '';
      }
      sel.value = rec.choice;
      sel.disabled = choices.length < 2;
      const showBadge = () => {
        const c = choices.find(cc => cc.value === sel.value);
        if (!c || c.disabled) {
          badge.className = 'mdb-badge bad';
          badge.textContent = v.known_exclusion ? 'known exclusion \u2014 no citable density' : 'not exportable';
          return;
        }
        badge.className = 'mdb-badge ' + (c.tag === 'verified' ? 'ok' : 'approx');
        badge.textContent = `${v.formula} \u00b7 \u03c1 ${c.dens}${c.tag ? ' \u00b7 ' + c.tag : ''}`;
      };
      showBadge();
      sel.addEventListener('change', () => { rec.choice = sel.value; showBadge(); });
    });
    return sel;
  }

  function materialInput(rec, rerender) {
    return el('input', {
      class: 'mdb-text', list: 'mdb-material-names', value: rec.material,
      placeholder: 'name or formula', spellcheck: 'false',
      onchange: e => { rec.material = e.target.value.trim(); rec.choice = ''; rerender(); },
    });
  }

  function renderLayers() {
    const root = document.getElementById('mdb-layers');
    root.innerHTML = '';
    if (!mdb.layers.length) {
      root.appendChild(el('p', { class: 'hint mdb-empty', text: 'No film layers yet.' }));
    }
    mdb.layers.forEach((rec, i) => {
      const badge = el('div', { class: 'mdb-badge' });
      const row = el('div', { class: 'mdb-row' });
      const order = el('div', { class: 'mdb-order' },
        el('button', { class: 'mdb-icon', title: 'Move toward ambient', 'aria-label': 'Move up',
                       text: '\u25b2', disabled: i === 0, onclick: () => move(i, -1) }),
        el('button', { class: 'mdb-icon', title: 'Move toward substrate', 'aria-label': 'Move down',
                       text: '\u25bc', disabled: i === mdb.layers.length - 1, onclick: () => move(i, 1) }));
      const phaseSlot = el('div');
      phaseCell(rec, badge).then(sel => phaseSlot.appendChild(sel));
      row.append(
        order,
        el('div', {}, materialInput(rec, renderLayers), badge),
        phaseSlot,
        numInput(rec.thickness, v => { rec.thickness = v; }, { placeholder: 'required' }),
        numInput(rec.rough, v => { rec.rough = v; }),
        el('div', { class: 'mdb-range' },
          numInput(rec.tmin, v => { rec.tmin = v; }, { placeholder: 'auto' }),
          numInput(rec.tmax, v => { rec.tmax = v; }, { placeholder: 'auto' })),
        el('button', { class: 'mdb-icon mdb-remove', title: 'Remove layer', 'aria-label': 'Remove layer',
                       text: '\u00d7', onclick: () => { mdb.layers.splice(i, 1); renderLayers(); } }));
      root.appendChild(row);
    });
  }

  function substrateSelect(rec, rerender) {
    const sel = el('select', { class: 'mdb-select', onchange: e => {
      rec.material = e.target.value; rec.choice = ''; rerender(); } });
    const lib = el('optgroup', { label: 'ModalFit substrates (constant n,k)' });
    (mdb.substrateOptions?.library || []).forEach(s =>
      lib.appendChild(el('option', { value: s.value, text: s.label })));
    const db = el('optgroup', { label: 'Materials database' });
    mdb.materials.forEach(m => db.appendChild(el('option', { value: m.name, text: `${m.name} (${m.formula})` })));
    sel.append(lib, db);
    sel.value = rec.material;
    return sel;
  }

  function renderSubstrate() {
    const root = document.getElementById('mdb-substrate');
    root.innerHTML = '';
    const rec = mdb.substrate;
    const badge = el('div', { class: 'mdb-badge' });
    const phaseSlot = el('div');
    const fromLibrary = rec.material.startsWith('library:');
    if (fromLibrary) {
      badge.className = 'mdb-badge approx';
      badge.textContent = 'ModalFit library \u2014 not from the database';
      phaseSlot.appendChild(el('span', { class: 'mdb-semi', text: '\u2014' }));
    } else {
      phaseCell(rec, badge).then(sel => phaseSlot.appendChild(sel));
    }
    root.append(
      el('span', { class: 'mdb-boundary-label', text: 'Substrate' }),
      el('div', {}, substrateSelect(rec, renderSubstrate), badge),
      phaseSlot,
      el('span', { class: 'mdb-semi', text: 'semi-infinite' }),
      numInput(rec.rough, v => { rec.rough = v; }, { title: 'Film/substrate interface roughness (\u00c5)' }),
      el('span'), el('span'));
  }

  // ── Open / close / build ──────────────────────────────────────────────────

  async function open() {
    await refreshStatus();
    renderStatus();
    document.getElementById('mdb-sample-id').value =
      (typeof state !== 'undefined' && (state.lastDatafedSampleId || state.modelMeta?.sample_id)) || '';
    if (!mdb.layers.length) addLayer();
    document.getElementById('modal-materials').hidden = false;
    if (!mdb.status.available) {
      document.getElementById('mdb-build').disabled = true;
      return;
    }
    document.getElementById('mdb-build').disabled = false;
    try {
      await loadMaterials();
      if (!mdb.substrateOptions) {
        mdb.substrateOptions = await api('/api/materials/substrates');
        if (!mdb.substrate.material) mdb.substrate.material = mdb.substrateOptions.default;
      }
    } catch (err) {
      toast(err.message, 'error');
    }
    renderLayers();
    renderSubstrate();
  }

  function close() { document.getElementById('modal-materials').hidden = true; }

  async function build() {
    const btn = document.getElementById('mdb-build');
    const body = {
      stack_id: document.getElementById('mdb-stack-id').value.trim(),
      sample_id: document.getElementById('mdb-sample-id').value.trim(),
      layers: mdb.layers.map(r => ({
        material: r.material,
        dataset_label: r.choice || null,
        thickness_a: r.thickness,
        roughness_a: r.rough,
        thickness_min: r.tmin,
        thickness_max: r.tmax,
      })),
      substrate: mdb.substrate.material,
      substrate_dataset_label: mdb.substrate.choice || null,
      substrate_roughness_a: mdb.substrate.rough,
    };
    btn.disabled = true;
    btn.textContent = 'Building\u2026';
    try {
      const data = await api('/api/materials/build_stack', { method: 'POST', body });
      applyModelPayload(data);
      close();
      toast(`Built ${data.model_meta.stack_id} from materials database (${data.model_meta.n_layers} layers).`);
      await runPredictForActive();
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Build & load model';
    }
  }

  // ── Init ──────────────────────────────────────────────────────────────────
  buildModal();
  injectButton();
  refreshStatus();
})();
