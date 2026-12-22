#!/bin/bash
# VertiGuard · pending system updates (dnf or apt): how many, how many are security fixes, which, and
# whether a reboot is needed to apply what is already installed (a new kernel, for example) -> one-line JSON
set -uo pipefail
PROBE_LIMIT="${PROBE_LIMIT:-590}"  # downloading the lists can be slow
# shellcheck source=lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

# "name.arch  version  repo" lines -> names. What follows "Obsoleting Packages" is not an update of its own.
names() {
  awk 'tolower($0) ~ /^obsoleting packages/ {exit} /^[a-zA-Z0-9]/ && NF >= 3 && $1 ~ /\./ {sub(/\.[^.]*$/, "", $1); print $1}'
}

# dnf check-update exits with 100 when there are updates, 0 when there are none and 1 when it could not find out.
dnf_updates() {
  local out code
  out=$(dnf -q check-update "$@" 2>/dev/null)
  code=$?
  if [ "$code" != 0 ] && [ "$code" != 100 ]; then return 1; fi
  names <<<"$out"
}

fresh=true
if command -v dnf >/dev/null 2>&1; then
  manager=dnf
  list=$(dnf_updates) || fail "dnf could not check for updates"
  security=$(dnf_updates --security) || fail "dnf could not check for security updates"
  security=$(grep -c . <<<"$security")
  # needs-restarting -r exits 1 when a reboot is needed; without the plugin, assume it is not.
  reboot=false
  if dnf -q needs-restarting --help >/dev/null 2>&1 && ! dnf -q needs-restarting -r >/dev/null 2>&1; then
    reboot=true
  fi
elif command -v apt-get >/dev/null 2>&1; then
  manager=apt
  # apt only knows what its lists said the last time they were downloaded, and not every system does it by itself.
  (umask 022 && apt-get -qq update -o APT::Update::Error-Mode=any) >/dev/null 2>&1 || fresh=false
  upgradable=$(apt list --upgradable 2>/dev/null | grep '/')
  list=$(cut -d/ -f1 <<<"$upgradable")
  security=$(grep -c -- '-security' <<<"$upgradable")
  if [ -e /var/run/reboot-required ]; then reboot=true; else reboot=false; fi
else
  printf '{"ts":"%s","configured":false}\n' "$(now)"
  exit 0
fi
n=$(grep -c . <<<"$list")
packages=""
while read -r name; do
  [ -n "$name" ] && packages="$packages$(json_str "$name"),"
done < <(sort -u <<<"$list" | head -20)
printf '{"ts":"%s","configured":true,"manager":"%s","fresh":%s,"updates":%s,"security":%s,"reboot_required":%s,"packages":[%s]}\n' \
  "$(now)" "$manager" "$fresh" "${n:-0}" "${security:-0}" "$reboot" "${packages%,}"
