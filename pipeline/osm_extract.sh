#!/usr/bin/env bash
# Gefilterter OSM-Extrakt einer Region (Straßen und alle Brücken), mit Vorrat:
# Liegt im Cache-Ordner ein Stand, der jünger als OSM_MAX_TAGE ist, wird nichts
# geladen. Sonst Geofabrik (danach OSM_ERSATZ, falls gesetzt); scheitert das,
# bleibt es beim älteren Stand aus dem Cache, mit Warnung.
#
#   pipeline/osm_extract.sh <region> <geofabrik-pfad> <ziel.osm.pbf>
#
# Umgebung: OSM_MAX_TAGE (7), OSM_FRISCH (true = immer neu laden),
#           OSM_ERSATZ (weitere URLs, Leerzeichen-getrennt),
#           OSM_CACHE_DIR (osm-cache), OSM_FILTER (Default unten).
# Schreibt nach $GITHUB_OUTPUT: frisch (true/false), stand (OSM-Datenstand), quelle.

set -euo pipefail

region="$1"
gf="$2"
ziel="$3"
dir="${OSM_CACHE_DIR:-osm-cache}"
max="${OSM_MAX_TAGE:-7}"
filter="${OSM_FILTER:-w/highway w/bridge w/man_made=bridge}"
pbf="$dir/$region.osm.pbf"
stamp="$dir/$region.stand"
out="${GITHUB_OUTPUT:-/dev/null}"
mkdir -p "$dir" "$(dirname "$ziel")"

# Stand-Datei: geladen=<ISO-Zeit>, osm=<Datenstand des Extrakts>, quelle=<URL>
feld() { sed -n "s/^$1=//p" "$stamp" 2>/dev/null | head -1; }

alter=""
if [ -s "$pbf" ] && [ -s "$stamp" ]; then
  geladen=$(feld geladen)
  alter=$(( ($(date -u +%s) - $(date -u -d "$geladen" +%s)) / 86400 ))
fi

frisch=false
if [ -n "$alter" ] && [ "$alter" -lt "$max" ] && [ "${OSM_FRISCH:-false}" != "true" ]; then
  echo "::notice title=OSM $region::aus dem Vorrat, OSM-Stand $(feld osm), vor $alter Tagen geladen (neu ab $max Tagen)"
else
  haupt="https://download.geofabrik.de/${gf}/${gf##*/}-latest.osm.pbf"
  # shellcheck disable=SC2086  # OSM_ERSATZ ist absichtlich eine Liste
  if url=$(pipeline/fetch_first.sh "$dir/roh.osm.pbf" "$haupt" ${OSM_ERSATZ:-}); then
    osm_stand=$(osmium fileinfo -g header.option.osmosis_replication_timestamp "$dir/roh.osm.pbf" 2>/dev/null || true)
    # shellcheck disable=SC2086  # Filterausdrücke einzeln übergeben
    osmium tags-filter "$dir/roh.osm.pbf" $filter -o "$pbf" --overwrite
    rm -f "$dir/roh.osm.pbf"
    printf 'geladen=%s\nosm=%s\nquelle=%s\n' "$(date -u +%FT%TZ)" "${osm_stand:-unbekannt}" "$url" > "$stamp"
    frisch=true
    echo "::notice title=OSM $region::neu geladen, OSM-Stand ${osm_stand:-unbekannt}"
  elif [ -n "$alter" ]; then
    echo "::warning title=OSM $region::Download fehlgeschlagen, nehme den Vorrat vom $(feld geladen) (OSM-Stand $(feld osm))"
  else
    echo "::error title=OSM $region::kein Download und kein Vorrat"
    exit 1
  fi
fi

cp "$pbf" "$ziel"
{
  echo "frisch=$frisch"
  echo "stand=$(feld osm)"
  echo "quelle=$(feld quelle)"
} >> "$out"
