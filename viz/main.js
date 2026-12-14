import {
  createAppState,
  GRADIENT_FILTER_MIN,
  GRADIENT_FILTER_MAX,
  GRADIENT_METRICS,
  UNCERTAIN_MIN_PCT,
  registerVariantMetrics,
} from './js/state/appState.js';
import {
  CURRENT_DATASET,
  DATASETS,
  GRADIENT_COLOR_STOPS,
  GRADIENT_REGIONS,
  PREFERRED_GRADIENT_METRIC,
  initMap,
  setMapGradientMetric,
  setMapGradientFilter,
  setMapBasemap,
  setMapRelief,
  setMapBuildings,
  setMapDem,
  setMapUncertaintyMode,
} from './js/map/initMap.js';
import { setupSegmentHover } from './js/map/segmentHover.js';
import { setupProfileView } from './js/profile/profileView.js';
import { createDemClient } from './js/elevation/demClient.js';
import {
  DEFAULT_DEM_ID,
  getDemSource,
  listDemSources,
  loadDemConfig,
  resolveDemId,
} from './js/elevation/demSources.js';
import { setupAnalysisPanel } from './js/analysis/analysisPanel.js';

// ── Resolve DOM references up-front so the subscribe-time render doesn't
// trip over temporal-dead-zone references. (We can't subscribe before
// these exist because subscribers fire immediately with the initial
// state.) ────────────────────────────────────────────────────────────────
const minThumb = document.getElementById('legend-thumb-min');
const maxThumb = document.getElementById('legend-thumb-max');
const dimLeft = document.getElementById('legend-dim-left');
const dimRight = document.getElementById('legend-dim-right');
const filterText = document.getElementById('legend-filter-text');
const filterReadout = document.getElementById('legend-filter-readout');
const filterReset = document.getElementById('legend-filter-reset');
const routingPanel = document.getElementById('routing-panel');
const routingPanelToggle = document.getElementById('routing-panel-toggle');
const mapSettingsPanel = document.getElementById('map-settings-panel');
const mapSettingsToggle = document.getElementById('map-settings-toggle');
const mapSettingsPanelToggle = document.getElementById('map-settings-panel-toggle');
const basemapButtons = Array.from(document.querySelectorAll('.basemap-btn[data-basemap]'));
const reliefToggle = document.getElementById('toggle-relief');
const buildingsToggle = document.getElementById('toggle-buildings');
const uncertButtons = Array.from(document.querySelectorAll('.uncert-picker-btn[data-uncert]'));
document.getElementById('legend-uncert-threshold').textContent = String(UNCERTAIN_MIN_PCT);

const range = GRADIENT_FILTER_MAX - GRADIENT_FILTER_MIN;

// Höhenmodell für Relief und Live-Profil: ?hoehenmodell=aws, sonst Mapterhorn.
// MapTiler steht nur zur Wahl, wenn data/config.json einen Schlüssel trägt.
const demConfig = await loadDemConfig();
const initialDemId = resolveDemId(new URLSearchParams(window.location.search).get('hoehenmodell'), demConfig);
const appState = createAppState({ gradientMetric: PREFERRED_GRADIENT_METRIC, demSource: initialDemId });
const demClient = createDemClient(getDemSource(initialDemId, demConfig));

const mapApi = await initMap('map');

// ── Datensatz (datasets.json): Hauptlauf und Benchmark-Städte ──────────
setupDatasetPicker();

function setupDatasetPicker() {
  const row = document.getElementById('dataset-row');
  const select = document.getElementById('dataset-select');
  const note = document.getElementById('dataset-note');
  if (!row || DATASETS.length < 2) return;
  const describe = (d) => {
    const parts = [];
    if (d.stand) parts.push(`Stand ${d.stand.split('-').reverse().join('.')}`);
    if (d.pr) parts.push(`PR #${d.pr}`);
    if (d.varianten) parts.push('mit Glättungs-Varianten');
    return parts.join(' · ');
  };
  for (const d of DATASETS) {
    const option = document.createElement('option');
    option.value = d.id;
    option.textContent = d.label ?? d.id;
    select.appendChild(option);
  }
  if (!CURRENT_DATASET) {
    // eigene Kacheln per ?pmtiles=: Auswahl als Sprung zurück anbieten
    const option = document.createElement('option');
    option.value = '';
    option.textContent = 'eigene Kacheln (?pmtiles)';
    select.prepend(option);
  }
  select.value = CURRENT_DATASET ?? '';
  const current = DATASETS.find((d) => d.id === CURRENT_DATASET);
  note.textContent = current ? describe(current) : '';
  row.hidden = false;
  select.addEventListener('change', () => {
    const target = DATASETS.find((d) => d.id === select.value);
    if (!target) return;
    const url = new URL(window.location.href);
    url.searchParams.delete('pmtiles');
    if (target.id === 'haupt') url.searchParams.delete('datensatz');
    else url.searchParams.set('datensatz', target.id);
    // Position behalten, wenn sie im neuen Datensatz liegt; sonst springt die Karte hin
    const c = mapApi.map.getCenter();
    const b = target.bbox;
    const inside = Array.isArray(b) && c.lng >= b[0] && c.lng <= b[2] && c.lat >= b[1] && c.lat <= b[3];
    if (!inside) url.hash = '';
    window.location.assign(url.toString());
  });
}

