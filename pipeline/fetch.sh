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
  # --speed-limit/--speed-time: hängende Verbindungen (< 20 kB/s über 60 s) abbrechen und neu versuchen
  stats=$(curl -fsSL --connect-timeout 30 --speed-limit 20000 --speed-time 60 \
      --retry 3 --retry-connrefused --retry-delay 10 \
      -w '%{size_download} %{time_total} %{speed_download}' -o "$out" "$url")
  rc=$?
  if [ "$rc" -eq 0 ]; then
    read -r size secs speed <<< "$stats"
    echo "::notice title=Download::${url##*/}: $((size / 1048576)) MB in ${secs%.*} s ($((${speed%.*} / 1048576)) MB/s)"
    exit 0
  fi
  echo "Versuch $attempt für $url fehlgeschlagen (curl exit $rc)" >&2
  sleep $((attempt * 15))
done
echo "::error title=Download fehlgeschlagen::$url (curl exit $rc)"
exit 1
