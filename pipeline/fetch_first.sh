#!/usr/bin/env bash
# Lädt die erste erreichbare von mehreren Quellen (z. B. Geofabrik, dann ein
# Spiegel) und schreibt die genutzte URL nach stdout.
#
#   pipeline/fetch_first.sh <zieldatei> <url1> [<url2> …]

set -uo pipefail

out="$1"
shift
for url in "$@"; do
  if FETCH_ATTEMPTS="${FETCH_ATTEMPTS:-2}" FETCH_ON_FAIL=warning pipeline/fetch.sh "$url" "$out.part" >&2; then
    mv "$out.part" "$out"
    echo "$url"
    exit 0
  fi
done
rm -f "$out.part"
# Nur eine Warnung: Ob das ein Fehler ist (oder es einen Vorrat gibt), entscheidet der Aufrufer
echo "::warning title=Download fehlgeschlagen::keine der Quellen erreichbar: $*" >&2
exit 1