// ── Karte färben nach: alle Verfahren, Glättungs-Varianten als Gruppe ──
const metricSelect = document.getElementById('metric-select');
const metricInfo = document.getElementById('metric-info');
registerVariantMetrics(mapApi.variants ?? []);
let variantGroup = null;
for (const m of GRADIENT_METRICS) {
  if (m.variant && !variantGroup) {
    variantGroup = document.createElement('optgroup');
    variantGroup.label = 'Varianten zum Vergleich';
    metricSelect.appendChild(variantGroup);
  }
  const option = document.createElement('option');
  option.value = m.id;
  option.textContent = m.label;
  (m.variant ? variantGroup : metricSelect).appendChild(option);
}
metricSelect.addEventListener('change', () => appState.setGradientMetric(metricSelect.value));

function syncMetricInfo(metricId) {
  const metric = GRADIENT_METRICS.find((m) => m.id === metricId);
  metricInfo.textContent = metric?.info ?? '';
  if (metricSelect.value !== metricId) metricSelect.value = metricId;
  clampMetricInfo();
}

// Methodik auf drei Zeilen kürzen; „mehr“ nur, wenn wirklich etwas fehlt.
// Gemessen wird nach dem Layout – auf dem Handy erst, wenn die Legende offen ist.
const metricInfoMore = document.getElementById('metric-info-more');
function clampMetricInfo() {
  metricInfo.classList.remove('is-expanded');
  metricInfoMore.textContent = 'mehr';
  requestAnimationFrame(() => {
    metricInfoMore.hidden = metricInfo.scrollHeight <= metricInfo.clientHeight + 1;
  });
}
metricInfoMore.addEventListener('click', () => {
  const expanded = metricInfo.classList.toggle('is-expanded');
  metricInfoMore.textContent = expanded ? 'weniger' : 'mehr';
});

setupProfileView(appState);
const segmentApi = setupSegmentHover({ map: mapApi.map, appState, demClient });

// Handy: Legende und Filter unter einem Knopf; der Knopf zeigt, ob ein Filter greift
const mapControls = document.querySelector('.panel-map-controls');
const moreButton = document.getElementById('map-controls-more');
const moreState = document.getElementById('map-controls-more-state');
moreButton?.addEventListener('click', () => {
  const open = mapControls.classList.toggle('is-open');
  moreButton.setAttribute('aria-expanded', String(open));
  if (open) clampMetricInfo();
});
if (filterText && moreState) {
  const syncMoreState = () => {
    const text = filterText.textContent.trim();
    moreState.textContent = text && text !== 'alle Steigungen' ? `· ${text}` : '';
  };
  new MutationObserver(syncMoreState).observe(filterText, { childList: true, characterData: true, subtree: true });
  syncMoreState();
}
setupAnalysisPanel({
  map: mapApi.map,
  appState,
  regions: GRADIENT_REGIONS,
  regionUrls: mapApi.regionUrls,
  colorStops: GRADIENT_COLOR_STOPS,
  pinWay: segmentApi.pinWay,
});

// ── Unsichere Steigungen: gestrichelt / ausblenden / normal ─────────────
uncertButtons.forEach((btn) => {
  btn.addEventListener('click', () => {
    appState.setUncertaintyMode(btn.dataset.uncert);
  });
});

// ── Dual-range legend slider ────────────────────────────────────────────
const handleSliderInput = (which) => () => {
  const minVal = Number(minThumb.value);
  const maxVal = Number(maxThumb.value);
  // Prevent thumbs from crossing — nudge the other thumb out of the way so
  // a drag from either side feels equally direct.
  if (which === 'min' && minVal > maxVal) {
    maxThumb.value = String(minVal);
  } else if (which === 'max' && maxVal < minVal) {
    minThumb.value = String(maxVal);
  }
  appState.setGradientFilterRange({
    min: Number(minThumb.value),
    max: Number(maxThumb.value),
  });
};

