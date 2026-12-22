#!/bin/bash
# VertiGuard · fail2ban, all the jails in JAIL together, plus the bans of the last 24 h -> one-line JSON
set -uo pipefail
# shellcheck source=lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

if ! command -v fail2ban-client >/dev/null 2>&1; then
  printf '{"ts":"%s","configured":false}\n' "$(now)"
  exit 0
fi
# Zeros from a fail2ban that is stopped would look like a quiet day.
fail2ban-client ping >/dev/null 2>&1 || fail "fail2ban is not running"

read -r -d '' -a jails <<<"$JAIL"

number() {  # number <text>: the one after it in the status of the jail
  local n
  n=$(grep "$1" <<<"$status" | grep -oE '[0-9]+' | head -1)
  echo "$((10#${n:-0}))"
}

# "2026-10-30 15:44:01,123 fail2ban.actions [123]: NOTICE  [sshd] Ban 192.0.2.1"
log=$(fail2ban-client get logtarget 2>/dev/null | grep -oE '/[^[:space:]]+' | head -1)
cutoff=$(date -d '24 hours ago' '+%F %T')
if [ -n "$log" ]; then
  # And the one it has just been rotated to: fail2ban.log.1, or fail2ban.log-20261030 in the RHEL family.
  bans=$(find -L "${log%/*}" -maxdepth 1 -name "${log##*/}*" ! -name '*.gz' -mmin -1441 -exec cat {} + 2>/dev/null \
    | awk -v c="$cutoff" '/\] Ban / && ($1 " " substr($2, 1, 8)) >= c')
else
  bans=$(journalctl -u fail2ban --since "24 hours ago" --no-pager -o cat 2>/dev/null | grep -F '] Ban ')
fi

cur_failed=0 tot_failed=0 cur_banned=0 tot_banned=0 bans_24h=0 ips="" each_jail="" names=""
for jail in "${jails[@]}"; do
  status=$(fail2ban-client status "$jail" 2>/dev/null) || fail "fail2ban has no jail called $jail"
  banned=$(number 'Currently banned') total=$(number 'Total banned')
  day=$(printf '%s' "$bans" | grep -cF "[$jail] Ban ")
  cur_failed=$((cur_failed + $(number 'Currently failed')))
  tot_failed=$((tot_failed + $(number 'Total failed')))
  cur_banned=$((cur_banned + banned))
  tot_banned=$((tot_banned + total))
  bans_24h=$((bans_24h + day))
  ips="$ips $(grep 'Banned IP list' <<<"$status" | sed 's/.*list:[[:space:]]*//')"
  names="$names, $jail"
  each_jail="$each_jail{\"name\":$(json_str "$jail"),\"cur_banned\":$banned,\"tot_banned\":$total,\"bans_24h\":$day},"
done
# An IP can be in more than one jail.
ips=$(tr -s '[:space:]' '\n' <<<"$ips" | awk 'NF && !seen[$0]++' | paste -sd' ' -)

printf '{"ts":"%s","configured":true,"jail":%s,"cur_failed":%s,"tot_failed":%s,"cur_banned":%s,"tot_banned":%s,"bans_24h":%s,"banned_ips":%s,"jails":[%s]}\n' \
  "$(now)" "$(json_str "${names#, }")" "$cur_failed" "$tot_failed" "$cur_banned" "$tot_banned" "$bans_24h" \
  "$(json_str "$ips")" "${each_jail%,}"
