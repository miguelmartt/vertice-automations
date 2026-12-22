#!/bin/bash
# VertiGuard · Docker containers and what they use -> one-line JSON
set -uo pipefail
# shellcheck source=lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

if ! command -v docker >/dev/null 2>&1; then
  printf '{"ts":"%s","configured":false}\n' "$(now)"
  exit 0
fi
if ! why=$(timeout 15 docker info 2>&1 >/dev/null); then
  # Podman has no service that may be switched off.
  if [[ $(timeout 15 docker --version 2>/dev/null) == podman* ]]; then
    fail "Podman can't get to its containers from the service, the README says how to let it: ${why##*$'\n'}"
  fi
  # Meant to be running and not answering is a problem. Installed but switched off is not.
  if systemctl is-enabled --quiet docker.service 2>/dev/null ||
    systemctl is-enabled --quiet docker.socket 2>/dev/null; then
    fail "Docker does not answer"
  fi
  printf '{"ts":"%s","configured":false}\n' "$(now)"
  exit 0
fi
# Field by field: in the RHEL family "docker" may be podman, and its "json ." has another form.
ps='{"Names":{{json .Names}},"Image":{{json .Image}},"State":{{json .State}},"Status":{{json .Status}}}'
use='{"Name":{{json .Name}},"CPUPerc":{{json .CPUPerc}},"MemUsage":{{json .MemUsage}}}'
containers=$(docker ps -a --format "$ps" 2>/dev/null | paste -sd, -)
stats=$(docker stats --no-stream --format "$use" 2>/dev/null | paste -sd, -)
# The restart policy tells a service that stopped from a task that has finished.
restart=""
mapfile -t ids < <(docker ps -aq 2>/dev/null)
if ((${#ids[@]})); then
  while read -r name policy; do
    restart="$restart$(json_str "${name#/}"):$(json_str "$policy"),"
  done < <(docker inspect --format '{{.Name}} {{.HostConfig.RestartPolicy.Name}}' "${ids[@]}" 2>/dev/null)
fi
printf '{"ts":"%s","configured":true,"containers":[%s],"stats":[%s],"restart":{%s}}\n' \
  "$(now)" "$containers" "$stats" "${restart%,}"
