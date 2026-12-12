#!/usr/bin/env bash
# Lädt eine Datei mit Wiederholungen herunter. Scheitert es endgültig, gibt
# es eine GitHub-Annotation mit URL und curl-Exitcode (sichtbar in der
# Run-Übersicht, ohne die Logs öffnen zu müssen).
#
#   pipeline/fetch.sh <url> <zieldatei>

set -uo pipefail

url="$1"
out="$2"
rc=0
for attempt in 1 2 3 4; do
  if curl -fsSL --connect-timeout 30 --retry 3 --retry-connrefused --retry-delay 10 -o "$out" "$url"; then
    exit 0
  fi
  rc=$?
  echo "Versuch $attempt für $url fehlgeschlagen (curl exit $rc)" >&2
  sleep $((attempt * 15))
done
echo "::error title=Download fehlgeschlagen::$url (curl exit $rc)"
exit 1
