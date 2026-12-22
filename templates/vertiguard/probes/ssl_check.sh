#!/bin/bash
# VertiGuard · days left on each Let's Encrypt certificate and on the ones the websites serve -> one-line JSON
set -uo pipefail
# shellcheck source=lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

now_s=$(date +%s)

days_left() {  # reads "notAfter=Jan  1 00:00:00 2027 GMT" and prints the whole days left, or nothing
  local end left
  read -r end
  [ -n "$end" ] && end=$(date -d "${end#*=}" +%s 2>/dev/null) && is_uint "$end" || return 1
  left=$((10#$end - now_s))
  # Rounded down below zero too: one that expired an hour ago has -1 days left, not 0.
  echo $(((left < 0 ? left - 86399 : left) / 86400))
}

declare -A days unreadable not_reloaded
names=()
for d in "$LE_LIVE"/*/; do
  cert="${d}fullchain.pem"
  [ -f "$cert" ] || continue
  name=$(basename "$d")
  names+=("$name")
  if ! days[$name]=$(openssl x509 -enddate -noout -in "$cert" 2>/dev/null | days_left); then
    days[$name]=-1 unreadable[$name]=yes
  fi
done

# The certificate each website really serves: it may not be from Let's Encrypt, or be the old one because nobody
# reloaded the web server after renewing it. A website that does not answer is for check_services.sh to tell, but
# here it is noted too: what was known about its certificate is still true.
hosts=()
read -r -d '' -a urls <<<"$URLS"
for url in "${urls[@]}"; do
  if [[ $url =~ ^https://([A-Za-z0-9.-]+)(:([0-9]+))?([/?#]|$) ]]; then
    hosts+=("${BASH_REMATCH[1]}:${BASH_REMATCH[3]:-443}")
  fi
done
ask() {
  local cert left
  cert=$(timeout 10 openssl s_client -connect "$1" -servername "${1%:*}" </dev/null 2>/dev/null)
  left=$(openssl x509 -enddate -noout <<<"$cert" 2>/dev/null | days_left) || return
  echo "$left $(openssl x509 -fingerprint -sha256 -noout <<<"$cert" 2>/dev/null)"
}
is_an_old_one() {  # is_an_old_one <name> <fingerprint>: certbot keeps every certificate it has had in archive/
  local cert
  for cert in "${LE_LIVE%/live}/archive/$1"/cert*.pem; do
    [ -f "$cert" ] && [ "$(openssl x509 -fingerprint -sha256 -noout -in "$cert" 2>/dev/null)" = "$2" ] && return 0
  done
  return 1
}
answers=() unanswered=""
while read -r i answer; do answers[i]=$answer; done < <(each ask "${hosts[@]}")
for i in "${!hosts[@]}"; do
  host=${hosts[i]%:*} left=${answers[i]-}
  fingerprint=${left#* } left=${left%% *}
  if [ -z "$left" ]; then
    unanswered="$unanswered$(json_str "$host"),"
  elif [ -z "${days[$host]-}" ]; then
    names+=("$host")
    days[$host]=$left
  elif [ -z "${unreadable[$host]-}" ] && ((left < ${days[$host]})); then
    days[$host]=$left
    if is_an_old_one "$host" "$fingerprint"; then not_reloaded[$host]=yes; fi
  fi
done

items=""
for name in "${names[@]}"; do
  items="$items{\"name\":$(json_str "$name"),\"days\":${days[$name]}"
  [ -n "${unreadable[$name]-}" ] && items="$items,\"unreadable\":true"
  [ -n "${not_reloaded[$name]-}" ] && items="$items,\"not_reloaded\":true"
  items="$items},"
done
printf '{"ts":"%s","certs":[%s],"unanswered":[%s]}\n' "$(now)" "${items%,}" "${unanswered%,}"
