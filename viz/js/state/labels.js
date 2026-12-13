// Deutsche Bezeichnungen, die Profil-Panel und Analyse gemeinsam nutzen.

// underpass_kind aus way_gradients.py (Brücke über dem Way)
export const UNDERPASS_LABELS = {
  Bahn: 'Bahnbrücke',
  'Straße': 'Straßenbrücke',
  Weg: 'Fuß-/Radwegbrücke',
  sonstige: 'Brücke',
};

export const HIGHWAY_LABELS = {
  motorway: 'Autobahn',
  trunk: 'Schnellstraße',
  primary: 'Hauptstraße',
  secondary: 'Verbindungsstraße',
  tertiary: 'Verbindungsstraße',
  residential: 'Wohnstraße',
  service: 'Erschließungsstraße',
  living_street: 'Spielstraße',
  unclassified: 'Sonstige Straße',
  pedestrian: 'Fußgängerzone',
  footway: 'Fußweg',
  cycleway: 'Radweg',
  path: 'Pfad',
  track: 'Wirtschaftsweg',
  steps: 'Treppe',
};

export function highwayLabel(highway) {
  if (!highway) return 'Weg';
  const base = String(highway).replace(/_link$/, '');
  return HIGHWAY_LABELS[base] ?? String(highway);
}

export function underpassLabel(kind) {
  return kind ? `unter ${UNDERPASS_LABELS[kind] ?? 'Brücke'}` : null;
}
