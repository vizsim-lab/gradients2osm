#!/usr/bin/env bash
# Lädt eine Datei mit Wiederholungen herunter. Scheitert es endgültig, gibt
# es eine GitHub-Annotation mit URL und curl-Exitcode (sichtbar in der
# Run-Übersicht, ohne die Logs öffnen zu müssen).
#
#   pipeline/fetch.sh <url> <zieldatei>
#
# FETCH_ATTEMPTS (Default 4): Versuche; FETCH_ON_FAIL=warning meldet ein
# endgültiges Scheitern nur als Warnung (wenn es noch eine Ersatzquelle gibt).

set -uo pipefail

url="$1"
out="$2"
rc=0
attempts="${FETCH_ATTEMPTS:-4}"
for attempt in $(seq 1 "$attempts"); do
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
  [ "$attempt" -lt "$attempts" ] && sleep $((attempt * 15))
done
echo "::${FETCH_ON_FAIL:-error} title=Download fehlgeschlagen::$url (curl exit $rc)"
exit 1
