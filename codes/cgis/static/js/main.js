/* cgis - start-up. */
'use strict';

(async function main() {
  try {
    CG.config = await CG.api('init');
  } catch (e) {
    document.body.innerHTML = '<div style="padding:40px;font:15px sans-serif">cgis: cannot reach the server (' +
      CG.esc(e.message) + ').</div>';
    return;
  }
  if (typeof L === 'undefined' || typeof Plotly === 'undefined') {
    CG.toast('Leaflet/Plotly could not be loaded: an internet connection is needed for the maps.', 'error', 0);
    return;
  }
  CG.settings = CG.defaults();

  CG.mapLayer.init();
  CG.tools.init();
  CG.objects.init();
  CG.timebar.init();
  CG.plots.init();
  CG.sections.init();
  CG.ui.init();
  CG.ui.syncAll();
  CG.ui.updateLegend();
  CG.ready = true;
  CG.invalidate('data');

  const su = CG.config.startup || {};
  if (su.session) {
    await CG.session.restore(su.session);
  } else {
    for (const p of su.catalogs || []) await CG.ui.loadCatalog(p);
    for (const p of su.stations || []) await CG.ui.loadStations(p);
    if (!(su.catalogs || []).length && !(su.stations || []).length) {
      CG.toast('Add a catalogue or a station file with ＋ Catalogue / ＋ Stations. Press ? for help.', 'info', 8000);
    }
  }
  setTimeout(() => CG.mapLayer.map.invalidateSize(), 100);
})();