minThumb.addEventListener('input', handleSliderInput('min'));
maxThumb.addEventListener('input', handleSliderInput('max'));

filterReset.addEventListener('click', () => {
  appState.setGradientFilterRange({
    min: GRADIENT_FILTER_MIN,
    max: GRADIENT_FILTER_MAX,
  });
});

routingPanelToggle.addEventListener('click', () => {
  const collapsed = routingPanel.classList.toggle('is-collapsed');
  routingPanelToggle.setAttribute('aria-expanded', String(!collapsed));
  routingPanelToggle.setAttribute('title', collapsed ? 'Panel erweitern' : 'Panel minimieren');
});

// ── Karte panel (basemap + relief + buildings) ──────────────────────────
// Panel starts collapsed (see `is-collapsed` in index.html) — the toggle
// button is the only thing visible until the user opens it.
const syncMapSettingsVisibility = () => {
  const collapsed = mapSettingsPanel.classList.contains('is-collapsed');
  mapSettingsToggle.setAttribute('aria-expanded', String(!collapsed));
  mapSettingsToggle.style.display = collapsed ? '' : 'none';
};
const toggleMapSettings = () => {
  mapSettingsPanel.classList.toggle('is-collapsed');
  syncMapSettingsVisibility();
};
mapSettingsToggle.addEventListener('click', toggleMapSettings);
mapSettingsPanelToggle.addEventListener('click', toggleMapSettings);
syncMapSettingsVisibility();

basemapButtons.forEach((btn) => {
  btn.addEventListener('click', () => {
    appState.setBasemap(btn.dataset.basemap);
  });
});

reliefToggle.addEventListener('change', (event) => {
  appState.setReliefEnabled(event.target.checked);
});

buildingsToggle.addEventListener('change', (event) => {
  appState.setBuildingsEnabled(event.target.checked);
});

// ── Höhenmodell (Relief, 3D-Gelände, Live-Profil) ──────────────────────
const demSelect = document.getElementById('dem-select');
const demNote = document.getElementById('dem-note');
const liveTitle = document.getElementById('live-title');
const liveSource = document.getElementById('live-source');
for (const source of listDemSources(demConfig)) {
  const option = document.createElement('option');
  option.value = source.id;
  option.textContent = source.label;
  demSelect.appendChild(option);
}
demSelect.addEventListener('change', () => appState.setDemSource(demSelect.value));

function syncDemPicker(demId) {
  const source = getDemSource(demId, demConfig);
  demSelect.value = source.id;
  demNote.textContent = source.note;
  // Link teilen mit Höhenmodell; die Voreinstellung braucht keinen Parameter
  const url = new URL(window.location.href);
  if (source.id === DEFAULT_DEM_ID) url.searchParams.delete('hoehenmodell');
  else url.searchParams.set('hoehenmodell', source.id);
  if (url.href !== window.location.href) window.history.replaceState(null, '', url);
}

// Titel und Quellenangabe des Live-Profils: das Modell, aus dem das gezeigte
// Profil stammt; solange keins da ist, das gewählte
let shownLiveDemId = null;
function syncLiveSource(state) {
  // Läuft bei jedem State-Update (auch 60/s beim Überfahren des Profils)
  if ((state.profileData?.dem?.id ?? state.demSource) === shownLiveDemId) return;
  const dem = state.profileData?.dem ?? getDemSource(state.demSource, demConfig);
  if (!dem) return;
  shownLiveDemId = dem.id;
  const isDefault = dem.id === DEFAULT_DEM_ID;
  liveTitle.textContent = isDefault ? 'aus Mapterhorn DEM (live)' : `aus ${dem.label} (live)`;
  // Mapterhorn nennt die Karte schon; andere Modelle hier mit Quellenangabe
  liveSource.innerHTML = isDefault ? '' : (dem.attribution ?? '');
}

// ── State → map sync ────────────────────────────────────────────────────
const initial = appState.getState();
setMapGradientMetric(mapApi.map, initial.gradientMetric);
syncMetricInfo(initial.gradientMetric);
applyMapFilter(initial);
setMapBasemap(mapApi.map, initial.basemap);
setMapDem(mapApi.map, getDemSource(initial.demSource, demConfig));
syncDemPicker(initial.demSource);
syncLiveSource(initial);
setMapRelief(mapApi.map, initial.reliefEnabled);
setMapBuildings(mapApi.map, initial.buildingsEnabled);
setMapUncertaintyMode(mapApi.map, initial.uncertaintyMode);
syncBasemapButtons(initial.basemap);
syncUncertButtons(initial.uncertaintyMode);
reliefToggle.checked = initial.reliefEnabled;
buildingsToggle.checked = initial.buildingsEnabled;

