#!/usr/bin/env bash
set -euo pipefail
dist="$1"
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
rm -f "$dist/rnmca-preview.json"
bash "$here/rnmca_state.sh" load "$work"
if [ ! -f "$work/snapshot.json" ]; then
  echo '::notice::No RNMCA snapshot is available; publishing without it.'
  exit 0
fi
status=0
PYTHONPATH="$(dirname "$here")${PYTHONPATH:+:$PYTHONPATH}" \
  python3 -m scripts.check_rnmca_snapshot --file "$work/snapshot.json" --no-freshness || status=$?
if [ "$status" -eq 0 ]; then
  cp "$work/snapshot.json" "$dist/rnmca-preview.json"
elif [ "$status" -eq 3 ]; then
  echo '::warning::The RNMCA snapshot is invalid; publishing without it.'
else
  exit "$status"
fi
