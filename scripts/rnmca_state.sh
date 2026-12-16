#!/usr/bin/env bash
set -euo pipefail
command="$1"
directory="$2"
branch=rnmca-state
remote="${RNMCA_STATE_REMOTE:-origin}"
pause="${RNMCA_RETRY_SECONDS:-5}"

remote_head() {
  local attempt status line
  for attempt in 1 2 3; do
    status=0
    line="$(git ls-remote --exit-code "$remote" "refs/heads/$branch")" || status=$?
    if [ "$status" -eq 0 ]; then
      printf '%s\n' "${line%%[[:space:]]*}"
      return 0
    fi
    if [ "$status" -eq 2 ]; then
      return 0
    fi
    if [ "$attempt" -lt 3 ]; then
      sleep "$((attempt * pause))"
    fi
  done
  echo "Cannot read $branch from $remote." >&2
  return 1
}

load() {
  local head attempt file
  head="$(remote_head)"
  mkdir -p "$directory"
  rm -f "$directory/state.json" "$directory/snapshot.json" "$directory/catalog-additions.json" "$directory/.head"
  if [ -z "$head" ]; then
    return 0
  fi
  for attempt in 1 2 3; do
    if git fetch --quiet --no-tags --depth=1 "$remote" "refs/heads/$branch"; then
      break
    fi
    if [ "$attempt" -eq 3 ]; then
      echo "Cannot fetch $branch from $remote." >&2
      return 1
    fi
    sleep "$((attempt * pause))"
  done
  head="$(git rev-parse FETCH_HEAD)"
  for file in state.json snapshot.json catalog-additions.json; do
    if git cat-file -e "$head:$file" 2>/dev/null; then
      git show "$head:$file" > "$directory/$file"
    fi
  done
  printf '%s\n' "$head" > "$directory/.head"
}

push() {
  local message="$1" attempts="${2:-1}" index tree commit file blob attempt
  local parent=()
  if [ ! -f "$directory/state.json" ]; then
    echo 'No RNMCA state to persist.' >&2
    return 1
  fi
  index="$directory/.index"
  rm -f "$index"
  for file in state.json snapshot.json catalog-additions.json; do
    if [ -f "$directory/$file" ]; then
      blob="$(git hash-object -w "$directory/$file")"
      GIT_INDEX_FILE="$index" git update-index --add --cacheinfo "100644,$blob,$file"
    fi
  done
  tree="$(GIT_INDEX_FILE="$index" git write-tree)"
  rm -f "$index"
  if [ -f "$directory/.head" ]; then
    parent=(-p "$(cat "$directory/.head")")
  fi
  commit="$(
    git -c user.name='github-actions[bot]' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
      commit-tree "$tree" ${parent[@]+"${parent[@]}"} -m "$message"
  )"
  for attempt in $(seq "$attempts"); do
    if git push --quiet "$remote" "$commit:refs/heads/$branch"; then
      printf '%s\n' "$commit" > "$directory/.head"
      return 0
    fi
    if [ "$attempt" -lt "$attempts" ]; then
      sleep "$((attempt * pause))"
    fi
  done
  echo "Cannot persist $branch to $remote." >&2
  return 1
}

case "$command" in
  load) load ;;
  push) push "$3" "${4:-1}" ;;
  *) echo "Unknown command: $command" >&2; exit 2 ;;
esac
