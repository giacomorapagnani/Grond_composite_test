/* cgis - bottom panel plots (Plotly): time-depth, time-magnitude,
 * cumulative number/moment, Gutenberg-Richter, P/T axes stereonet. */
'use strict';

CG.plots = (function () {
  const PLOT_SIZE = 0.7;      // symbol size factor of the plots w.r.t. the map
  const state = {
    td: {dirty: true, map: [], hl: -1},
    tm: {dirty: true, map: [], hl: -1},
    cum: {dirty: true},
    fmd: {dirty: true},
    pt: {dirty: true, map: [], hl: -1},
  };
  // Plotly's box select is replaced by the box tool below (Plotly snaps thin
  // boxes to the whole axis and keeps stale point indices across redraws)
  const CONFIG = {displaylogo: false, responsive: false, scrollZoom: true,
    modeBarButtonsToRemove: ['toImage', 'select2d', 'lasso2d', 'autoScale2d', 'toggleSpikelines',
      'hoverClosestCartesian', 'hoverCompareCartesian']};
  let timeConfig = null;    // CONFIG plus the box tool button (built on first use)

  const el = (tab) => document.getElementById('plot-' + tab);
  const active = () => CG.settings.tab;

  // axis look shared by the plots: frame, outside ticks, light grid
  const AXIS = {gridcolor: '#ececec', zeroline: false, showline: true, linecolor: '#666', linewidth: 1, mirror: true,
    ticks: 'outside', ticklen: 4, tickcolor: '#666'};
  const axis = (extra) => Object.assign({}, AXIS, extra || {});

  /* Symbol radius (px) in a plot for an event of map radius ``r``. In the
   * time-magnitude plot the size repeats the y axis: small symbols keep
   * the swarms readable. */
  function plotRadius(tab, r) {
    return tab === 'tm' ? CG.clamp(r * 0.45, 1.5, 6.5) : CG.clamp(r * 0.6, 1.5, 11);
  }

  function baseLayout(extra) {
    return Object.assign({
      margin: {l: 58, r: 18, t: 8, b: 36},
      font: {family: '-apple-system, Helvetica, Arial, sans-serif', size: 11},
      paper_bgcolor: 'rgba(0,0,0,0)',
      plot_bgcolor: '#ffffff',
      showlegend: false,
      hovermode: 'closest',
      dragmode: 'zoom',
      // zoom/pan survive the time-window updates, reset when layers, the
      // applied box or the time filter change
      uirevision: active() + ':' + plotLayers().map((L) => L.uid).join(',') + ':' + boxKey(CG.activeBox()) +
        ':' + CG.settings.filters.tMin + ':' + CG.settings.filters.tMax,
    }, extra || {});
  }

  function windowShapes() {
    const w = CG.timeWindow();
    const tm = CG.settings.time;
    if (!w) return [];
    const t0 = tm.mode === 'cumulative' ? null : tm.t0;
    const shapes = [];
    if (t0 !== null) {
      shapes.push({type: 'rect', xref: 'x', yref: 'paper', x0: CG.plotlyDate(t0), x1: CG.plotlyDate(tm.t1),
        y0: 0, y1: 1, fillcolor: 'rgba(255,190,60,0.16)', line: {width: 0}, layer: 'below'});
    }
    shapes.push({type: 'line', xref: 'x', yref: 'paper', x0: CG.plotlyDate(tm.t1), x1: CG.plotlyDate(tm.t1),
      y0: 0, y1: 1, line: {color: '#e08000', width: 1.5}});
    if (t0 !== null) {
      shapes.push({type: 'line', xref: 'x', yref: 'paper', x0: CG.plotlyDate(t0), x1: CG.plotlyDate(t0),
        y0: 0, y1: 1, line: {color: '#e08000', width: 1.5}});
    }
    return shapes;
  }

  function plotLayers() {
    return CG.cats.filter((L) => L.style.visible && L.style.plots);
  }

  /* layers with a time axis (catalogues without times are left out) */
  function timeLayers() {
    return plotLayers().filter((L) => !L.noTime);
  }

  /* Highlight ring around points of radius ``r`` px (as on the map: white
   * halo, black line, 4 px outside the symbol), drawn by CG.plotMarks over
   * the plot. Values on the x axis of the time plots in milliseconds. */
  function ringMarks(points, r) {
    return points.map(([x, y]) => ({type: 'ring', x, y, r}));
  }

  /* ----------------------------------------------- time-depth / time-mag */

  const RATE_BINS = [[3600, 'hour'], [6 * 3600, '6 h'], [86400, 'day'], [7 * 86400, 'week'], [30 * 86400, '30 days'],
    [91 * 86400, '3 months'], [365 * 86400, 'year']];

  /* Events per time bin for the strip above the time plots: those shown
   * now and, lighter, the others left by the filters. */
  function rateBars() {
    let t0 = Infinity, t1 = -Infinity;
    const layers = timeLayers();
    for (const L of layers) {
      for (let i = 0; i < L.n; i++) {
        if (!L.base[i]) continue;
        const t = L.t[i];
        if (t < t0) t0 = t;
        if (t > t1) t1 = t;
      }
    }
    if (!Number.isFinite(t0)) return null;
    let bin = RATE_BINS[RATE_BINS.length - 1];
    for (const b of RATE_BINS) if ((t1 - t0) / b[0] <= 160) { bin = b; break; }
    const w = bin[0];
    const k0 = Math.floor(t0 / w);
    const n = Math.min(4000, Math.floor(t1 / w) - k0 + 1);
    const vis = new Float64Array(n), rest = new Float64Array(n);
    for (const L of layers) {
      for (let i = 0; i < L.n; i++) {
        if (!L.base[i]) continue;
        const k = Math.floor(L.t[i] / w) - k0;
        if (k < 0 || k >= n) continue;
        if (L.vis[i]) vis[k]++; else rest[k]++;
      }
    }
    const x = new Array(n);
    for (let k = 0; k < n; k++) x[k] = CG.plotlyDate((k0 + k + 0.5) * w);
    return {x, vis: Array.from(vis), rest: Array.from(rest), width: w * 1000, label: bin[1]};
  }

  /* Depth limits that are not stretched by a few very deep events:
   * [lo, hi, number of events beyond hi], or null when all fit. */
  function robustDepth() {
    const d = [];
    for (const L of timeLayers()) {
      for (let i = 0; i < L.n; i++) if (L.base[i] && Number.isFinite(L.dep[i])) d.push(L.dep[i]);
    }
    if (d.length < 40) return null;
    d.sort((a, b) => a - b);
    const lo = d[0], p99 = d[Math.floor(0.99 * (d.length - 1))], max = d[d.length - 1];
    const span = Math.max(p99 - lo, 1);
    if (!(max - p99 > 2 * span)) return null;
    // keep everything up to one more span below the 99th percentile
    let k = d.length - 1;
    while (k > 0 && d[k] > p99 + span) k--;
    return [lo, d[k], d.length - 1 - k];
  }

  function timePlot(tab, yKey) {
    const div = el(tab);
    const st = state[tab];
    const grey = {x: [], y: []};
    const traces = [];
    st.map = [];
    const greyOutside = CG.timeWindow() !== null;
    for (const L of timeLayers()) {
      const x = [], y = [], c = [], s = [], idx = [];
      const yy = yKey === 'dep' ? L.dep : L.mag;
      const tt = CG.plotlyTimes(L);
      for (let i = 0; i < L.n; i++) {
        if (!L.base[i] || !Number.isFinite(yy[i])) continue;
        if (!L.vis[i]) {
          if (greyOutside) { grey.x.push(tt[i]); grey.y.push(yy[i]); }
          continue;
        }
        x.push(tt[i]); y.push(yy[i]); c.push(L.colors[i]);
        s.push(2 * plotRadius(tab, L.r[i])); idx.push(i);
      }
      st.map.push({L, idx});
      // hoverinfo none: the tooltip of the event is shown instead (bindTimeEvents)
      traces.push({type: 'scattergl', mode: 'markers', x, y, name: L.name, hoverinfo: 'none',
        marker: {color: c, size: s, opacity: CG.layerOpacity(L), line: {width: 0.5, color: 'rgba(30,30,30,0.6)'}}});
    }
    const greyTrace = {type: 'scattergl', mode: 'markers', x: grey.x, y: grey.y, hoverinfo: 'skip',
      marker: {color: 'rgba(150,150,150,0.35)', size: 4}};
    const data = [greyTrace].concat(traces);
    st.offset = 1;

    const yaxis = axis({title: {text: yKey === 'dep' ? 'Depth (km)' : 'Magnitude'}, domain: [0, 0.8],
      autorange: yKey === 'dep' ? 'reversed' : true});
    const annotations = [];
    const rb = yKey === 'dep' ? robustDepth() : null;
    if (rb) {
      const pad = 0.06 * Math.max(rb[1] - rb[0], 1);
      delete yaxis.autorange;
      yaxis.range = [rb[1] + pad, Math.min(rb[0], 0) - pad];
      annotations.push({text: '▼ ' + rb[2] + ' deeper event' + (rb[2] === 1 ? '' : 's') + ' (double click twice: full range)',
        xref: 'paper', yref: 'paper', x: 1, y: 0, xanchor: 'right', yanchor: 'bottom', showarrow: false,
        font: {size: 10, color: '#777'}, bgcolor: 'rgba(255,255,255,0.8)'});
    }
    const layout = baseLayout({
      margin: {l: 58, r: 18, t: 6, b: 34},
      xaxis: axis({type: 'date', anchor: 'y'}),
      yaxis,
      annotations,
      // only the time window: the rings and the box are CG.plotMarks
      shapes: windowShapes(),
    });
    st.yInit = yaxis.range ? yaxis.range.slice() : null;
    const rate = rateBars();
    if (rate) {
      data.push({type: 'bar', x: rate.x, y: rate.rest, width: rate.width, yaxis: 'y2', hoverinfo: 'skip',
        marker: {color: 'rgba(160,160,160,0.45)'}});
      data.push({type: 'bar', x: rate.x, y: rate.vis, width: rate.width, yaxis: 'y2',
        marker: {color: '#5b7fb5'}, hovertemplate: '%{y} events<extra>per ' + rate.label + '</extra>'});
      layout.barmode = 'stack';
      layout.bargap = 0;
      layout.yaxis2 = axis({domain: [0.86, 1], anchor: 'x', rangemode: 'tozero', nticks: 3, fixedrange: true,
        title: {text: 'N / ' + rate.label, font: {size: 10}, standoff: 4}});
    }
    if (!timeConfig) {
      timeConfig = Object.assign({}, CONFIG, {modeBarButtonsToAdd: [{name: 'Select a box (B)',
        icon: Plotly.Icons.selectbox, click: () => toggleBoxTool()}]});
    }
    Plotly.react(div, data, layout, timeConfig);
    if (!div._cgBound) bindTimeEvents(div, tab);
    st.dirty = false;
    st.drawn = true;
    CG.plotMarks.set(div, marks(tab));
  }

  /* click on an event of a time plot: the map is centred on it */
  function panToPoint(tab, p) {
    if (!p) return;
    const m = state[tab].map[p.curveNumber - state[tab].offset];
    const i = m ? m.idx[p.pointNumber] : undefined;
    if (i !== undefined) CG.mapLayer.map.panTo([m.L.lat[i], m.L.lon[i]]);
  }

  function bindTimeEvents(div, tab) {
    div._cgBound = true;
    // capture phase: the box tool takes the drag before Plotly sees it
    div.addEventListener('pointerdown', (e) => boxDown(e, div, tab), true);
    div.on('plotly_hover', (ev) => {
      const p = ev.points && ev.points[0];
      if (!p) return;
      const m = state[tab].map[p.curveNumber - state[tab].offset];
      if (!m) return;
      const i = m.idx[p.pointNumber];
      CG.mapLayer.setHover({L: m.L, i}, tab);
      if (ev.event) CG.mapLayer.showTooltip(CG.mapLayer.eventHTML(m.L, i), ev.event.clientX, ev.event.clientY);
    });
    div.on('plotly_unhover', () => { CG.mapLayer.setHover(null, tab); CG.mapLayer.hideTooltip(); });
    div.on('plotly_click', (ev) => panToPoint(tab, ev.points && ev.points[0]));
    // Zoom or Pan picked in the mode bar: the drag zooms/pans again
    div.on('plotly_relayout', (ev) => { if (ev && ev.dragmode && box.on) setBoxTool(false); });
  }

  /* ------------------------------------------ box tool (time plots) */

  /* Drag a box on the time-depth / time-magnitude plot (any width: a few
   * pixels select a short interval); "Show only these on the map" applies
   * it as a filter, which also limits the time slider and the animation to
   * its interval. Boxes drawn while one is applied narrow it further
   * (CG.settings.boxes is the stack; "Previous box" goes back one level).
   * The tool is the drag action of these plots (CG.settings.boxTool): it
   * stays on after a box is applied, so that the next drag narrows it;
   * Zoom/Pan in the mode bar or B turn it off, the wheel zooms. It takes
   * the clicks of the plot area too: a click centres the map on the event
   * under the cursor, a double click resets the zoom. */
  const box = {pending: null, drag: null, lastClick: 0};
  Object.defineProperty(box, 'on', {get: () => !!(CG.settings && CG.settings.boxTool)});
  const THIN = 8;           // px: a flatter box selects a time interval only
  const DBLCLICK_MS = 400;

  function boxKey(b) {
    return b ? JSON.stringify(b) : '';
  }

  /* The drawn box intersected with the box in force (null when empty). */
  function narrowBox(p) {
    const b = {t0: p.t0, t1: p.t1, dep: null, mag: null};
    if (p.y0 !== null) b[p.tab === 'tm' ? 'mag' : 'dep'] = [p.y0, p.y1];
    const cur = CG.activeBox();
    if (!cur) return b;
    const cut = (a, c) => (a && c ? [Math.max(a[0], c[0]), Math.min(a[1], c[1])] : (a || c) && (a || c).slice());
    b.t0 = Math.max(b.t0, cur.t0);
    b.t1 = Math.min(b.t1, cur.t1);
    b.dep = cut(b.dep, cur.dep);
    b.mag = cut(b.mag, cur.mag);
    const ok = b.t1 > b.t0 && (!b.dep || b.dep[1] >= b.dep[0]) && (!b.mag || b.mag[1] >= b.mag[0]);
    return ok ? b : null;
  }

  /* the drawn box, waiting to be applied (y0 null: whole height) */
  function boxMarks(tab) {
    const p = box.pending;
    if (!p || p.tab !== tab) return [];
    return [{type: 'box', x0: p.t0 * 1000, x1: p.t1 * 1000, y0: p.y0, y1: p.y1}];
  }

  /* rings and box shown over a plot */
  function marks(tab) {
    return hlMarks(tab).concat(tab === 'td' || tab === 'tm' ? boxMarks(tab) : []);
  }

  /* plot area of a drawn time plot, in client pixels */
  function plotArea(div) {
    const fl = div._fullLayout;
    if (!fl || !fl.xaxis || !fl.yaxis || !fl.xaxis._length) return null;
    const r = div.getBoundingClientRect();
    return {xa: fl.xaxis, ya: fl.yaxis, left: r.left + fl.xaxis._offset, top: r.top + fl.yaxis._offset,
      w: fl.xaxis._length, h: fl.yaxis._length};
  }

  function boxDown(e, div, tab) {
    if (!box.on || box.drag || e.button !== 0 || !state[tab].drawn) return;
    const a = plotArea(div);
    if (!a) return;
    const x = e.clientX - a.left, y = e.clientY - a.top;
    if (x < 0 || y < 0 || x > a.w || y > a.h) return;     // axes, modebar: left to Plotly
    // no compatibility mouse events: Plotly does not start its zoom box
    e.preventDefault();
    e.stopPropagation();
    const rect = document.createElement('div');
    rect.className = 'box-drag';
    div.appendChild(rect);
    const d = box.drag = {div, tab, a, x0: x, y0: y, x1: x, y1: y, rect};
    const move = (ev) => {
      d.x1 = CG.clamp(ev.clientX - a.left, 0, a.w);
      d.y1 = CG.clamp(ev.clientY - a.top, 0, a.h);
      const thin = Math.abs(d.y1 - d.y0) < THIN;
      Object.assign(rect.style, {
        left: (a.xa._offset + Math.min(d.x0, d.x1)) + 'px', width: Math.abs(d.x1 - d.x0) + 'px',
        top: (a.ya._offset + (thin ? 0 : Math.min(d.y0, d.y1))) + 'px',
        height: (thin ? a.h : Math.abs(d.y1 - d.y0)) + 'px'});
    };
    const up = (ev) => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      window.removeEventListener('pointercancel', up);
      finishDrag(ev.type === 'pointercancel');
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    window.addEventListener('pointercancel', up);
  }

  function finishDrag(cancelled) {
    const d = box.drag;
    if (!d) return;
    box.drag = null;
    d.rect.remove();
    if (cancelled) return;
    if (Math.abs(d.x1 - d.x0) < 2) {
      // a click drops the box (and does what Plotly would do with it)
      const now = performance.now();
      if (now - box.lastClick < DBLCLICK_MS) {
        box.lastClick = 0;
        resetZoom(d.div, d.tab);
      } else {
        box.lastClick = now;
        const hd = d.div._hoverdata;
        if (hd && hd.length) panToPoint(d.tab, hd[0]);
      }
      setPending(null);
      return;
    }
    const xa = d.a.xa, ya = d.a.ya;
    // date axes: Plotly milliseconds of our UTC date strings
    const t0 = xa.p2c(Math.min(d.x0, d.x1)) / 1000, t1 = xa.p2c(Math.max(d.x0, d.x1)) / 1000;
    let y0 = null, y1 = null;
    if (Math.abs(d.y1 - d.y0) >= THIN) {
      const a = ya.p2c(d.y0), b = ya.p2c(d.y1);
      y0 = Math.min(a, b); y1 = Math.max(a, b);
    }
    if (!(Number.isFinite(t0) && t1 > t0) || (y0 !== null && !(Number.isFinite(y0) && Number.isFinite(y1)))) return;
    setPending({tab: d.tab, t0, t1, y0, y1});
  }

  /* events in the box among those shown now (filters, visible layers) */
  function boxCount(b) {
    let n = 0;
    for (const L of CG.cats) {
      if (!L.style.visible) continue;
      for (let i = 0; i < L.n; i++) if (L.base[i] && CG.inBox(L, i, b)) n++;
    }
    return n;
  }

  /* As Plotly's double click: back to the initial ranges, then (on the
   * depth axis cut at the deep outliers) to the full range. */
  function resetZoom(div, tab) {
    const fl = div._fullLayout;
    if (!fl || !fl.xaxis) return;
    const st = state[tab];
    const yAuto = tab === 'td' ? 'reversed' : true;
    const same = (a, b) => a && b && Math.abs(a[0] - b[0]) < 1e-9 && Math.abs(a[1] - b[1]) < 1e-9;
    const atInit = fl.xaxis.autorange && (st.yInit ? same(fl.yaxis.range, st.yInit) : fl.yaxis.autorange);
    const upd = {'xaxis.autorange': true};
    if (st.yInit && !atInit) upd['yaxis.range'] = st.yInit.slice();
    else upd['yaxis.autorange'] = yAuto;
    Plotly.relayout(div, upd).catch((e) => CG.error(e, 'plot'));
  }

  /* ``p``: the drawn box {tab, t0, t1, y0, y1} (y0/y1 null: time only) */
  function setPending(p) {
    if (p) {
      p.eff = narrowBox(p);
      p.n = p.eff ? boxCount(p.eff) : 0;
    }
    box.pending = p;
    for (const tab of ['td', 'tm']) applyHighlight(tab);
    renderBar();
  }

  function setBoxTool(on) {
    CG.settings.boxTool = !!on;
    if (!box.on && box.drag) finishDrag(true);
    renderBar();
    CG.session.changed();
  }

  function toggleBoxTool() {
    const tab = active();
    if (tab !== 'td' && tab !== 'tm') { CG.ui.showTab('td'); setBoxTool(true); return; }
    setBoxTool(!box.on);
  }

  function setBoxes(list) {
    CG.timebar.stop();
    CG.settings.boxes = list && list.length ? list : null;
    CG.settings.time.mode = 'all';      // all the events of the box; play animates it
    CG.ui.updateBoxInfo();
    CG.invalidate('filter');
  }

  function applyBox() {
    const p = box.pending;
    if (!p || !p.eff || !p.n) return;
    box.pending = null;
    // the tool stays on: the next box narrows this one
    setBoxes((CG.settings.boxes || []).concat([p.eff]));
  }

  function previousBox() {
    if (CG.settings.boxes) setBoxes(CG.settings.boxes.slice(0, -1));
  }

  function clearBox() {
    if (CG.settings.boxes) setBoxes(null);
  }

  /* Esc: stop the drag or drop the drawn box (true when handled). The tool
   * stays on: Esc is left to the map tools. */
  function escapeBox() {
    if (box.drag) { finishDrag(true); return true; }
    if (box.pending) { setPending(null); return true; }
    return false;
  }

  /* forget the drawn box (session cleared) */
  function resetBox() {
    if (box.drag) finishDrag(true);
    box.pending = null;
    renderBar();
  }

  function boxText(b) {
    const sec = b.t1 - b.t0 < 600;
    let s = CG.fmtTime(b.t0, sec) + ' → ' + CG.fmtTime(b.t1, sec);
    const f = (v, nd) => String(+v.toFixed(nd));
    if (b.dep) s += ' · depth ' + f(b.dep[0], 3) + '–' + f(b.dep[1], 3) + ' km';
    if (b.mag) s += ' · M ' + f(b.mag[0], 2) + '–' + f(b.mag[1], 2);
    return s;
  }

  /* Bar above the time plots: hint, pending box (apply / discard) or the
   * applied box (clear). */
  function renderBar() {
    const bar = document.getElementById('box-bar');
    const btn = document.getElementById('btn-plot-select');
    const tab = active();
    const timeTab = tab === 'td' || tab === 'tm';
    btn.style.display = timeTab ? '' : 'none';
    btn.classList.toggle('on', box.on);
    document.getElementById('tab-body').classList.toggle('box-tool', box.on);
    const p = box.pending, bs = CG.activeBox();
    const nested = CG.settings.boxes ? CG.settings.boxes.length : 0;
    const fit = '<label class="chk" title="Colour scale (depth or time) from the events shown only">' +
      '<input type="checkbox" data-act="fit"' + (CG.settings.colorFit ? ' checked' : '') + '> fit colours</label>';
    let html = '';
    if (!timeTab) html = '';
    else if (p && p.tab === tab) {
      html = '<b>Box</b> ' + (p.eff ? CG.esc(boxText(p.eff)) : '<span class="err">outside the box in force</span>') +
        ' · ' + p.n + ' event' + (p.n === 1 ? '' : 's') +
        ' <button class="small primary" data-act="apply"' + (p.n ? '' : ' disabled') + '>Show only these on the map</button>' +
        fit + '<button class="small icon" data-act="cancel" title="Discard the box (Esc)">✕</button>';
    } else if (bs) {
      html = '<b>Box' + (nested > 1 ? ' ' + nested : '') + '</b> ' + CG.esc(boxText(bs)) + ' ' + fit +
        (nested > 1 ? '<button class="small" data-act="prev" title="Back to the previous, larger box">◀ Previous box</button>' : '') +
        '<button class="small" data-act="clear" title="Show all the events again">Clear box</button>' +
        (box.on ? '<span class="muted">· drag to narrow it</span>' : '');
    } else if (box.on) {
      html = '<span class="muted">Drag on the plot to select a box (a flat drag: a time interval only) · ' +
        'wheel: zoom · double click: reset the zoom · B: select on/off</span>';
    }
    bar.innerHTML = html;
    const shown = !!html;
    if (shown !== (bar.style.display !== 'none')) {
      bar.style.display = shown ? '' : 'none';
      requestAnimationFrame(resize);      // the plot gets / gives back the strip
    }
  }

  function bindBar() {
    const bar = document.getElementById('box-bar');
    bar.addEventListener('click', (e) => {
      const b = e.target.closest('button[data-act]');
      if (!b) return;
      if (b.dataset.act === 'apply') applyBox();
      else if (b.dataset.act === 'cancel') setPending(null);
      else if (b.dataset.act === 'prev') previousBox();
      else if (b.dataset.act === 'clear') clearBox();
    });
    bar.addEventListener('change', (e) => {
      if (e.target.dataset.act !== 'fit') return;
      CG.settings.colorFit = e.target.checked;
      CG.ui.syncStyle();
      CG.invalidate('style');
    });
  }

  /* --------------------------------------------------------- cumulative */

  function cumPlot() {
    const div = el('cum');
    const data = [];
    timeLayers().forEach((L, k) => {
      const ts = [], m0 = [];
      for (let i = 0; i < L.n; i++) {
        if (!L.base[i]) continue;
        ts.push(i);
      }
      ts.sort((a, b) => L.t[a] - L.t[b]);
      const x = new Array(ts.length), yn = new Array(ts.length), ym = new Array(ts.length);
      const tt = CG.plotlyTimes(L);
      let cm = 0;
      ts.forEach((i, j) => {
        x[j] = tt[i];
        yn[j] = j + 1;
        const kk = L.mtIdx[i];
        let mo = kk >= 0 && L.mt.m0[kk] ? L.mt.m0[kk] : NaN;
        if (!Number.isFinite(mo) && Number.isFinite(L.mag[i])) mo = Math.pow(10, 1.5 * L.mag[i] + 9.1);
        if (Number.isFinite(mo)) cm += mo;
        ym[j] = cm;
      });
      const col = L.style.color || CG.colors.CATEGORICAL[k % CG.colors.CATEGORICAL.length];
      data.push({type: 'scattergl', mode: 'lines', x, y: yn, name: L.name + ' – N',
        line: {color: col, width: 2, shape: 'hv'}, hovertemplate: '%{x|%Y-%m-%d}<br>N = %{y}<extra>' + CG.esc(L.name) + '</extra>'});
      if (cm > 0) {
        data.push({type: 'scattergl', mode: 'lines', x, y: ym, yaxis: 'y2', name: L.name + ' – M0',
          line: {color: col, width: 1.5, dash: 'dot', shape: 'hv'},
          hovertemplate: '%{x|%Y-%m-%d}<br>ΣM0 = %{y:.3e} Nm<extra>' + CG.esc(L.name) + '</extra>'});
      }
    });
    // the largest events (within one unit of the maximum, five at most)
    const big = [];
    for (const L of timeLayers()) {
      for (let i = 0; i < L.n; i++) if (L.base[i] && Number.isFinite(L.mag[i])) big.push([L.mag[i], L.t[i]]);
    }
    big.sort((a, b) => b[0] - a[0]);
    const top = big.length ? big.filter((e) => e[0] >= big[0][0] - 1).slice(0, 5) : [];
    const stems = top.map((e) => ({type: 'line', xref: 'x', yref: 'paper', x0: CG.plotlyDate(e[1]), x1: CG.plotlyDate(e[1]),
      y0: 0, y1: 1, line: {color: 'rgba(90,90,90,0.55)', width: 1, dash: 'dot'}, layer: 'below'}));
    const annotations = top.map((e) => ({text: 'M' + e[0].toFixed(1), xref: 'x', yref: 'paper', x: CG.plotlyDate(e[1]), y: 1,
      xanchor: 'right', yanchor: 'top', textangle: -90, showarrow: false, font: {size: 10, color: '#555'}}));
    const layout = baseLayout({
      margin: {l: 58, r: 84, t: 8, b: 34},
      showlegend: true,
      legend: {orientation: 'h', x: 0, y: 1.02, yanchor: 'bottom', font: {size: 10}},
      xaxis: axis({type: 'date'}),
      yaxis: axis({title: {text: 'Cumulative number'}, rangemode: 'tozero', mirror: false}),
      yaxis2: axis({title: {text: 'Cumulative moment (Nm)', standoff: 8}, overlaying: 'y', side: 'right', showgrid: false,
        exponentformat: 'power', rangemode: 'tozero', mirror: false}),
      shapes: windowShapes().concat(stems),
      annotations,
    });
    Plotly.react(div, data, layout, CONFIG);
    state.cum.dirty = false;
  }

  /* ------------------------------------------------- Gutenberg-Richter */

  function fmdStats(mags, binw, mcMode, corr, mcManual) {
    const bin = (m) => Math.round(m / binw) * binw;
    const bm = mags.map(bin);
    const counts = new Map();
    for (const m of bm) {
      const k = m.toFixed(6);
      counts.set(k, (counts.get(k) || 0) + 1);
    }
    const keys = Array.from(counts.keys()).map(Number).sort((a, b) => a - b);
    const nonc = keys.map((k) => counts.get(k.toFixed(6)));
    const cum = [];
    let acc = 0;
    for (let j = keys.length - 1; j >= 0; j--) { acc += nonc[j]; cum[j] = acc; }
    let mc;
    if (mcMode === 'manual' && Number.isFinite(mcManual)) mc = bin(mcManual);
    else {
      let jmax = 0;
      for (let j = 1; j < nonc.length; j++) if (nonc[j] > nonc[jmax]) jmax = j;
      mc = keys[jmax] + (Number.isFinite(corr) ? corr : 0);
      mc = bin(mc);
    }
    const sel = bm.filter((m) => m >= mc - 1e-9);
    const n = sel.length;
    let b = NaN, sb = NaN, a = NaN;
    if (n >= 2) {
      const mean = sel.reduce((s, v) => s + v, 0) / n;
      const denom = mean - (mc - binw / 2);
      if (denom > 0) {
        b = Math.LOG10E / denom;
        const v = sel.reduce((s, x) => s + (x - mean) ** 2, 0) / (n * (n - 1));
        sb = 2.3 * b * b * Math.sqrt(v);
        a = Math.log10(n) + b * mc;
      }
    }
    return {keys, nonc, cum, mc, n, b, sb, a};
  }

  function fmdPlot() {
    const div = el('fmd');
    const f = CG.settings.fmd;
    const data = [];
    const info = [];
    const notes = [];
    plotLayers().forEach((L, k) => {
      const mags = [];
      for (let i = 0; i < L.n; i++) if (L.vis[i] && Number.isFinite(L.mag[i])) mags.push(L.mag[i]);
      if (mags.length < 2) return;
      const s = fmdStats(mags, f.bin > 0 ? f.bin : 0.1, f.mcMode, f.corr, f.mc);
      const col = L.style.color || CG.colors.CATEGORICAL[k % CG.colors.CATEGORICAL.length];
      data.push({type: 'bar', x: s.keys, y: s.nonc, name: L.name + ' (non-cum.)', marker: {color: col, opacity: 0.35},
        width: (f.bin > 0 ? f.bin : 0.1) * 0.9, hovertemplate: 'M %{x:.2f}: %{y}<extra></extra>'});
      data.push({type: 'scatter', mode: 'markers', x: s.keys, y: s.cum, name: L.name + ' (cum.)',
        marker: {color: col, size: 6, line: {width: 0.5, color: '#222'}}, hovertemplate: 'N(≥%{x:.2f}) = %{y}<extra></extra>'});
      if (Number.isFinite(s.b)) {
        const mx = s.keys[s.keys.length - 1];
        const xs = [s.mc, mx];
        data.push({type: 'scatter', mode: 'lines', x: xs, y: xs.map((m) => Math.pow(10, s.a - s.b * m)),
          line: {color: col, width: 2, dash: 'dash'}, hoverinfo: 'skip', name: 'fit'});
        data.push({type: 'scatter', mode: 'lines', x: [s.mc, s.mc], y: [0.8, s.n * 1.5],
          line: {color: col, width: 1, dash: 'dot'}, hoverinfo: 'skip', name: 'Mc'});
      }
      if (Number.isFinite(s.b)) {
        notes.push({text: '<b>b = ' + s.b.toFixed(2) + ' ± ' + s.sb.toFixed(2) + '</b> · Mc ' + s.mc.toFixed(1) + ' · N ' + mags.length +
          ' · ' + CG.esc(L.name.length > 26 ? L.name.slice(0, 25) + '…' : L.name), color: col});
      }
      info.push('<b>' + CG.esc(L.name) + '</b><br>N = ' + mags.length + ', Mc = ' + s.mc.toFixed(2) +
        '<br>b = ' + (Number.isFinite(s.b) ? s.b.toFixed(2) + ' ± ' + s.sb.toFixed(2) : '—') +
        ' (N≥Mc: ' + s.n + ')<br>a = ' + (Number.isFinite(s.a) ? s.a.toFixed(2) : '—'));
    });
    const layout = baseLayout({
      barmode: 'overlay',
      xaxis: axis({title: {text: 'Magnitude'}}),
      yaxis: axis({title: {text: 'Number of events'}, type: 'log', dtick: 1}),
      // the fit of each catalogue, written in the plot (and so in its image)
      annotations: notes.map((n, k) => ({text: n.text, xref: 'paper', yref: 'paper', x: 0.99, y: 0.98 - 0.085 * k,
        xanchor: 'right', yanchor: 'top', showarrow: false, font: {size: 11, color: n.color},
        bgcolor: 'rgba(255,255,255,0.85)'})),
    });
    Plotly.react(div, data, layout, CONFIG);
    document.getElementById('fmd-info').innerHTML = info.join('<hr>') ||
      '<span class="muted">No visible events with magnitude.</span>';
    state.fmd.dirty = false;
  }

  /* ------------------------------------------------------ P/T stereonet */

  function eqArea(trend, plunge) {
    const r = Math.SQRT2 * Math.sin((90 - plunge) * Math.PI / 360);
    const t = trend * Math.PI / 180;
    return [r * Math.sin(t), r * Math.cos(t)];
  }

  function axisVector(trend, plunge) {
    const t = trend * Math.PI / 180, p = plunge * Math.PI / 180;
    return [Math.cos(p) * Math.cos(t), Math.cos(p) * Math.sin(t), Math.sin(p)];
  }

  /* Principal eigenvector of the orientation tensor (power iteration). */
  function meanAxis(list) {
    if (!list.length) return null;
    const T = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
    for (const [tr, pl] of list) {
      const v = axisVector(tr, pl);
      for (let a = 0; a < 3; a++) for (let b = 0; b < 3; b++) T[a][b] += v[a] * v[b];
    }
    let v = [1, 0.5, 0.25];
    for (let k = 0; k < 200; k++) {
      const w = [0, 1, 2].map((a) => T[a][0] * v[0] + T[a][1] * v[1] + T[a][2] * v[2]);
      const n = Math.hypot(w[0], w[1], w[2]);
      if (!(n > 0)) return null;
      v = w.map((x) => x / n);
    }
    if (v[2] < 0) v = v.map((x) => -x);
    const trend = ((Math.atan2(v[1], v[0]) * 180 / Math.PI) % 360 + 360) % 360;
    const plunge = Math.asin(CG.clamp(v[2], -1, 1)) * 180 / Math.PI;
    return [trend, plunge];
  }

  function densityTrace(list, color) {
    const ng = 61, kappa = 20;
    const xs = [], vecs = list.map(([tr, pl]) => axisVector(tr, pl));
    for (let j = 0; j < ng; j++) xs.push(-1 + 2 * j / (ng - 1));
    const z = [];
    for (let jy = 0; jy < ng; jy++) {
      const row = [];
      for (let jx = 0; jx < ng; jx++) {
        const x = xs[jx], y = xs[jy];
        const r = Math.hypot(x, y);
        if (r > 1) { row.push(null); continue; }
        const plunge = 90 - 2 * Math.asin(CG.clamp(r / Math.SQRT2, 0, 1)) * 180 / Math.PI;
        const trend = Math.atan2(x, y) * 180 / Math.PI;
        const u = axisVector(trend, plunge);
        let d = 0;
        for (const v of vecs) d += Math.exp(kappa * (Math.abs(u[0] * v[0] + u[1] * v[1] + u[2] * v[2]) - 1));
        row.push(d);
      }
      z.push(row);
    }
    return {type: 'contour', x: xs, y: xs, z, hoverinfo: 'skip', showscale: false,
      contours: {coloring: 'lines'}, line: {width: 1.2}, colorscale: [[0, color], [1, color]], ncontours: 6};
  }

  function ptPlot() {
    const div = el('pt');
    const o = CG.settings.pt;
    const show = ['p', 't', 'b'].filter((a) => o[a]);
    const sym = {p: 'circle', t: 'triangle-up', b: 'square'};
    const fixed = {p: '#2b6cb0', t: '#d62828', b: '#7a7a7a'};
    const names = {p: 'P', t: 'T', b: 'B'};
    const data = [];
    const shapes = [];
    // net
    const circ = (r) => ({type: 'circle', xref: 'x', yref: 'y', x0: -r, x1: r, y0: -r, y1: r,
      line: {color: r === 1 ? '#000' : '#bbb', width: r === 1 ? 1.5 : 0.8, dash: r === 1 ? 'solid' : 'dot'}});
    for (const pl of [30, 60]) shapes.push(circ(Math.SQRT2 * Math.sin((90 - pl) * Math.PI / 360)));
    for (let az = 0; az < 180; az += 30) {
      const a = az * Math.PI / 180;
      shapes.push({type: 'line', x0: -Math.sin(a), y0: -Math.cos(a), x1: Math.sin(a), y1: Math.cos(a),
        line: {color: '#ddd', width: 0.8}});
    }
    shapes.push(circ(1));
    state.pt.map = [];
    let nmt = 0;
    const lists = {p: [], t: [], b: []};
    for (const L of plotLayers()) {
      if (!L.hasMT) continue;
      const idx = [];
      for (let i = 0; i < L.n; i++) if (L.vis[i] && L.mtIdx[i] >= 0) idx.push(i);
      nmt += idx.length;
      for (const a of show) {
        const x = [], y = [], c = [], ii = [];
        for (const i of idx) {
          const k = L.mtIdx[i];
          const tr = L.mt[a + '_tr'][k], pl = L.mt[a + '_pl'][k];
          if (tr === null || pl === null) continue;
          const p = eqArea(tr, pl);
          x.push(p[0]); y.push(p[1]); c.push(o.color === 'fixed' ? fixed[a] : L.colors[i]); ii.push(i);
          lists[a].push([tr, pl]);
        }
        state.pt.map.push({L, idx: ii});
        data.push({type: 'scatter', mode: 'markers', x, y, name: names[a],
          marker: {symbol: sym[a], color: c, size: 9, line: {width: 0.7, color: '#111'}},
          hovertemplate: names[a] + '<extra>' + CG.esc(L.name) + '</extra>'});
      }
    }
    const nPoints = data.length;
    if (o.density) for (const a of show) if (lists[a].length >= 3) data.push(densityTrace(lists[a], fixed[a]));
    const info = ['N = ' + nmt + ' visible MTs'];
    if (o.mean) {
      for (const a of show) {
        const m = meanAxis(lists[a]);
        if (!m) continue;
        const p = eqArea(m[0], m[1]);
        data.push({type: 'scatter', mode: 'markers', x: [p[0]], y: [p[1]], hoverinfo: 'skip',
          marker: {symbol: 'star', size: 18, color: fixed[a], line: {width: 1.2, color: '#000'}}});
        info.push(names[a] + ' mean: ' + m[0].toFixed(0) + '° / ' + m[1].toFixed(0) + '°');
      }
    }
    state.pt.offset = 0;
    state.pt.nPoints = nPoints;
    const ax = {range: [-1.12, 1.12], showgrid: false, zeroline: false, showticklabels: false, ticks: ''};
    const layout = baseLayout({
      margin: {l: 10, r: 10, t: 10, b: 10},
      xaxis: Object.assign({}, ax, {constrain: 'domain'}),
      yaxis: Object.assign({}, ax, {scaleanchor: 'x', scaleratio: 1, constrain: 'domain'}),
      shapes,
      annotations: [['N', 0, 1.06], ['E', 1.06, 0], ['S', 0, -1.06], ['W', -1.06, 0]].map(([t, x, y]) =>
        ({text: '<b>' + t + '</b>', x, y, showarrow: false, font: {size: 12}})).concat([{
        // key of the symbols (coloured when the axes have fixed colours)
        text: show.map((a) => '<span style="color:' + (o.color === 'fixed' ? fixed[a] : '#555') + '">' +
          {p: '●', t: '▲', b: '■'}[a] + ' ' + names[a] + '</span>').join('   ') + '   ★ mean',
        xref: 'paper', yref: 'paper', x: 0.5, y: 0, xanchor: 'center', yanchor: 'bottom', showarrow: false,
        font: {size: 10, color: '#555'}}]),
      dragmode: false,
    });
    Plotly.react(div, data, layout, Object.assign({}, CONFIG, {scrollZoom: false}));
    if (!div._cgBound) {
      div._cgBound = true;
      div.on('plotly_hover', (ev) => {
        const p = ev.points && ev.points[0];
        if (!p || p.curveNumber >= state.pt.nPoints) return;
        const m = state.pt.map[p.curveNumber];
        if (m) CG.mapLayer.setHover({L: m.L, i: m.idx[p.pointNumber]}, 'pt');
      });
      div.on('plotly_unhover', () => CG.mapLayer.setHover(null, 'pt'));
    }
    document.getElementById('pt-info').innerHTML = info.join('<br>');
    state.pt.dirty = false;
    state.pt.drawn = true;
    CG.plotMarks.set(div, marks('pt'));
  }

  /* ------------------------------------------------------- highlight */

  function hlMarks(tab) {
    const hv = CG.hover;
    if (!hv || !hv.L.vis[hv.i] || !hv.L.style.plots) return [];
    if (tab === 'td' || tab === 'tm') {
      if (hv.L.noTime) return [];
      const v = tab === 'td' ? hv.L.dep[hv.i] : hv.L.mag[hv.i];
      return Number.isFinite(v) ? ringMarks([[hv.L.t[hv.i] * 1000, v]], plotRadius(tab, hv.L.r[hv.i])) : [];
    }
    if (tab === 'pt') {
      const k = hv.L.mtIdx[hv.i];
      if (k < 0) return [];
      const pts = [];
      for (const a of ['p', 't', 'b']) {
        if (!CG.settings.pt[a]) continue;
        const tr = hv.L.mt[a + '_tr'][k], pl = hv.L.mt[a + '_pl'][k];
        if (tr !== null && pl !== null) pts.push(eqArea(tr, pl));
      }
      return ringMarks(pts, 4.5);
    }
    return [];
  }

  /* rings and box over a drawn plot: no Plotly call (see CG.plotMarks) */
  function applyHighlight(tab) {
    const st = state[tab];
    const div = el(tab);
    if (!st || !st.drawn || !div || !div._fullLayout) return;
    CG.plotMarks.set(div, marks(tab));
  }

  const highlightThrottled = CG.rafThrottle((source) => {
    const tab = active();
    if (tab === source) return;
    if (['td', 'tm', 'pt'].includes(tab) && !state[tab].dirty) applyHighlight(tab);
  });

  /* --------------------------------------------------------- dispatch */

  function emptyPlot(tab, msg) {
    const div = el(tab);
    Plotly.react(div, [], baseLayout({
      uirevision: 'empty',
      xaxis: {visible: false}, yaxis: {visible: false},
      annotations: [{text: msg, xref: 'paper', yref: 'paper', x: 0.5, y: 0.5, showarrow: false,
        font: {size: 13, color: '#888'}}],
    }), CONFIG);
    if (state[tab]) { state[tab].dirty = false; state[tab].drawn = false; }
    CG.plotMarks.set(div, []);
  }

  function render(tab) {
    if (CG.settings.panelCollapsed) return;
    if (!plotLayers().length) {
      emptyPlot(tab, CG.cats.length ? 'No catalogue visible in the plots' :
        'No data: add a catalogue with ＋ Catalogue');
      if (tab === 'fmd') document.getElementById('fmd-info').innerHTML = '';
      if (tab === 'pt') document.getElementById('pt-info').innerHTML = '';
      return;
    }
    try {
      if (tab === 'td') timePlot('td', 'dep');
      else if (tab === 'tm') timePlot('tm', 'mag');
      else if (tab === 'cum') cumPlot();
      else if (tab === 'fmd') fmdPlot();
      else if (tab === 'pt') ptPlot();
    } catch (e) {
      CG.error(e, 'plot');
    }
  }

  let lastRender = 0;
  let trailing = null;

  /* Called by the update pipeline. During animation the redraw rate of the
   * (expensive) plots is limited; the last state is always drawn. */
  function update(timeOnly) {
    for (const k of Object.keys(state)) state[k].dirty = true;
    const tab = active();
    if (!(tab in state)) return;
    const now = performance.now();
    const minGap = CG.timebar && CG.timebar.playing ? 180 : 0;
    clearTimeout(trailing);
    if (now - lastRender >= minGap) {
      lastRender = now;
      render(tab);
    } else {
      trailing = setTimeout(() => { lastRender = performance.now(); render(active()); }, minGap);
    }
  }

  function showTab(tab) {
    if (tab in state && state[tab].dirty) render(tab);
    resize();
  }

  function resize() {
    const tab = active();
    const div = el(tab);
    if (div && div.data) {
      try { Plotly.Plots.resize(div); } catch (e) { /* not drawn yet */ }
    }
    if (tab === 'sec') CG.sections.resize();
  }

  /* Export the current plot as SVG/PNG through Plotly (vector SVG). */
  async function toImage(tab, format, width, height) {
    const div = el(tab);
    if (!div || !div.data) throw new Error('the plot is empty');
    // WebGL traces are rasterised in SVG: render a vector copy
    const data = div.data.map((t) => Object.assign({}, t, {type: t.type === 'scattergl' ? 'scatter' : t.type}));
    const tmp = document.createElement('div');
    tmp.style.position = 'fixed'; tmp.style.left = '-10000px'; tmp.style.top = '0';
    tmp.style.width = width + 'px'; tmp.style.height = height + 'px';
    document.body.appendChild(tmp);
    try {
      const layout = Object.assign({}, div.layout, {width, height, paper_bgcolor: '#fff'});
      await Plotly.newPlot(tmp, data, layout, {staticPlot: true});
      return await Plotly.toImage(tmp, {format, width, height, scale: format === 'png' ? 3 : 1});
    } finally {
      Plotly.purge(tmp);
      tmp.remove();
    }
  }

  function init() {
    bindBar();
    renderBar();
  }

  return {init, update, highlight: highlightThrottled, showTab, resize, render, toImage, fmdStats, meanAxis, eqArea,
    renderBar, toggleBoxTool, escapeBox, resetBox, clearBox, previousBox, boxText};
})();
