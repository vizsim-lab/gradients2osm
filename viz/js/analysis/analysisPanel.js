// Analyse-Modus: Listen zum Durchklicken, um systematische Fehler zu finden.
//
// - „Steilste kurze“: kurze Wege mit hoher Steigung in der Kenngröße, nach der
//   die Karte gerade gefärbt ist, mit Fehlerbildern (unter Brücke, an Brücke,
//   unsicher …) als Filter.
// - „Größte Abweichung“: wo zwei Kenngrößen am weitesten auseinanderliegen.
// - „OSM-Prüfung“: Kreuzungen ohne Knoten, Höhensprünge an Knoten, zu steile
//   Brücken/Tunnel (aus der Analyse-Datei der Pipeline).
//
// Bereich: der Kartenausschnitt (geladene Kacheln) oder die ganze Region (die
// Analyse-Datei <name>.analyse.json neben den Kacheln, falls vorhanden). Im
// Ausschnitt folgt die Liste der Karte, bis ein Eintrag angeklickt wird; dann
// bleibt sie stehen, damit man mit ‹ › durchgehen kann, und ↻ holt den
// aktuellen Ausschnitt.

import { GRADIENT_METRICS } from '../state/appState.js';
import { highwayLabel, underpassLabel } from '../state/labels.js';
import {
  ANALYSIS_FULL_ZOOM,
  CHECKS,
  analysisUrlFor,
  checkEntries,
  collectWays,
  inBounds,
  rankDifferences,
  rankSteep,
  readNumber,
  waysFromAnalysis,
} from './analysisData.js';

const STORAGE_KEY = 'gradients2osm.analysis';
const OSM = 'https://www.openstreetmap.org';
const CHECK_LIST_MAX = 30;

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
      return `rgb(${a.map((x, k) => Math.round(x + (b[k] - x) * t)).join(',')})`;
    }
  }
  return stops[stops.length - 1][1];
}

