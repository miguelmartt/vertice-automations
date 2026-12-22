#!/bin/bash
# VertiGuard · unban an IP from the fail2ban jails in JAIL -> one-line JSON. Validates the IP first.
set -uo pipefail
# shellcheck source=lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

ip="${1:-}"
if ! [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ || "$ip" =~ ^[0-9a-fA-F:]{2,39}$ ]]; then
  printf '{"ts":"%s","action":"unban","ok":false,"error":"invalid IP"}\n' "$(now)"
  exit 0
fi
read -r -d '' -a jails <<<"$JAIL"
ok=false detail=""
for jail in "${jails[@]}"; do
  # A jail where it was not banned is not an error; enough if one of them accepts it.
  if out=$(fail2ban-client set "$jail" unbanip "$ip" 2>&1); then ok=true; else detail=$out; fi
done
printf '{"ts":"%s","action":"unban","ok":%s,"ip":"%s","detail":%s}\n' "$(now)" "$ok" "$ip" "$(json_str "$detail")"
