#!/usr/bin/env bash
# Baut aus einer GeoParquet- oder FlatGeobuf-Datei von way_gradients.py ein
# PMTiles-Archiv mit MapLibre Tiles (MLT) – in einem Schritt mit manby
# (Rust-Nachbau von tippecanoe, gleiche Optionen, schreibt MLT direkt).
#
# Usage:
#   ./build_pmtiles.sh ../../output/berlin_gradients.parquet
#   ./build_pmtiles.sh ../../output/berlin_gradients.parquet berlin_v03
#
# Ausgabe: viz/data/<name>.mlt.pmtiles (bzw. <name>.pmtiles mit TILE_FORMAT=mvt)
#
# Umgebungsvariablen:
#   TILE_FORMAT   mlt (Default) oder mvt
#   OUT_DIR       Zielordner (Default: viz/data)
#
# Voraussetzung: uv. manby ist Projekt-Abhängigkeit und läuft über `uv run`.

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "usage: $0 <input.parquet|input.fgb> [name]" >&2
  exit 1
fi

INPUT="$1"
if [[ ! -f "$INPUT" ]]; then
  echo "input not found: $INPUT" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
OUT_DIR="${OUT_DIR:-$REPO_ROOT/viz/data}"
mkdir -p "$OUT_DIR"

FORMAT="${TILE_FORMAT:-mlt}"
case "$FORMAT" in
  mlt) SUFFIX=".mlt.pmtiles" ;;
  mvt) SUFFIX=".pmtiles" ;;
  *) echo "TILE_FORMAT muss mlt oder mvt sein" >&2; exit 1 ;;
esac

BASENAME="${2:-$(basename "${INPUT%.*}")}"
PMTILES="$OUT_DIR/$BASENAME$SUFFIX"

# Glättungs-Varianten (way_gradients.py --varianten): nur die mittlere Steigung
# kommt in die Kacheln, Netto/Max/Auf/Ab bleiben im GeoParquet. Ebenso nur im
# GeoParquet: die Diagnose-Spalten rohprofil und underpass_m (die Brückenart
# underpass_kind kommt in die Kacheln).
EXTRA_X=()
if [[ "$INPUT" == *.parquet ]]; then
  while IFS= read -r col; do
    [[ -n "$col" ]] && EXTRA_X+=(-x "$col")
  done < <(uv run --project "$REPO_ROOT" python - "$INPUT" <<'PY'
import re, sys
import pyarrow.parquet as pq
for name in pq.read_schema(sys.argv[1]).names:
    if re.fullmatch(r"(netz|trend|valhalla|roh)\w*_(net_pct|max_pct|gain_m|loss_m)", name) \
            or name in ("rohprofil", "underpass_m"):
        print(name)
PY
  )
fi

echo ">> manby ($FORMAT) -> $PMTILES"
# Dichte pro Zoom steuert allein der highway-Filter in -j:
#   z6-7   : motorway, trunk, primary
#   z8-10  : + secondary, tertiary
#   z11-12 : + residential, unclassified, living_street, pedestrian, cycleway
#   z13    : alles außer den ausgeschlossenen Klassen (max-zoom, wird überzoomt)
# -x tags_json: der Freitext-Tag-Blob bleibt draußen; ebenso die Diagnose-
#   Spalte uncert_lateral_pct (steckt in grade_uncert_pct).
# --coalesce-densest-as-needed absichtlich NICHT: würde Ways zusammenlegen und
#   die Hover-Identität pro Way zerstören.
# -T: einheitliche Typen je Spalte (osm_id als String, weil die Viz so filtert).
uv run --project "$REPO_ROOT" manby \
  -o "$PMTILES" \
  --force \
  --tile-format="$FORMAT" \
  --layer=ways \
  --minimum-zoom=6 \
  --maximum-zoom=13 \
  --base-zoom=12 \
  --no-tile-size-limit \
  --no-feature-limit \
  --single-precision \
  -q \
  -x tags_json \
  -x uncert_lateral_pct \
  "${EXTRA_X[@]}" \
  -T length_m:float \
  -T elevation_gain_m:float -T elevation_loss_m:float \
  -T gradient_abs_avg_pct:float -T gradient_endpoint_pct:float -T gradient_smooth_pct:float \
  -T slope_1_bwd_pct:float -T slope_1_fwd_pct:float \
  -T slope_2_bwd_pct:float -T slope_2_fwd_pct:float \
  -T slope_3_bwd_pct:float -T slope_3_fwd_pct:float \
  -T slope_4_bwd_pct:float -T slope_4_fwd_pct:float \
  -T gradient_wh_pct:float -T grade_wh_net_pct:float -T max_grade_wh_pct:float \
  -T elevation_gain_wh_m:float -T elevation_loss_wh_m:float -T noise_rms_m:float \
  -T grade_uncert_pct:float \
  -T osm_id:string \
  -T n_samples:int \
  -T is_implausible_grad:bool -T is_bridge_or_tunnel:bool -T is_bridge_adjacent:bool -T is_anchored:bool \
  -j '{"ways":["all",["!in","highway","service","footway","path","steps","bridleway","corridor","construction","proposed"],["any",[">=","$zoom",13],["all",[">=","$zoom",11],["in","highway","motorway","trunk","primary","secondary","tertiary","residential","unclassified","living_street","pedestrian","cycleway"]],["all",[">=","$zoom",8],["in","highway","motorway","trunk","primary","secondary","tertiary"]],["in","highway","motorway","trunk","primary"]]]}' \
  "$INPUT"

echo ">> done: $PMTILES"
uv run --project "$REPO_ROOT" manby stats "$PMTILES" | head -n 1