function isDark(color) {
  const rgb = color.startsWith('#') ? hexToRgb(color) : color.match(/\d+/g).map(Number);
  return (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255 < 0.55;
}

function metricLabel(id) {
  return GRADIENT_METRICS.find((m) => m.id === id)?.label ?? id;
}

function formatPct(value) {
  return value === null ? '–' : `${value.toFixed(1)} %`;
}

export function setupAnalysisPanel({ map, appState, regions, regionUrls, colorStops, pinWay }) {
  const $ = (id) => document.getElementById(id);
  const dom = {
    root: $('analysis-panel'),
    badge: $('analysis-badge'),
    nav: $('analysis-nav'),
    prev: $('analysis-prev'),
    next: $('analysis-next'),
    pos: $('analysis-pos'),
    navTab: $('analysis-nav-tab'),
    listButton: $('analysis-list-btn'),
    content: $('routing-panel-content'),
    tabs: Array.from(document.querySelectorAll('.analysis-tab')),
    panes: Array.from(document.querySelectorAll('.analysis-pane')),
    scopeButtons: Array.from(document.querySelectorAll('.analysis-scope-btn')),
    scopeText: $('analysis-scope-text'),
    refresh: $('analysis-refresh'),
    maxLen: $('analysis-maxlen'),
    minGrade: $('analysis-mingrade'),
    metricHint: $('analysis-metric-hint'),
    cats: $('analysis-cats'),
    listSteep: $('analysis-list-steil'),
    metricA: $('analysis-metric-a'),
    metricB: $('analysis-metric-b'),
    maxLenDiff: $('analysis-maxlen-diff'),
    listDiff: $('analysis-list-abweichung'),
    diffHint: $('analysis-diff-hint'),
    checkSelect: $('analysis-check'),
    checkHint: $('analysis-check-hint'),
    listChecks: $('analysis-list-osm'),
  };
  if (!dom.root) return null;

  const saved = loadSettings();
  const settings = {
    tab: ['steil', 'abweichung', 'osm'].includes(saved.tab) ? saved.tab : 'steil',
    scope: saved.scope === 'region' ? 'region' : 'ausschnitt',
    maxLen: saved.maxLen ?? '60',
    minGrade: saved.minGrade ?? '6',
    category: null,
    metricA: saved.metricA ?? null,
    metricB: saved.metricB ?? null,
    maxLenDiff: saved.maxLenDiff ?? '',
    check: CHECKS.some((c) => c.id === saved.check) ? saved.check : 'kreuzungen',
  };

  // Bereich, auf den sich die Listen beziehen, samt eingesammelten Wegen
  let scope = null;
  let frozen = false;
  let lastViewKey = '';
  let currentList = [];
  let activeKey = null;
  let scopeExtra = '';

  // Analyse-Dateien der Regionen: erst prüfen, ob es sie gibt, laden erst bei Bedarf
  const region = { probe: null, available: [], docs: null, loading: null };

  function probeRegionFiles() {
    if (!region.probe) {
      region.probe = Promise.all(Object.entries(regionUrls ?? {}).map(async ([regionId, url]) => {
        try {
          const response = await fetch(analysisUrlFor(url), { method: 'HEAD' });
          return response.ok ? regionId : null;
        } catch {
          return null;
        }
      })).then((ids) => {
        region.available = ids.filter(Boolean);
        syncScopeButtons();
      });
    }
    return region.probe;
  }

  function loadRegionDocs() {
    if (region.docs) return Promise.resolve(region.docs);
    if (!region.loading) {
      region.loading = Promise.all(region.available.map(async (regionId) => {
        try {
          const response = await fetch(analysisUrlFor(regionUrls[regionId]));
          return response.ok ? [regionId, await response.json()] : null;
        } catch {
          return null;
        }
      })).then((entries) => {
        region.docs = new Map(entries.filter(Boolean));
        return region.docs;
      });
    }
    return region.loading;
  }

  // ── Auswahlfelder ─────────────────────────────────────────────────────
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

  function fillCheckSelect() {
    dom.checkSelect.replaceChildren();
    for (const c of CHECKS) {
      const option = document.createElement('option');
      option.value = c.id;
      option.textContent = c.label;
      dom.checkSelect.appendChild(option);
    }
    dom.checkSelect.value = settings.check;
  }

  fillMetricSelects();
  fillCheckSelect();
  dom.maxLen.value = settings.maxLen;
  dom.minGrade.value = settings.minGrade;
  dom.maxLenDiff.value = settings.maxLenDiff;

  function persist() {
    saveSettings({
      open: dom.root.open,
      tab: settings.tab,
      scope: settings.scope,
      maxLen: settings.maxLen,
      minGrade: settings.minGrade,
      metricA: settings.metricA,
      metricB: settings.metricB,
      maxLenDiff: settings.maxLenDiff,
      check: settings.check,
    });
  }

  function syncScopeButtons() {
    const probed = region.probe !== null;
    const regionOk = region.available.length > 0;
    for (const button of dom.scopeButtons) {
      const isRegion = button.dataset.scope === 'region';
      button.classList.toggle('selected', button.dataset.scope === settings.scope);
      button.disabled = isRegion && probed && !regionOk;
      button.title = isRegion && probed && !regionOk
        ? 'Für diese Kacheln gibt es keine Analyse-Datei (analysis_export.py)'
        : '';
    }
  }

  // ── Bereich einsammeln ────────────────────────────────────────────────
  function viewKey() {
    const b = map.getBounds();
    return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth(), map.getZoom()]
      .map((v) => v.toFixed(4)).join(',');
  }

  function viewBounds() {
    const b = map.getBounds();
    return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
  }

  function captureView() {
    const bounds = viewBounds();
    const features = [];
    for (const r of regions) {
      const sourceId = `gradients-${r.id}`;
      if (!map.getSource(sourceId)) continue;
      for (const f of map.querySourceFeatures(sourceId, { sourceLayer: 'ways' })) {
        features.push({ regionId: r.id, properties: f.properties, geometry: f.geometry });
      }
    }
    scope = { kind: 'ausschnitt', bounds, zoom: map.getZoom(), ways: collectWays(features, bounds) };
    lastViewKey = viewKey();
  }

  function captureRegion(docs) {
    const ways = [];
    for (const [regionId, doc] of docs) ways.push(...waysFromAnalysis(doc, regionId));
    scope = { kind: 'region', bounds: null, zoom: null, ways, docs };
  }

  // ── Darstellen ────────────────────────────────────────────────────────
  function renderScope(extra = scopeExtra) {
    scopeExtra = extra;
    if (!scope) {
      dom.scopeText.textContent = '';
      dom.refresh.hidden = true;
      return;
    }
    const parts = [];
    if (scope.kind === 'region') {
      parts.push(settings.tab === 'osm'
        ? 'Ganze Region'
        : `Ganze Region: ${scope.ways.length.toLocaleString('de-DE')} vorausgewählte Wege`);
    } else {
      parts.push(settings.tab === 'osm'
        ? `${frozen ? 'Festgehaltener ' : ''}Ausschnitt`
        : `${scope.ways.length.toLocaleString('de-DE')} Wege im ${frozen ? 'festgehaltenen ' : ''}Ausschnitt`);
    }
    if (extra) parts.push(extra);
    if (scope.kind === 'ausschnitt' && scope.zoom < ANALYSIS_FULL_ZOOM && settings.tab !== 'osm') {
      parts.push(`unter Zoom ${ANALYSIS_FULL_ZOOM} fehlen kleinere Straßen`);
    }
    dom.scopeText.textContent = `${parts.join(' · ')}.`;
    dom.refresh.hidden = scope.kind === 'region' || (!frozen && lastViewKey === viewKey());
  }

  function itemFor(entry, index, { valueText, valueColor, title, sub, link }) {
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
    const titleEl = document.createElement('span');
    titleEl.className = 'analysis-item-title';
    const props = entry.properties ?? {};
    titleEl.textContent = title ?? (props.name || props.ref || highwayLabel(props.highway));
    const subLine = document.createElement('span');
    subLine.className = 'analysis-item-sub';
    subLine.textContent = sub;
    main.append(titleEl, subLine);

    button.append(rank, value, main);
    button.addEventListener('click', () => activate(index));

    const osm = document.createElement('a');
    osm.className = 'analysis-osm';
    osm.href = link?.href ?? `${OSM}/way/${entry.osmId}`;
    osm.target = '_blank';
    osm.rel = 'noreferrer';
    osm.textContent = 'OSM';
    osm.title = link?.title ?? `Way ${entry.osmId} auf openstreetmap.org`;

    li.append(button, osm);
    return li;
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

  function emptyItem(text) {
    const li = document.createElement('li');
    li.className = 'analysis-empty';
    li.textContent = text;
    return li;
  }

  // Ganze Region: welche Wege hat die Pipeline vorausgewählt?
  function regionPoolHint(maxLength, minGrade) {
    if (scope.kind !== 'region') return '';
    const pool = scope.docs?.values().next().value?.auswahl;
    if (!pool) return '';
    const shortOk = maxLength !== null && maxLength <= pool.steil_kuerzer_als_m;
    const gradeOk = minGrade >= pool.steil_ab_pct;
    return shortOk && gradeOk ? ''
      : ` Für die ganze Region sind nur Wege unter ${pool.steil_kuerzer_als_m} m ab ${pool.steil_ab_pct} % `
        + `oder mit ≥ ${pool.abweichung_ab_pp} pp Abweichung vorausgewählt – die Liste kann unvollständig sein.`;
  }

  function renderSteep() {
    const metric = appState.getState().gradientMetric;
    const maxLength = settings.maxLen === '' ? null : Number(settings.maxLen);
    const minGrade = Number(settings.minGrade);
    dom.metricHint.textContent = `Sortiert nach „${metricLabel(metric)}“, wie die Karte gefärbt ist.`
      + regionPoolHint(maxLength, minGrade);
    const result = rankSteep(scope.ways, { metric, maxLength, minGrade, category: settings.category });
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
    if (!result.top.length) {
      dom.listSteep.appendChild(emptyItem(result.considered
        ? `Keine Wege ab ${minGrade} % – Schwelle senken oder Bereich ändern.`
        : `Keine Wege mit Wert in „${metricLabel(metric)}“.`));
    }
    const lengthText = maxLength === null ? '' : ` unter ${maxLength} m`;
    dom.badge.textContent = result.candidates ? String(result.candidates) : '';
    renderScope(`${result.candidates.toLocaleString('de-DE')} davon${lengthText} ab ${minGrade} %`);
  }

  function renderDiff() {
    const maxLength = settings.maxLenDiff === '' ? null : Number(settings.maxLenDiff);
    const result = rankDifferences(scope.ways, { metricA: settings.metricA, metricB: settings.metricB, maxLength });
    currentList = result.top;
    dom.diffHint.textContent = `Betrag der Differenz in Prozentpunkten; darunter beide Werte `
      + `(${metricLabel(settings.metricA)} / ${metricLabel(settings.metricB)}).`
      + (scope.kind === 'region' ? ' Ganze Region: nur vorausgewählte Wege.' : '');
    dom.listDiff.replaceChildren(...result.top.map((entry, i) => itemFor(entry, i, {
      valueText: `${entry.value.toFixed(1)}`,
      valueColor: colorFor(entry.value, colorStops),
      sub: [`${entry.a.toFixed(1)} / ${entry.b.toFixed(1)} %`, ...notesFor(entry)].join(' · '),
    })));
    if (!result.top.length) {
      dom.listDiff.appendChild(emptyItem(settings.metricA === settings.metricB
        ? 'Zwei verschiedene Kenngrößen wählen.'
        : 'Keine Wege mit Werten in beiden Kenngrößen.'));
    }
    dom.badge.textContent = '';
    renderScope(`${result.considered.toLocaleString('de-DE')} mit beiden Werten`);
  }

  function checkItem(entry, index) {
    if (settings.check === 'kreuzungen') {
      return itemFor(entry, index, {
        valueText: '×',
        valueColor: '#fdba74',
        title: `${highwayLabel(entry.hwA)} × ${highwayLabel(entry.hwB)}`,
        sub: `${entry.layer === entry.layerB
          ? `kein gemeinsamer Knoten · layer ${entry.layer}`
          : `layer ${entry.layer} / ${entry.layerB} ohne Brücke/Tunnel`} · Ways ${entry.osmId}, ${entry.other}`,
        link: {
          href: `${OSM}/?mlat=${entry.lat}&mlon=${entry.lon}#map=19/${entry.lat}/${entry.lon}`,
          title: 'Stelle auf openstreetmap.org',
        },
      });
    }
    if (settings.check === 'hoehenspruenge') {
      return itemFor(entry, index, {
        valueText: `${entry.value.toFixed(1)} m`,
        valueColor: colorFor(Math.min(20, entry.value * 4), colorStops),
        title: `${highwayLabel(entry.hwA)} / ${highwayLabel(entry.hwB)}`,
        sub: `${entry.ways} Wege am Knoten · tiefer ${entry.osmId}, höher ${entry.other}`,
        link: { href: `${OSM}/node/${entry.node}`, title: `Knoten ${entry.node} auf openstreetmap.org` },
      });
    }
    if (settings.check === 'zu_steil_fuer_klasse') {
      const between = entry.between == null ? 'Nachbarn ohne Höhe' : `Nachbarn ${formatPct(entry.between)}`;
      return itemFor(entry, index, {
        valueText: formatPct(entry.value),
        valueColor: colorFor(entry.value, colorStops),
        title: `${highwayLabel(entry.hwA)}${entry.hwA?.endsWith('_link') ? ' (Rampe)' : ''}`,
        sub: `${Math.round(entry.length)} m · Grenze ${formatPct(entry.limit)} · ${between}`,
      });
    }
    const sign = entry.net > 0 ? '+' : '';
    return itemFor(entry, index, {
      valueText: formatPct(entry.value),
      valueColor: colorFor(entry.value, colorStops),
      title: `${highwayLabel(entry.hwA)} (Brücke/Tunnel)`,
      sub: `${Math.round(entry.length)} m · ohne Wert, Interpolation ${sign}${entry.net.toFixed(1)} %`,
    });
  }

  function renderChecks(docs) {
    const check = CHECKS.find((c) => c.id === settings.check);
    dom.checkHint.textContent = check?.info ?? '';
    const withChecks = docs ? [...docs].filter(([, doc]) => doc?.pruefung) : [];
    if (!withChecks.length) {
      currentList = [];
      dom.listChecks.replaceChildren(emptyItem(
        'Für diese Kacheln gibt es keine OSM-Prüfung. Sie entsteht mit „Steigungen rechnen“ '
        + '(way_gradients.py --diagnose-json, dann analysis_export.py).',
      ));
      dom.badge.textContent = '';
      renderScope('');
      return;
    }
    const bounds = scope.kind === 'ausschnitt' ? scope.bounds : null;
    let all = [];
    for (const [regionId, doc] of withChecks) all.push(...checkEntries(doc, regionId, settings.check));
    all = all.filter((e) => inBounds(e, bounds));
    if (settings.check !== 'kreuzungen') all.sort((a, b) => b.value - a.value);
    currentList = all.slice(0, CHECK_LIST_MAX);
    dom.listChecks.replaceChildren(...currentList.map((entry, i) => checkItem(entry, i)));
    if (!currentList.length) dom.listChecks.appendChild(emptyItem('Nichts gefunden.'));
    dom.badge.textContent = all.length ? String(all.length) : '';
    const more = all.length > CHECK_LIST_MAX ? `, die ersten ${CHECK_LIST_MAX} gezeigt` : '';
    renderScope(`${all.length.toLocaleString('de-DE')} ${check.label}${more}`);
  }

  function renderNav() {
    const index = currentList.findIndex((e) => e.key === activeKey);
    dom.nav.hidden = index < 0;
    if (index < 0) return;
    dom.pos.textContent = `${index + 1}/${currentList.length}`;
    if (settings.tab === 'steil') {
      dom.navTab.textContent = `steilste kurze nach „${metricLabel(appState.getState().gradientMetric)}“`;
    } else if (settings.tab === 'abweichung') {
      dom.navTab.textContent = `Abweichung ${metricLabel(settings.metricA)} / ${metricLabel(settings.metricB)}`;
    } else {
      dom.navTab.textContent = CHECKS.find((c) => c.id === settings.check)?.label ?? '';
    }
    dom.prev.disabled = index === 0;
    dom.next.disabled = index === currentList.length - 1;
  }

  let renderToken = 0;

  async function render() {
    const token = ++renderToken;
    for (const tab of dom.tabs) tab.classList.toggle('selected', tab.dataset.tab === settings.tab);
    for (const pane of dom.panes) pane.hidden = pane.dataset.pane !== settings.tab;
    syncScopeButtons();
    if (!dom.root.open) return;

    // Analyse-Datei: für die ganze Region und für die OSM-Prüfung
    await probeRegionFiles();
    if (token !== renderToken) return;
    if (!region.available.length && settings.scope === 'region') settings.scope = 'ausschnitt';
    syncScopeButtons();
    let docs = null;
    if ((settings.scope === 'region' || settings.tab === 'osm') && region.available.length) {
      if (!region.docs) dom.scopeText.textContent = 'Analyse-Datei wird geladen …';
      docs = await loadRegionDocs();
      if (token !== renderToken) return; // inzwischen neu angestoßen
    }
    if (settings.scope === 'region' && docs?.size) {
      if (scope?.kind !== 'region') captureRegion(docs);
    } else if (!scope || scope.kind !== 'ausschnitt') {
      frozen = false;
      captureView();
    }

    if (settings.tab === 'steil') renderSteep();
    else if (settings.tab === 'abweichung') renderDiff();
    else renderChecks(docs);
    renderNav();
  }

  // ── Kandidaten anspringen ─────────────────────────────────────────────
  function activate(index) {
    const entry = currentList[index];
    if (!entry) return;
    activeKey = entry.key;
    if (scope?.kind === 'ausschnitt') frozen = true;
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
    if (dom.root.open && !frozen && settings.scope === 'ausschnitt') scope = null;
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

  for (const button of dom.scopeButtons) {
    button.addEventListener('click', () => {
      if (button.disabled || settings.scope === button.dataset.scope) return;
      settings.scope = button.dataset.scope;
      scope = null;
      frozen = false;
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
  onSelect(dom.checkSelect, 'check');

  dom.refresh.addEventListener('click', (event) => {
    event.preventDefault();
    frozen = false;
    scope = null;
    render();
  });

  for (const [button, delta] of [[dom.prev, -1], [dom.next, 1]]) {
    button.addEventListener('click', () => step(delta));
  }

  dom.listButton.addEventListener('click', () => {
    if (!dom.root.open) dom.root.open = true;
    dom.content.scrollTo({ top: 0, behavior: 'smooth' });
  });

  // Im Ausschnitt folgt die Liste der Karte, solange nichts angeklickt wurde.
  // Gerechnet wird erst, wenn die Kacheln da sind (idle), und nur bei geändertem Ausschnitt.
  map.on('idle', () => {
    if (!dom.root.open || settings.scope !== 'ausschnitt') return;
    const key = viewKey();
    if (frozen) {
      if (key !== lastViewKey) dom.refresh.hidden = false;
      return;
    }
    if (key === lastViewKey) return;
    scope = null;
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

  // Zuletzt offen? Dann so starten (löst 'toggle' aus und rendert)
  if (saved.open) dom.root.open = true;
  else render();
  return { refresh: render };
}
