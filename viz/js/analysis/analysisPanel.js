// Analyse-Modus: Listen zum Durchklicken, um systematische Fehler zu finden.
//
// - „Steilste kurze“: kurze Wege mit hoher Steigung in der Kenngröße, nach der
//   die Karte gerade gefärbt ist, mit Fehlerbildern (unter Brücke, an Brücke,
//   unsicher …) als Filter.
// - „Größte Abweichung“: wo zwei Kenngrößen am weitesten auseinanderliegen.
//
// Grundlage sind die geladenen Kacheln im Kartenausschnitt. Die Liste folgt
// der Karte, bis ein Eintrag angeklickt wird; dann bleibt sie stehen, damit
// man mit ‹ › durch die Kandidaten gehen kann, und ↻ holt den aktuellen
// Ausschnitt.

import { GRADIENT_METRICS } from '../state/appState.js';
import { highwayLabel, underpassLabel } from '../state/labels.js';
import {
  ANALYSIS_FULL_ZOOM,
  collectWays,
  rankDifferences,
  rankSteep,
  readNumber,
} from './analysisData.js';

const STORAGE_KEY = 'gradients2osm.analysis';
const OSM_WAY_URL = 'https://www.openstreetmap.org/way/';

function loadSettings() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}') ?? {};
  } catch {
    return {};
  }
}

function saveSettings(settings) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(settings));
  } catch {
    // privater Modus o. Ä.: dann eben ohne Merken
  }
}

