# shellcheck shell=bash
# shellcheck disable=SC2034  # the settings below are used by the probes that source this file
# VertiGuard · shared by every probe: loads the probes config and helps print JSON.
# Sourced by the probes, never run on its own. Installed in /opt/vertiguard/lib/, outside the sudo rule.

# The probes run as root: a fixed PATH and locale whatever the caller had (/sbin and /bin for systems
# without a merged /usr), and nothing they create readable by others.
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
umask 077

PROBES_CONF=/etc/vertiguard/probes.conf

# A JSON string: backslashes and quotes escaped, newlines as \n, tabs as spaces and every other
# control character dropped (LC_ALL=C: bytes 0-31 and 127, never part of a UTF-8 character).
json_str() {
  local s=${1//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\n'/\\n}
  s=${s//$'\t'/ }
  s=${s//[[:cntrl:]]/}
  printf '"%s"' "$s"
}

# fail <text>: the probe could not find out. An error is an answer too; "nothing found" would be a lie.
fail() {
  printf '{"error":%s}\n' "$(json_str "$1")"
  exit 1
}

# A probe has to stop on its own when it takes too long: the service that called it has no privileges, so it can
# give up on it but not stop it, and it would stay behind as root (and another one, five minutes later).
# sudo starts the probes with a clean environment, so nobody else can set VERTIGUARD_LIMITED.
if [ -z "${VERTIGUARD_LIMITED-}" ] && [ -f "$0" ]; then
  export VERTIGUARD_LIMITED=yes
  timeout --kill-after=5 "${PROBE_LIMIT:-170}" "$BASH" "$0" "$@"
  code=$?
  # 124: stopped by the limit. 137: it had to be killed.
  if [ "$code" = 124 ] || [ "$code" = 137 ]; then fail "it took more than ${PROBE_LIMIT:-170} s"; fi
  exit "$code"
fi

# each <function> <item>...: runs "function item" for up to 10 items at the same time and prints one line for each
# as it ends: its position and what the function printed. One after another, a few websites that hang would take too
# long. The lines go through a pipe: with the disk full there is no room for a file, and that is when it matters.
each() {
  local run=$1 n=0 item
  shift
  for item in "$@"; do
    echo "$n $("$run" "$item" 2>/dev/null)" &
    n=$((n + 1))
    if ((n % 10 == 0)); then wait; fi
  done
  wait
}

# Numbers read from a command are checked with these before they go into $(( )) or into the JSON as
# they are: bash would run a command hidden in a value like a[$(…)] while doing the arithmetic.
is_uint() { [[ ${1-} =~ ^[0-9]+$ ]]; }
is_num() { [[ ${1-} =~ ^[0-9]+(\.[0-9]+)?$ ]]; }

# The probes run as root through sudo, so the file they source must only be writable by root.
# Otherwise the unprivileged user could put commands in it and have root run them.
if [ -e "$PROBES_CONF" ]; then
  read -r conf_uid conf_mode < <(stat -c '%u %a' "$PROBES_CONF")
  read -r dir_uid dir_mode < <(stat -c '%u %a' "$(dirname "$PROBES_CONF")")
  if [ "$conf_uid" != 0 ] || [ "$dir_uid" != 0 ] || (( (8#$conf_mode & 8#022) || (8#$dir_mode & 8#022) )); then
    fail "$PROBES_CONF and its folder must belong to root and not be writable by others"
  fi
  # shellcheck source=/dev/null
  . "$PROBES_CONF"
fi

# With a "-" alone, what is set to nothing on purpose stays empty.
SERVICES="${SERVICES-nginx}"
CONTAINERS="${CONTAINERS:-}"
URLS="${URLS:-}"
RESTARTABLE="${RESTARTABLE:-}"
LE_LIVE="${LE_LIVE:-/etc/letsencrypt/live}"
BACKUP_REMOTE="${BACKUP_REMOTE:-}"
BACKUP_PREFIX="${BACKUP_PREFIX-backup-}"
JAIL="${JAIL:-sshd}"

now() { date -Iseconds; }
