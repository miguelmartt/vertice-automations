#!/usr/bin/env bash
# Runs the installer of every template, twice, and looks at what it leaves behind. It installs them for real,
# so only on a machine to throw away: the one CI uses, or a container with systemd.
#   sudo bash tools/try_installers.sh
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
[ "$(id -u)" = 0 ] || { echo "Run it as root, on a machine to throw away." >&2; exit 1; }

failed=0
check() {  # <what> <what it is> <what it should be>
  if [ "$2" = "$3" ]; then echo "  ok   $1"; else echo "  FAIL $1: '$2', not '$3'"; failed=1; fi
}
install_it() {  # <folder>: its exit code, and what it says only if it fails
  local said code
  said=$(bash "$1/install.sh" 2>&1); code=$?
  [ "$code" = 0 ] || echo "$said" >&2
  echo "$code"
}

for unit in templates/*/systemd/*.service; do
  folder=${unit%/systemd/*} name=$(basename "$unit" .service)
  env=/etc/$name/$name.env
  echo "== $folder"
  check "installs" "$(install_it "$folder")" 0
  check "only root and the service can read the settings" "$(stat -c '%a %U:%G' "$env")" "640 root:$name"
  check "it does not start on its own" "$(systemctl is-active "$name")" inactive
  complaints=$(systemd-analyze verify "$name.service" 2>&1 | grep -F "$name")
  check "systemd understands every line of the unit" "$complaints" ""

  if [ "$name" = vertiguard ]; then  # the only one that needs root, and only for its probes
    check "it can run a probe as root" "$(sudo -u "$name" sudo -n /opt/$name/system.sh 2>&1 | cut -c 1-6)" '{"ts":'
    check "and nothing else" "$(sudo -u "$name" sudo -n id 2>/dev/null)" ""
  fi

  echo "# mine" >>"$env"
  mine=$(cat "$env")
  check "installs again" "$(install_it "$folder")" 0
  check "and leaves the settings alone" "$(cat "$env")" "$mine"

  # With a wrong setting it has to say which one and stop, instead of starting again and again.
  echo "LANGUAGE=klingon" >>"$env"
  systemctl start "$name"
  for _ in {1..60}; do systemctl is-active -q "$name" || break; sleep 1; done  # the time that Python takes to say no
  check "a wrong setting stops it" "$(systemctl show -p ExecMainStatus --value "$name")" 78
  check "and it stays stopped" "$(systemctl show -p SubState --value "$name")" failed
  journalctl -u "$name" -o cat --no-pager | grep ERROR | sed 's/^/       /'
done
exit "$failed"