let lastMetric = initial.gradientMetric;
let lastMin = initial.gradientFilterMin;
let lastMax = initial.gradientFilterMax;
let lastBasemap = initial.basemap;
let lastRelief = initial.reliefEnabled;
let lastBuildings = initial.buildingsEnabled;
let lastUncertaintyMode = initial.uncertaintyMode;
let lastDem = initial.demSource;

appState.subscribe((state) => {
  const metricChanged = state.gradientMetric !== lastMetric;
  const rangeChanged =
    state.gradientFilterMin !== lastMin
    || state.gradientFilterMax !== lastMax;

  if (metricChanged) {
    lastMetric = state.gradientMetric;
    setMapGradientMetric(mapApi.map, lastMetric);
    syncMetricInfo(lastMetric);
  }
  if (metricChanged || rangeChanged) {
    lastMin = state.gradientFilterMin;
    lastMax = state.gradientFilterMax;
    applyMapFilter(state);
  }

  if (state.basemap !== lastBasemap) {
    lastBasemap = state.basemap;
    setMapBasemap(mapApi.map, lastBasemap);
    syncBasemapButtons(lastBasemap);
  }
  if (state.reliefEnabled !== lastRelief) {
    lastRelief = state.reliefEnabled;
    setMapRelief(mapApi.map, lastRelief);
    if (reliefToggle.checked !== lastRelief) reliefToggle.checked = lastRelief;
  }
  if (state.buildingsEnabled !== lastBuildings) {
    lastBuildings = state.buildingsEnabled;
    setMapBuildings(mapApi.map, lastBuildings);
    if (buildingsToggle.checked !== lastBuildings) buildingsToggle.checked = lastBuildings;
  }
  if (state.demSource !== lastDem) {
    lastDem = state.demSource;
    const source = getDemSource(lastDem, demConfig);
    setMapDem(mapApi.map, source);
    demClient.setSource(source);
    syncDemPicker(lastDem);
    segmentApi.refreshProfile();
  }
  syncLiveSource(state);

  if (state.uncertaintyMode !== lastUncertaintyMode) {
    lastUncertaintyMode = state.uncertaintyMode;
    setMapUncertaintyMode(mapApi.map, lastUncertaintyMode);
    syncUncertButtons(lastUncertaintyMode);
  }

  syncSliderUi(state);
});

function syncBasemapButtons(active) {
  basemapButtons.forEach((btn) => {
    btn.classList.toggle('selected', btn.dataset.basemap === active);
  });
}

function syncUncertButtons(active) {
  uncertButtons.forEach((btn) => {
    const selected = btn.dataset.uncert === active;
    btn.classList.toggle('selected', selected);
    btn.setAttribute('aria-pressed', String(selected));
  });
}

function applyMapFilter(state) {
  setMapGradientFilter(mapApi.map, {
    metric: state.gradientMetric,
    min: state.gradientFilterMin,
    max: state.gradientFilterMax,
    legendMax: GRADIENT_FILTER_MAX,
  });
}

function syncSliderUi(state) {
  const { gradientFilterMin: min, gradientFilterMax: max } = state;

  if (Number(minThumb.value) !== min) minThumb.value = String(min);
  if (Number(maxThumb.value) !== max) maxThumb.value = String(max);

  const leftPct = ((min - GRADIENT_FILTER_MIN) / range) * 100;
  const rightPct = 100 - ((max - GRADIENT_FILTER_MIN) / range) * 100;
  dimLeft.style.width = `${leftPct}%`;
  dimRight.style.width = `${rightPct}%`;

  const isDefault = min === GRADIENT_FILTER_MIN && max === GRADIENT_FILTER_MAX;
  if (isDefault) {
    filterText.textContent = 'alle Steigungen';
  } else {
    const lo = formatPercent(min);
    const hi = max >= GRADIENT_FILTER_MAX ? `${formatPercent(max)}+` : formatPercent(max);
    filterText.textContent = `nur ${lo} – ${hi}`;
  }
  filterReset.hidden = isDefault;
  // Nur zu sehen, wenn ein Filter greift
  filterReadout.hidden = isDefault;
}

function formatPercent(value) {
  return Number.isInteger(value) ? `${value} %` : `${value.toFixed(1)} %`;
}
