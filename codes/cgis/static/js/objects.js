/* cgis - map objects: points with a symbol (volcano, fumarole, borehole,
 * GNSS station...) drawn by the user, kept in layers (CG.objs) and saved to
 * small CSV files in CAT/cgis_obj. The symbol shapes come from the server
 * (objects.py), which draws the same shapes in the exported figures. */
'use strict';

CG.objects = (function () {
  const BOX = 22;              // px of a symbol at size 1
  const VIEW = 2.24;           // symbol box (2 x 2) plus room for the outline
  const STROKE = 0.11;         // outline width in box units
  let group = null;            // Leaflet group of the markers
  let active = false;          // the object tool is on
  let sel = null;              // {L, i}: object being edited
  let draft = null;            // properties of the next object
  let target = null;           // layer that receives new objects
  const $ = (id) => document.getElementById(id);

  const symbols = () => CG.config.object_symbols;
  const symbolOf = (key) => symbols()[key] || symbols()[CG.config.object_defaults.symbol];
  const fillOf = (f, color) => (f === 'main' ? color : f === 'white' ? '#fff' : f === 'dark' ? '#222' : 'none');

  /* ----------------------------------------------------------- drawing */

  function svg(key, color, px) {
    const pts = (p) => p.map(([x, y]) => x + ',' + (-y)).join(' ');
    let s = '<svg class="obj-svg" width="' + px + '" height="' + px + '" viewBox="' + (-VIEW / 2) + ' ' + (-VIEW / 2) +
      ' ' + VIEW + ' ' + VIEW + '">';
    for (const sh of symbolOf(key).shapes) {
      if (sh.t === 'poly') s += '<polygon points="' + pts(sh.p) + '" fill="' + fillOf(sh.f, color) + '"/>';
      else if (sh.t === 'line') s += '<polyline points="' + pts(sh.p) + '" fill="none"/>';
      else s += '<circle cx="' + sh.c[0] + '" cy="' + (-sh.c[1]) + '" r="' + sh.r + '" fill="' + fillOf(sh.f, color) + '"/>';
    }
    return s + '</svg>';
  }

  /* the same symbol on a canvas, centred on (x, y) */
  function draw(ctx, key, x, y, px, color) {
    const k = px / VIEW;
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(k, -k);
    ctx.lineWidth = STROKE;
    ctx.strokeStyle = '#222';
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    for (const sh of symbolOf(key).shapes) {
      ctx.beginPath();
      if (sh.t === 'circle') {
        ctx.arc(sh.c[0], sh.c[1], sh.r, 0, 2 * Math.PI);
      } else {
        sh.p.forEach((p, n) => (n ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
        if (sh.t === 'poly') ctx.closePath();
      }
      if (sh.t !== 'line' && sh.f) { ctx.fillStyle = fillOf(sh.f, color); ctx.fill(); }
      ctx.stroke();
    }
    ctx.restore();
  }

  const sizePx = (L, o) => BOX * (o.size || 1) * (L.style.sizeScale || 1);

  function objectHTML(L, o) {
    let h = '<div class="tt-title">' + CG.esc(o.name || symbolOf(o.symbol).label) + '</div>' +
      '<div class="tt-sub">' + CG.esc(symbolOf(o.symbol).label) + ' · ' + CG.esc(L.name) + '</div><table>' +
      '<tr><td>Lat, Lon</td><td>' + CG.fmtNum(o.lat, 5) + ', ' + CG.fmtNum(o.lon, 5) + '</td></tr>';
    if (o.depth_km !== null && o.depth_km !== undefined) h += '<tr><td>Depth</td><td>' + CG.fmtNum(o.depth_km, 3) + ' km</td></tr>';
    if (o.note) h += '<tr><td>Note</td><td>' + CG.esc(o.note) + '</td></tr>';
    return h + '</table>';
  }

  function render() {
    if (!group) return;
    group.clearLayers();
    for (const L_ of CG.objs) {
      if (!L_.style.visible) continue;
      L_.objects.forEach((o, i) => {
        const px = sizePx(L_, o);
        const picked = sel && sel.L === L_ && sel.i === i;
        const label = L_.style.labels && o.name
          ? '<span class="obj-label" style="left:' + (px + 2) + 'px">' + CG.esc(o.name) + '</span>' : '';
        const icon = L.divIcon({className: 'obj-icon' + (picked ? ' picked' : ''), html: svg(o.symbol, o.color, px) + label,
          iconSize: [px, px], iconAnchor: [px / 2, px / 2]});
        const mk = L.marker([o.lat, o.lon], {icon, keyboard: false, riseOnHover: true, draggable: active,
          bubblingMouseEvents: !active, zIndexOffset: picked ? 1000 : 0});
        mk.bindTooltip(objectHTML(L_, o), {direction: 'top', offset: [0, -px / 2], className: 'cg-tip', opacity: 1});
        mk.on('click', (e) => {
          // with another tool on, the click belongs to that tool
          if (CG.tools.mode && CG.tools.mode !== 'object') return;
          L.DomEvent.stopPropagation(e);
          if (!active) CG.tools.setMode('object');
          select(L_, i);
        });
        mk.on('dragend', () => {
          const ll = mk.getLatLng();
          o.lat = +ll.lat.toFixed(6);
          o.lon = +CG.geo.wrapLon(ll.lng).toFixed(6);
          select(L_, i);
          touched(L_);
        });
        group.addLayer(mk);
      });
    }
  }

  /* ------------------------------------------------------------ layers */

  function uniqueName(base) {
    const names = new Set(CG.objs.map((L_) => L_.name));
    if (!names.has(base)) return base;
    for (let k = 2; ; k++) if (!names.has(base + ' ' + k)) return base + ' ' + k;
  }

  function addLayer(name, path, objects, style, dirty) {
    const L_ = CG.makeObjectLayer(name, path, objects, style);
    L_.dirty = !!dirty;
    CG.objs.push(L_);
    target = L_;
    render();
    CG.ui.renderLayers();
    CG.ui.updateLegend();
    CG.sections.projectLayer(L_);
    CG.session.changed();
    syncPanel();
    return L_;
  }

  /* objects file loaded through "+ Catalogue" (payload of the server) */
  function fromPayload(p, options, opts) {
    opts = opts || {};
    if (CG.objs.some((L_) => L_.path && L_.path === p.path)) {
      if (!opts.quiet) CG.toast('Objects already loaded: ' + p.name, 'info');
      return null;
    }
    const first = !CG.cats.length && !CG.stas.length && !CG.objs.length;
    const L_ = addLayer(p.name, p.path, p.objects, options, false);
    if (first && opts.fit !== false) CG.mapLayer.fitTo([L_]);
    if (!opts.quiet) {
      CG.toast(p.name + ': ' + p.objects.length + ' object' + (p.objects.length === 1 ? '' : 's') +
        (p.n_skipped ? ' · ' + p.n_skipped + ' rows skipped (no coordinates)' : ''), 'ok');
    }
    return L_;
  }

  function removeLayer(L_) {
    const k = CG.objs.indexOf(L_);
    if (k < 0) return;
    CG.objs.splice(k, 1);
    if (sel && sel.L === L_) sel = null;
    if (target === L_) target = CG.objs[CG.objs.length - 1] || null;
    render();
    CG.ui.updateLegend();
    CG.sections.render();
    CG.session.changed();
    syncPanel();
  }

  /* a layer changed: redraw, mark it as not saved */
  function touched(L_) {
    L_.dirty = true;
    render();
    CG.ui.renderLayers();
    CG.ui.updateLegend();
    CG.sections.projectLayer(L_);
    CG.session.changed();
  }

  async function save(L_) {
    if (!L_.objects.length) { CG.toast('No objects to save', 'info'); return; }
    const write = async (req) => {
      try {
        const r = await CG.api('objects_save', Object.assign({objects: L_.objects}, req));
        L_.path = r.path;
        L_.name = r.name;
        L_.dirty = false;
        CG.ui.renderLayers();
        CG.session.changed();
        syncPanel();
        CG.toast(r.n + ' object' + (r.n === 1 ? '' : 's') + ' saved in ' + r.path, 'ok', 8000,
          [{label: 'Show', fn: () => CG.api('reveal', {path: r.file}).catch((e) => CG.error(e))}]);
      } catch (e) { CG.error(e, 'objects'); }
    };
    if (L_.path) { await write({path: L_.path}); return; }
    CG.ui.prompt('Name of the objects file (saved in CAT/cgis_obj)', L_.name.replace(/\.csv$/i, ''), (name) => {
      name = (name || '').trim();
      if (!name) return;
      if (!/^[A-Za-z0-9][A-Za-z0-9._\- ]*$/.test(name)) {
        CG.toast('Use letters, digits, spaces, . _ - in the name', 'error');
        return;
      }
      write({name});
    });
  }

  /* --------------------------------------------------------------- tool */

  function defaults() {
    return {name: '', symbol: CG.config.object_defaults.symbol, color: CG.config.object_defaults.color,
      size: 1, depth_km: null, note: ''};
  }

  function targetLayer() {
    if (target && CG.objs.includes(target)) return target;
    return CG.objs.length ? (target = CG.objs[CG.objs.length - 1]) : addLayer(uniqueName('objects'), '', [], null, false);
  }

  function place(lat, lon) {
    const L_ = targetLayer();
    L_.objects.push({name: draft.name, symbol: draft.symbol, lat: +lat.toFixed(6), lon: +CG.geo.wrapLon(lon).toFixed(6),
      depth_km: draft.depth_km, color: draft.color, size: draft.size, note: draft.note});
    sel = {L: L_, i: L_.objects.length - 1};
    touched(L_);
    syncPanel();
    $('obj-name').focus();
    $('obj-name').select();
  }

  function select(L_, i) {
    sel = L_ && L_.objects[i] ? {L: L_, i} : null;
    if (sel) target = L_;
    render();
    syncPanel();
  }

  function removeSelected() {
    if (!sel) return;
    const L_ = sel.L;
    L_.objects.splice(sel.i, 1);
    sel = null;
    touched(L_);
    syncPanel();
  }

  /* panel fields <- selected object, or the draft of the next one */
  function syncPanel() {
    const panel = $('obj-panel');
    if (!panel || !active) return;
    const o = sel ? sel.L.objects[sel.i] : draft;
    $('obj-title').textContent = sel ? 'Edit object' : 'New object';
    panel.querySelectorAll('#obj-symbols button').forEach((b) => {
      b.classList.toggle('on', b.dataset.k === o.symbol);
      b.innerHTML = svg(b.dataset.k, o.color, 22);
    });
    $('obj-symname').textContent = symbolOf(o.symbol).label;
    const set = (id, v) => { if (document.activeElement !== $(id)) $(id).value = v; };
    set('obj-name', o.name || '');
    $('obj-color').value = o.color;
    $('obj-size').value = o.size;
    set('obj-lat', sel ? o.lat : '');
    set('obj-lon', sel ? o.lon : '');
    set('obj-depth', o.depth_km === null || o.depth_km === undefined ? '' : o.depth_km);
    set('obj-note', o.note || '');
    const laySel = $('obj-layer');
    const cur = sel ? sel.L : (target && CG.objs.includes(target) ? target : null);
    laySel.innerHTML = CG.objs.map((L_) => '<option value="' + L_.uid + '"' + (L_ === cur ? ' selected' : '') + '>' +
      CG.esc(L_.name + (L_.dirty ? ' *' : '')) + '</option>').join('') + '<option value=""' + (cur ? '' : ' selected') + '>new layer…</option>';
    laySel.disabled = !!sel;
    $('obj-add').textContent = sel ? 'Move to coordinates' : 'Add at coordinates';
    $('obj-del').style.display = sel ? '' : 'none';
    $('obj-new').style.display = sel ? '' : 'none';
    $('obj-save').disabled = !cur || !cur.objects.length;
    $('obj-hint').textContent = sel
      ? 'Drag the object to move it · click the map to add another one'
      : 'Click the map to place the object, or type the coordinates';
  }

  /* panel fields -> selected object (live) or draft */
  function readPanel(field) {
    const o = sel ? sel.L.objects[sel.i] : draft;
    if (field === 'name') o.name = $('obj-name').value.trim();
    else if (field === 'color') o.color = $('obj-color').value;
    else if (field === 'size') o.size = +$('obj-size').value;
    else if (field === 'note') o.note = $('obj-note').value.trim();
    else if (field === 'depth') {
      const v = CG.parseNum($('obj-depth').value);
      if (Number.isNaN(v)) { CG.toast('Invalid depth', 'error'); return; }
      o.depth_km = v;
    }
    if (sel) touchedSoon(sel.L);
    else syncPanel();
  }
  const touchedSoon = CG.debounce((L_) => touched(L_), 120);

  function typedCoordinates() {
    const lat = CG.parseNum($('obj-lat').value), lon = CG.parseNum($('obj-lon').value);
    if (lat === null || lon === null || Number.isNaN(lat) || Number.isNaN(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 360) {
      CG.toast('Type a valid latitude and longitude (decimal degrees)', 'error');
      return null;
    }
    return [lat, lon];
  }

  function buildPanel() {
    const panel = $('obj-panel');
    panel.innerHTML =
      '<div class="obj-head"><b id="obj-title">New object</b><span class="grow"></span>' +
      '<button class="icon" id="obj-close" title="Close (Esc)">✕</button></div>' +
      '<div id="obj-symbols">' + Object.keys(symbols()).map((k) => '<button data-k="' + k + '" title="' +
        CG.esc(symbols()[k].label) + '"></button>').join('') + '</div>' +
      '<div class="muted small" id="obj-symname"></div>' +
      '<div class="row"><label>Name</label><input type="text" id="obj-name" class="wide" placeholder="shown beside the symbol"></div>' +
      '<div class="row"><label>Colour</label><input type="color" id="obj-color">' +
      '<label class="narrow">Size</label><input type="range" id="obj-size" min="0.5" max="3" step="0.1"></div>' +
      '<div class="row"><label>Lat, Lon</label><input type="text" id="obj-lat" class="num" placeholder="lat">' +
      '<input type="text" id="obj-lon" class="num" placeholder="lon"></div>' +
      '<div class="row"><label>Depth (km)</label><input type="text" id="obj-depth" class="num" placeholder="optional">' +
      '<span class="muted small">shown in the sections</span></div>' +
      '<div class="row"><label>Note</label><input type="text" id="obj-note" class="wide"></div>' +
      '<div class="row"><label>Layer</label><select id="obj-layer"></select></div>' +
      '<div class="row"><button id="obj-add" class="small primary">Add at coordinates</button>' +
      '<button id="obj-new" class="small" title="Stop editing: the next click adds a new object">New</button>' +
      '<button id="obj-del" class="small">Delete</button><span class="grow"></span>' +
      '<button id="obj-save" class="small" title="Save the layer to CAT/cgis_obj">Save…</button></div>' +
      '<div class="muted small" id="obj-hint"></div>';
    // the panel is over the map: keep its clicks and scrolls away from it
    L.DomEvent.disableClickPropagation(panel);
    L.DomEvent.disableScrollPropagation(panel);
    panel.querySelectorAll('#obj-symbols button').forEach((b) => {
      b.onclick = () => {
        (sel ? sel.L.objects[sel.i] : draft).symbol = b.dataset.k;
        if (sel) touched(sel.L);
        syncPanel();
      };
    });
    $('obj-name').oninput = () => readPanel('name');
    $('obj-color').oninput = () => readPanel('color');
    $('obj-size').oninput = () => readPanel('size');
    $('obj-note').oninput = () => readPanel('note');
    $('obj-depth').onchange = () => readPanel('depth');
    for (const id of ['obj-name', 'obj-note', 'obj-lat', 'obj-lon', 'obj-depth']) {
      $(id).onkeydown = (e) => { if (e.key === 'Enter') { e.target.blur(); if (id === 'obj-lat' || id === 'obj-lon') $('obj-add').click(); } };
    }
    $('obj-layer').onchange = (e) => {
      target = CG.objs.find((L_) => L_.uid === e.target.value) || addLayer(uniqueName('objects'), '', [], null, false);
      syncPanel();
    };
    $('obj-add').onclick = () => {
      const c = typedCoordinates();
      if (!c) return;
      if (sel) {
        const o = sel.L.objects[sel.i];
        o.lat = +c[0].toFixed(6);
        o.lon = +CG.geo.wrapLon(c[1]).toFixed(6);
        touched(sel.L);
      } else {
        place(c[0], c[1]);
      }
      CG.mapLayer.map.panTo([c[0], CG.geo.wrapLon(c[1])]);
    };
    $('obj-new').onclick = () => {
      // keep the look of the object just edited for the next one
      if (sel) { const o = sel.L.objects[sel.i]; draft = Object.assign(defaults(), {symbol: o.symbol, color: o.color, size: o.size}); }
      select(null);
    };
    $('obj-del').onclick = removeSelected;
    $('obj-save').onclick = () => { const L_ = sel ? sel.L : target; if (L_) save(L_); };
    $('obj-close').onclick = () => CG.tools.cancel(false);
  }

  /* Tool handlers for CG.tools (mode 'object'). */
  function tool(map) {
    active = true;
    if (!draft) draft = defaults();
    $('obj-panel').style.display = 'block';
    render();                    // markers become draggable
    syncPanel();
    const onClick = (e) => {
      if (sel) {
        const o = sel.L.objects[sel.i];
        draft = Object.assign(defaults(), {symbol: o.symbol, color: o.color, size: o.size});
      }
      place(e.latlng.lat, e.latlng.lng);
    };
    map.on('click', onClick);
    return {
      off() {
        map.off('click', onClick);
        active = false;
        sel = null;
        $('obj-panel').style.display = 'none';
        // layers created by the tool and left empty are dropped
        for (const L_ of CG.objs.slice()) if (!L_.objects.length && !L_.path) removeLayer(L_);
        CG.ui.renderLayers();
        render();
      },
      enter() {},
    };
  }

  /* Esc inside the tool: first stop editing, then leave. true when handled. */
  function escape() {
    if (active && sel) { select(null); return true; }
    return false;
  }

  /* ------------------------------------------------------------- session */

  /* layers for the session file: the objects travel with it when they are
   * not (or not yet again) saved in their file */
  function sessionLayers() {
    return CG.objs.filter((L_) => L_.objects.length || L_.path).map((L_) => ({kind: 'objects', path: L_.path || '',
      options: Object.assign({name: L_.name}, L_.style, (L_.dirty || !L_.path) ? {objects: L_.objects} : {})}));
  }

  async function restoreLayer(la) {
    const o = la.options || {};
    const style = {visible: o.visible, labels: o.labels, sizeScale: o.sizeScale};
    if (Array.isArray(o.objects)) {
      return addLayer(o.name || 'objects', la.path || '', o.objects.filter((x) => x && Number.isFinite(x.lat) && Number.isFinite(x.lon))
        .map((x) => Object.assign(defaults(), x)), style, true);
    }
    if (!la.path) return null;
    try {
      const p = await CG.api('objects_load', {path: la.path});
      return fromPayload(p, style, {quiet: true, fit: false});
    } catch (e) {
      return null;
    }
  }

  function clear() {
    CG.objs.length = 0;
    sel = null;
    target = null;
    render();
  }

  /* ------------------------------------------------------------- export */

  /* objects of the visible layers for the figure export */
  function exportList() {
    const out = [];
    for (const L_ of CG.objs) {
      if (!L_.style.visible) continue;
      for (const o of L_.objects) {
        out.push(Object.assign({}, o, {size: (o.size || 1) * (L_.style.sizeScale || 1), label: !!L_.style.labels}));
      }
    }
    return out;
  }

  /* kinds of objects on the map, for the legend */
  function legendKinds() {
    const seen = new Map();
    for (const L_ of CG.objs) {
      if (!L_.style.visible) continue;
      for (const o of L_.objects) if (!seen.has(o.symbol)) seen.set(o.symbol, o.color);
    }
    return Array.from(seen, ([key, color]) => ({key, color, label: symbolOf(key).label}));
  }

  function init() {
    group = L.layerGroup().addTo(CG.mapLayer.map);
    buildPanel();
    $('btn-object').onclick = () => CG.tools.toggle('object');
  }

  return {init, render, svg, draw, sizePx, tool, escape, fromPayload, removeLayer, touched, save, select,
    sessionLayers, restoreLayer, clear, exportList, legendKinds, symbolOf,
    get active() { return active; },
    openFor(L_) { target = L_; if (!active) CG.tools.setMode('object'); else syncPanel(); }};
})();