function hexToRgb(hex) {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

// Farbe wie auf der Karte (gleiche Stützstellen, linear dazwischen)
function colorFor(value, stops) {
  if (value === null) return '#c9ced6';
  if (value <= stops[0][0]) return stops[0][1];
  for (let i = 1; i < stops.length; i += 1) {
    const [v1, c1] = stops[i];
    if (value <= v1) {
      const [v0, c0] = stops[i - 1];
      const t = (value - v0) / (v1 - v0);
      const a = hexToRgb(c0);
      const b = hexToRgb(c1);
      const mix = a.map((x, k) => Math.round(x + (b[k] - x) * t));
      return `rgb(${mix.join(',')})`;
    }
  }
  return stops[stops.length - 1][1];
}

function metricLabel(id) {
  return GRADIENT_METRICS.find((m) => m.id === id)?.label ?? id;
}

function formatPct(value) {
  return value === null ? '–' : `${value.toFixed(1)} %`;
}

export function setupAnalysisPanel({ map, appState, regions, colorStops, pinWay }) {
  const dom = {
    root: document.getElementById('analysis-panel'),
    badge: document.getElementById('analysis-badge'),
    nav: document.getElementById('analysis-nav'),
    prev: document.getElementById('analysis-prev'),
    next: document.getElementById('analysis-next'),
    pos: document.getElementById('analysis-pos'),
    navTab: document.getElementById('analysis-nav-tab'),
    listButton: document.getElementById('analysis-list-btn'),
    content: document.getElementById('routing-panel-content'),
    tabs: Array.from(document.querySelectorAll('.analysis-tab')),
    panes: Array.from(document.querySelectorAll('.analysis-pane')),
    scopeText: document.getElementById('analysis-scope-text'),
    refresh: document.getElementById('analysis-refresh'),
    maxLen: document.getElementById('analysis-maxlen'),
    minGrade: document.getElementById('analysis-mingrade'),
    metricHint: document.getElementById('analysis-metric-hint'),
    cats: document.getElementById('analysis-cats'),
    listSteep: document.getElementById('analysis-list-steil'),
    metricA: document.getElementById('analysis-metric-a'),
    metricB: document.getElementById('analysis-metric-b'),
    maxLenDiff: document.getElementById('analysis-maxlen-diff'),
    listDiff: document.getElementById('analysis-list-abweichung'),
    diffHint: document.getElementById('analysis-diff-hint'),
  };
  if (!dom.root) return null;

  const saved = loadSettings();
  const settings = {
    open: Boolean(saved.open),
    tab: saved.tab === 'abweichung' ? 'abweichung' : 'steil',
    maxLen: saved.maxLen ?? '60',
    minGrade: saved.minGrade ?? '6',
    category: null,
    metricA: saved.metricA ?? null,
    metricB: saved.metricB ?? null,
    maxLenDiff: saved.maxLenDiff ?? '',
  };

  // Ausschnitt, auf den sich die Listen beziehen, samt eingesammelten Wegen
  let scope = null;
  let frozen = false;
  let lastViewKey = '';
  let currentList = [];
  let activeKey = null;
  let scopeExtra = '';

  // ── Auswahlfelder für den Vergleich ───────────────────────────────────
  function fillMetricSelects() {
    for (const select of [dom.metricA, dom.metricB]) {
      select.replaceChildren();
      for (const m of GRADIENT_METRICS) {
        const option = document.createElement('option');
        option.value = m.id;
        option.textContent = m.label;
        select.appendChild(option);
      }
    }
    const ids = GRADIENT_METRICS.map((m) => m.id);
    const firstVariant = GRADIENT_METRICS.find((m) => m.variant)?.id;
    if (!ids.includes(settings.metricA)) settings.metricA = 'gradient_wh_pct';
    if (!ids.includes(settings.metricB) || settings.metricB === settings.metricA) {
      settings.metricB = firstVariant ?? 'gradient_smooth_pct';
    }
    dom.metricA.value = settings.metricA;
    dom.metricB.value = settings.metricB;
  }

  fillMetricSelects();
  dom.maxLen.value = settings.maxLen;
  dom.minGrade.value = settings.minGrade;
  dom.maxLenDiff.value = settings.maxLenDiff;
  dom.root.open = settings.open;

  function persist() {
    saveSettings({
      open: dom.root.open,
      tab: settings.tab,
      maxLen: settings.maxLen,
      minGrade: settings.minGrade,
      metricA: settings.metricA,
      metricB: settings.metricB,
      maxLenDiff: settings.maxLenDiff,
    });
  }

  // ── Ausschnitt einsammeln ─────────────────────────────────────────────
  function viewKey() {
    const b = map.getBounds();
    return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth(), map.getZoom()]
      .map((v) => v.toFixed(4)).join(',');
  }

  function captureScope() {
    const b = map.getBounds();
    const bounds = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
    const features = [];
    for (const region of regions) {
      const sourceId = `gradients-${region.id}`;
      if (!map.getSource(sourceId)) continue;
      for (const f of map.querySourceFeatures(sourceId, { sourceLayer: 'ways' })) {
        features.push({ regionId: region.id, properties: f.properties, geometry: f.geometry });
      }
    }
    scope = { bounds, zoom: map.getZoom(), ways: collectWays(features, bounds), time: new Date() };
    lastViewKey = viewKey();
  }

  // ── Darstellen ────────────────────────────────────────────────────────
  function renderScope(extra = scopeExtra) {
    scopeExtra = extra;
    if (!scope) {
      dom.scopeText.textContent = '';
      return;
    }
    const parts = [`${scope.ways.length.toLocaleString('de-DE')} Wege im ${frozen ? 'festgehaltenen ' : ''}Ausschnitt`];
    if (extra) parts.push(extra);
    if (scope.zoom < ANALYSIS_FULL_ZOOM) {
      parts.push(`unter Zoom ${ANALYSIS_FULL_ZOOM} fehlen kleinere Straßen`);
    }
    dom.scopeText.textContent = `${parts.join(' · ')}.`;
    dom.refresh.hidden = !frozen && lastViewKey === viewKey();
  }

  function itemFor(entry, index, { valueText, valueColor, sub }) {
    const li = document.createElement('li');
    li.className = 'analysis-item';
    li.dataset.key = entry.key;
    if (entry.key === activeKey) li.classList.add('is-active');

    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'analysis-item-btn';
    button.title = 'Hinzoomen und Höhenprofil zeigen';

    const rank = document.createElement('span');
    rank.className = 'analysis-rank';
    rank.textContent = String(index + 1);

    const value = document.createElement('span');
    value.className = 'analysis-value';
    value.textContent = valueText;
    value.style.background = valueColor;
    value.style.color = isDark(valueColor) ? '#ffffff' : '#1f2937';

    const main = document.createElement('span');
    main.className = 'analysis-item-main';
    const title = document.createElement('span');
    title.className = 'analysis-item-title';
    const props = entry.properties;
    title.textContent = props.name || props.ref || highwayLabel(props.highway);
    const subLine = document.createElement('span');
    subLine.className = 'analysis-item-sub';
    subLine.textContent = sub;
    main.append(title, subLine);

    button.append(rank, value, main);
    button.addEventListener('click', () => activate(index));

    const osm = document.createElement('a');
    osm.className = 'analysis-osm';
    osm.href = `${OSM_WAY_URL}${entry.osmId}`;
    osm.target = '_blank';
    osm.rel = 'noreferrer';
    osm.textContent = 'OSM';
    osm.title = `Way ${entry.osmId} auf openstreetmap.org`;

    li.append(button, osm);
    return li;
  }

  function isDark(color) {
    let rgb;
    if (color.startsWith('#')) rgb = hexToRgb(color);
    else rgb = color.match(/\d+/g).map(Number);
    const luminance = (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255;
    return luminance < 0.55;
  }

  function notesFor(entry) {
    const p = entry.properties;
    const notes = [];
    const length = readNumber(p.length_m);
    if (length !== null) notes.push(`${Math.round(length)} m`);
    const under = underpassLabel(p.underpass_kind);
    if (under) notes.push(under);
    if (entry.categories.includes('an_bruecke')) notes.push('an Brücke/Tunnel');
    if (entry.categories.includes('bauwerk')) notes.push('Brücke/Tunnel');
    const unc = readNumber(p.grade_uncert_pct);
    if (unc !== null && unc >= 1) notes.push(`± ${unc.toFixed(1)}`);
    if (entry.categories.includes('verankert')) notes.push('verankert');
    return notes;
  }

  function renderSteep() {
    const metric = appState.getState().gradientMetric;
    dom.metricHint.textContent = `Sortiert nach „${metricLabel(metric)}“, wie die Karte gefärbt ist.`;
    const maxLength = settings.maxLen === '' ? null : Number(settings.maxLen);
    const minGrade = Number(settings.minGrade);
    const result = rankSteep(scope.ways, { metric, maxLength, minGrade, category: settings.category });
    // Filter-Chips mit Anzahl; ein Klick filtert die Liste, noch einer hebt das auf
    dom.cats.replaceChildren();
    if (settings.category && !result.counts.some((c) => c.id === settings.category)) settings.category = null;
    for (const c of result.counts) {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'analysis-cat';
      chip.classList.toggle('selected', settings.category === c.id);
      chip.title = c.info;
      chip.textContent = `${c.label} `;
      const n = document.createElement('b');
      n.textContent = String(c.count);
      chip.appendChild(n);
      chip.addEventListener('click', () => {
        settings.category = settings.category === c.id ? null : c.id;
        render();
      });
      dom.cats.appendChild(chip);
    }
    currentList = result.top;
    dom.listSteep.replaceChildren(...result.top.map((entry, i) => itemFor(entry, i, {
      valueText: formatPct(entry.value),
      valueColor: colorFor(entry.value, colorStops),
      sub: notesFor(entry).join(' · '),
    })));
    if (!result.top.length) dom.listSteep.appendChild(emptyItem(result.considered
      ? `Keine Wege ab ${minGrade} % – Schwelle senken oder Ausschnitt ändern.`
      : `Keine Wege mit Wert in „${metricLabel(metric)}“ im Ausschnitt.`));
    const lengthText = maxLength === null ? '' : ` unter ${maxLength} m`;
    dom.badge.textContent = result.candidates ? String(result.candidates) : '';
    renderScope(`${result.candidates.toLocaleString('de-DE')} davon${lengthText} ab ${minGrade} %`);
  }

  function renderDiff() {
    const maxLength = settings.maxLenDiff === '' ? null : Number(settings.maxLenDiff);
    const result = rankDifferences(scope.ways, { metricA: settings.metricA, metricB: settings.metricB, maxLength });
    currentList = result.top;
    const labelA = metricLabel(settings.metricA);
    const labelB = metricLabel(settings.metricB);
    dom.diffHint.textContent = `Betrag der Differenz in Prozentpunkten; darunter beide Werte (${labelA} / ${labelB}).`;
    dom.listDiff.replaceChildren(...result.top.map((entry, i) => itemFor(entry, i, {
      valueText: `${entry.value.toFixed(1)}`,
      valueColor: colorFor(entry.value, colorStops),
      sub: [`${entry.a.toFixed(1)} / ${entry.b.toFixed(1)} %`, ...notesFor(entry)].join(' · '),
    })));
    if (!result.top.length) {
      dom.listDiff.appendChild(emptyItem(settings.metricA === settings.metricB
        ? 'Zwei verschiedene Kenngrößen wählen.'
        : 'Keine Wege mit Werten in beiden Kenngrößen im Ausschnitt.'));
    }
    dom.badge.textContent = '';
    renderScope(`${result.considered.toLocaleString('de-DE')} mit beiden Werten`);
  }

  function emptyItem(text) {
    const li = document.createElement('li');
    li.className = 'analysis-empty';
    li.textContent = text;
    return li;
  }

  function renderNav() {
    const index = currentList.findIndex((e) => e.key === activeKey);
    dom.nav.hidden = index < 0;
    if (index >= 0) {
      dom.pos.textContent = `${index + 1}/${currentList.length}`;
      dom.navTab.textContent = settings.tab === 'steil'
        ? `steilste kurze nach „${metricLabel(appState.getState().gradientMetric)}“`
        : `Abweichung ${metricLabel(settings.metricA)} / ${metricLabel(settings.metricB)}`;
      dom.prev.disabled = index === 0;
      dom.next.disabled = index === currentList.length - 1;
    }
  }

  function render() {
    for (const tab of dom.tabs) tab.classList.toggle('selected', tab.dataset.tab === settings.tab);
    for (const pane of dom.panes) pane.hidden = pane.dataset.pane !== settings.tab;
    if (!dom.root.open) return;
    if (!scope) captureScope();
    if (settings.tab === 'steil') renderSteep();
    else renderDiff();
    renderNav();
  }

  // ── Kandidaten anspringen ─────────────────────────────────────────────
  function activate(index) {
    const entry = currentList[index];
    if (!entry) return;
    activeKey = entry.key;
    frozen = true;
    for (const li of dom.root.querySelectorAll('.analysis-item')) {
      li.classList.toggle('is-active', li.dataset.key === activeKey);
    }
    renderNav();
    renderScope();
    pinWay({ regionId: entry.regionId, osmId: entry.osmId, properties: entry.properties, bbox: entry.bbox })
      .then(() => {
        document.getElementById('segment-meta')?.scrollIntoView({ block: 'start', behavior: 'smooth' });
      })
      .catch((err) => {
        // eslint-disable-next-line no-console
        console.warn('[analysis] pin failed', err);
      });
  }

  function step(delta) {
    const index = currentList.findIndex((e) => e.key === activeKey);
    if (index < 0) return;
    activate(Math.max(0, Math.min(currentList.length - 1, index + delta)));
  }

  // ── Ereignisse ────────────────────────────────────────────────────────
  dom.root.addEventListener('toggle', () => {
    // Eine festgehaltene Liste bleibt auch über Zu- und Aufklappen erhalten
    if (dom.root.open && !frozen) captureScope();
    persist();
    render();
  });

  for (const tab of dom.tabs) {
    tab.addEventListener('click', () => {
      settings.tab = tab.dataset.tab;
      persist();
      render();
    });
  }

  const onSelect = (select, key) => select.addEventListener('change', () => {
    settings[key] = select.value;
    persist();
    render();
  });
  onSelect(dom.maxLen, 'maxLen');
  onSelect(dom.minGrade, 'minGrade');
  onSelect(dom.metricA, 'metricA');
  onSelect(dom.metricB, 'metricB');
  onSelect(dom.maxLenDiff, 'maxLenDiff');

  dom.refresh.addEventListener('click', (event) => {
    event.preventDefault();
    frozen = false;
    captureScope();
    render();
  });

  for (const [button, delta] of [[dom.prev, -1], [dom.next, 1]]) {
    button.addEventListener('click', () => step(delta));
  }

  dom.listButton.addEventListener('click', () => {
    if (!dom.root.open) dom.root.open = true;
    dom.content.scrollTo({ top: 0, behavior: 'smooth' });
  });

  // Liste folgt der Karte, solange nichts angeklickt wurde. Gerechnet wird
  // erst, wenn die Kacheln da sind (idle), und nur bei geändertem Ausschnitt.
  map.on('idle', () => {
    if (!dom.root.open) return;
    const key = viewKey();
    if (frozen) {
      if (key !== lastViewKey) dom.refresh.hidden = false;
      return;
    }
    if (key === lastViewKey) return;
    captureScope();
    render();
  });

  // Kenngröße der Karte gewechselt: „Steilste“ neu sortieren
  let lastMetric = appState.getState().gradientMetric;
  appState.subscribe((state) => {
    if (state.gradientMetric !== lastMetric) {
      lastMetric = state.gradientMetric;
      if (dom.root.open && settings.tab === 'steil') render();
    }
  });

  render();
  return { refresh: render };
}
