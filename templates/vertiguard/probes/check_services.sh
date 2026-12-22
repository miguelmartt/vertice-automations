#!/bin/bash
# VertiGuard · are the services and containers running and the websites answering, and how fast? -> one-line JSON
set -uo pipefail
# shellcheck source=lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

# Split into words with read, never by an unquoted $VAR: a * or ? in a setting stays as it is
# instead of becoming the names of the files in the current folder. (read returns 1 at the end.)
read -r -d '' -a units <<<"$SERVICES"
read -r -d '' -a containers <<<"$CONTAINERS"
read -r -d '' -a urls <<<"$URLS"

tmp=$(mktemp -d) || fail "could not create a temporary folder"
trap 'rm -rf "$tmp"' EXIT

declare -A state ms

# Each look_ function fills state[name] with OK, FAIL or FAIL(why) for the names it is given.
look_units() {
  local unit
  for unit in "$@"; do
    if systemctl is-active --quiet -- "$unit"; then state[$unit]=OK; else state[$unit]=FAIL; fi
  done
}

look_containers() {
  local name found
  for name in "$@"; do
    if found=$(docker container inspect --format '{{.State.Status}}{{if .State.Health}} {{.State.Health.Status}}{{end}}' \
      -- "${name#container:}" 2>/dev/null); then
      case $found in
        running | "running healthy" | "running starting") state[$name]=OK ;;
        "running unhealthy") state[$name]="FAIL(unhealthy)" ;;
        *) state[$name]="FAIL(${found%% *})" ;;
      esac
    elif docker version >/dev/null 2>&1; then
      state[$name]="FAIL(missing)"
    else
      state[$name]="FAIL(docker)"
    fi
  done
}

ask() {
  local out
  out=$(curl -s -o /dev/null -w '%{http_code} %{time_total}' --max-time 10 -- "$1")
  echo "$? $out"
}

look_urls() {
  local i=0 url result code seconds
  each "$tmp" ask "$@"
  for url in "$@"; do
    read -r result code seconds <"$tmp/$i"
    i=$((i + 1))
    is_uint "$code" || code=000
    ms[$url]=$(awk -v t="$seconds" 'BEGIN {printf "%d", t * 1000}')
    is_uint "${ms[$url]}" || ms[$url]=0
    if [ "$code" -ge 200 ] && [ "$code" -lt 400 ]; then
      state[$url]=OK
    elif [ "$code" != 000 ]; then
      state[$url]="FAIL($code)"
    else
      # There was no answer: curl's exit code tells why.
      case $result in
        6) state[$url]="FAIL(dns)" ;;
        7) state[$url]="FAIL(refused)" ;;
        28) state[$url]="FAIL(timeout)" ;;
        35 | 51 | 58 | 60 | 77 | 83 | 91) state[$url]="FAIL(tls)" ;;
        *) state[$url]="FAIL(000)" ;;
      esac
    fi
  done
}

not_ok() {
  local name
  for name in "$@"; do
    [ "${state[$name]}" = OK ] || printf '%s\0' "$name"
  done
}

containers=("${containers[@]/#/container:}")
look_units "${units[@]}"
look_containers "${containers[@]}"
look_urls "${urls[@]}"

# What failed gets a second look a moment later: a restart or a network blip is not worth an alert.
mapfile -d '' -t bad_units < <(not_ok "${units[@]}")
mapfile -d '' -t bad_containers < <(not_ok "${containers[@]}")
mapfile -d '' -t bad_urls < <(not_ok "${urls[@]}")
if ((${#bad_units[@]} + ${#bad_containers[@]} + ${#bad_urls[@]})); then
  # The server may be booting: what has not started yet is not down.
  if [ "$(systemctl is-system-running 2>/dev/null)" = starting ]; then
    timeout 60 systemctl is-system-running --wait >/dev/null 2>&1
  fi
  sleep "${LOOK_AGAIN:-5}"
  look_units "${bad_units[@]}"
  look_containers "${bad_containers[@]}"
  look_urls "${bad_urls[@]}"
fi

checks=""
times=""
for name in "${units[@]}" "${containers[@]}" "${urls[@]}"; do
  checks="$checks$(json_str "$name"):$(json_str "${state[$name]}"),"
done
for url in "${urls[@]}"; do times="$times$(json_str "$url"):${ms[$url]},"; done
printf '{"ts":"%s","checks":{%s},"ms":{%s}}\n' "$(now)" "${checks%,}" "${times%,}"
