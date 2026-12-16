#!/usr/bin/env bash
set -euo pipefail
phase="$1"
here="$(cd "$(dirname "$0")" && pwd)"
directory="${RNMCA_STATE_DIR:-${RUNNER_TEMP:?Set RNMCA_STATE_DIR or RUNNER_TEMP.}/rnmca}"
catalog="${RNMCA_CATALOG_DIR:-data/rnmca/catalog}"
reservation="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
worker=(
  python3 -m scripts.refresh_rnmca_snapshot
  --catalog-dir "$catalog" --manifest "$catalog/manifest.json"
  --state "$directory/state.json" --output "$directory/snapshot.json"
  --additions "$directory/catalog-additions.json"
)

report() {
  echo "$1=$2" >> "$GITHUB_OUTPUT"
}

field() {
  python3 -c 'import json, sys; print(json.load(sys.stdin).get(sys.argv[1], ""))' "$1"
}

prepare() {
  local result action
  bash "$here/rnmca_state.sh" load "$directory"
  case "${OPERATION:-collect}" in
    initialize)
      if [ -f "$directory/.head" ]; then
        echo '::error::The RNMCA state branch already exists.'
        exit 1
      fi
      "${worker[@]}" --initialize-last-attempt "${LAST_ATTEMPT:?Set the last authenticated request time.}"
      bash "$here/rnmca_state.sh" push "$directory" 'state: initialize the RNMCA collector'
      report action initialized
      ;;
    resume)
      "${worker[@]}" --resume
      bash "$here/rnmca_state.sh" push "$directory" 'state: resume the RNMCA collector'
      report action resumed
      ;;
    collect)
      if [ ! -f "$directory/state.json" ]; then
        echo '::notice::The RNMCA collector is not initialized.'
        report action uninitialized
        return 0
      fi
      if [ "${HAS_CREDENTIALS:-false}" != true ]; then
        echo '::error::RNMCA credentials are missing; no attempt was reserved.'
        exit 1
      fi
      result="$("${worker[@]}" --reserve "$reservation")"
      action="$(field action <<< "$result")"
      echo "$result"
      if [ "$(field reduced <<< "$result")" = True ]; then
        echo '::warning::RNMCA limited the request rate; collecting every six hours until an explicit resume.'
      fi
      case "$action" in
        reserved)
          bash "$here/rnmca_state.sh" push "$directory" "state: reserve RNMCA attempt $reservation"
          ;;
        pause-entered)
          bash "$here/rnmca_state.sh" push "$directory" 'state: pause after an unresolved RNMCA reservation'
          report action "$action"
          echo '::error::An earlier RNMCA reservation has no recorded result; the collector is paused.'
          exit 1
          ;;
        paused)
          echo '::warning::The RNMCA collector is paused; resume it explicitly.'
          ;;
        skipped) ;;
        *)
          echo "::error::Unexpected RNMCA collector action: $action"
          exit 1
          ;;
      esac
      report action "$action"
      ;;
    *)
      echo "::error::Unknown operation: ${OPERATION}"
      exit 1
      ;;
  esac
}

finish() {
  local status
  bash "$here/rnmca_state.sh" push "$directory" "state: record RNMCA attempt $reservation" 3
  status="$(field status < "$directory/state.json")"
  if [ "$status" = succeeded ] && [ "$(field kind < "$directory/state.json")" = catalog ]; then
    echo '::notice::The RNMCA catalog gained stations; see catalogRefresh in state.json.'
    return 0
  fi
  if [ "$status" = succeeded ]; then
    if [ -n "$(field drift < "$directory/state.json")" ]; then
      echo '::warning::RNMCA returned a station inventory that differs from the catalog; see drift in state.json.'
    fi
    report updated true
    return 0
  fi
  echo "::error::RNMCA attempt $reservation ended as $status."
  exit 1
}

case "$phase" in
  prepare) prepare ;;
  call) "${worker[@]}" --complete "$reservation" || true ;;
  finish) finish ;;
  *) echo "Unknown phase: $phase" >&2; exit 2 ;;
esac
