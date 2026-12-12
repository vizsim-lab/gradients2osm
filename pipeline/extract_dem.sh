#!/usr/bin/env bash
# Zieht die Mapterhorn-Archive, die ein PBF in einer Zoomstufe abdecken, per
# `pmtiles extract` in einen Ordner (Mapterhorn-Layout, 6-x-y.pmtiles).
# Jedes Archiv hat ein Zeitlimit und bis zu drei Versuche, damit ein
# hängender Download nicht den ganzen Job blockiert.
#
#   DEM_BASE=https://download.mapterhorn.com/ pipeline/extract_dem.sh <pbf> <zoom> <zielordner>

set -uo pipefail

pbf="$1"
zoom="$2"
out="$3"
base="${DEM_BASE:-https://download.mapterhorn.com/}"
limit="${DEM_EXTRACT_TIMEOUT:-25m}"

mkdir -p "$out"
if ! list=$(uv run python pipeline/mapterhorn_archives.py --pbf "$pbf" --zoom "$zoom"); then
  echo "::error title=Höhendaten::Archivliste für $pbf nicht ermittelbar"
  exit 1
fi
bbox=$(head -n 1 <<< "$list")
start=$SECONDS
missing=0
for a in $(tail -n +2 <<< "$list"); do
  ok=0
  for attempt in 1 2 3; do
    if timeout "$limit" pmtiles extract "${base}${a}" "$out/$a" --bbox="$bbox" --minzoom="$zoom" --maxzoom="$zoom"; then
      ok=1
      break
    else
      rc=$?
    fi
    echo "Versuch $attempt für $a fehlgeschlagen (exit $rc, 124 = Zeitlimit)" >&2
    rm -f "$out/$a"
    sleep $((attempt * 20))
  done
  if [ "$ok" -eq 0 ]; then
    missing=$((missing + 1))
    echo "::warning title=Höhendaten::$a nicht geladen – Ways dort bleiben ohne Wert"
  fi
done
echo "::notice title=Höhendaten z$zoom::$(du -sh "$out" | cut -f1) in $((SECONDS - start)) s, $missing Archiv(e) fehlen"
