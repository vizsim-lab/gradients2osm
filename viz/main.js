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
  setMapUncertaintyMode,
} from './js/map/initMap.js';
import { setupSegmentHover } from './js/map/segmentHover.js';
import { setupProfileView } from './js/profile/profileView.js';
import { createMapterhornClient } from './js/elevation/mapterhornClient.js';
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

const appState = createAppState({ gradientMetric: PREFERRED_GRADIENT_METRIC });
const mapterhornClient = createMapterhornClient();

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

// ── Glättungs-Varianten (falls die Kacheln welche tragen) ──────────────
const variantPicker = document.getElementById('variant-picker');
const variantSelect = document.getElementById('variant-select');
const metricInfo = document.getElementById('metric-info');
const variantMetrics = registerVariantMetrics(mapApi.variants ?? []);
if (variantMetrics.length) {
  for (const m of variantMetrics) {
    const option = document.createElement('option');
    option.value = m.id;
    option.textContent = m.label;
    variantSelect.appendChild(option);
  }
  variantPicker.hidden = false;
  variantSelect.addEventListener('change', () => {
    if (variantSelect.value) appState.setGradientMetric(variantSelect.value);
  });
}

function syncMetricInfo(metricId) {
  const metric = GRADIENT_METRICS.find((m) => m.id === metricId);
  metricInfo.textContent = metric?.info ?? '';
  const isVariant = Boolean(metric?.variant);
  variantSelect.value = isVariant ? metricId : '';
  variantSelect.classList.toggle('is-active', isVariant);
}

setupProfileView(appState);
const segmentApi = setupSegmentHover({ map: mapApi.map, appState, mapterhornClient });

// Handy: Legende, Filter und Variante unter einem Knopf; der Knopf zeigt, ob ein Filter greift
const mapControls = document.querySelector('.panel-map-controls');
const moreButton = document.getElementById('map-controls-more');
const moreState = document.getElementById('map-controls-more-state');
moreButton?.addEventListener('click', () => {
  const open = mapControls.classList.toggle('is-open');
  moreButton.setAttribute('aria-expanded', String(open));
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

// ── Metric picker ───────────────────────────────────────────────────────
document.querySelectorAll('.metric-picker-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    appState.setGradientMetric(btn.dataset.metric);
  });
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

// ── State → map sync ────────────────────────────────────────────────────
const initial = appState.getState();
setMapGradientMetric(mapApi.map, initial.gradientMetric);
syncMetricInfo(initial.gradientMetric);
applyMapFilter(initial);
setMapBasemap(mapApi.map, initial.basemap);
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
}

function formatPercent(value) {
  return Number.isInteger(value) ? `${value} %` : `${value.toFixed(1)} %`;
}
