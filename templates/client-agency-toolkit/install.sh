#!/usr/bin/env bash
# Agency toolkit · installer. Run it as root from a clone of the repo:
#   sudo bash templates/client-agency-toolkit/install.sh
# Re-running it updates the code and keeps your settings. It never starts the service the first
# time; if it is already running, it restarts it with the new code and makes sure it stays up.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAME=agency-toolkit
OPT=/opt/$NAME
ETC=/etc/$NAME
STATE=/var/lib/$NAME

[ "$(id -u)" = 0 ] || { echo "Run it as root: sudo bash $0" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null \
  || { echo "This template needs python3 3.9 or newer." >&2; exit 1; }

echo "== User $NAME"
id "$NAME" >/dev/null 2>&1 \
  || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$NAME"

echo "== Settings in $ETC (what is already there is kept)"
install -d -m 750 -o root -g "$NAME" "$ETC" "$ETC/reports" "$ETC/recurring"
[ -e "$ETC/$NAME.env" ] || install -m 640 -o root -g "$NAME" "$HERE/$NAME.env.example" "$ETC/$NAME.env"
# Version 1.0.0 (the one without a check.py) had the pages of the invoice and the report among the code, which
# is replaced below. If you changed yours, it is moved to where nothing touches it.
if [ -d "$OPT/app" ] && [ ! -e "$OPT/app/check.py" ]; then
  while read -r original page; do  # the checksum it came with, and its name
    { [ -e "$OPT/app/$page" ] && [ ! -e "$ETC/$page" ]; } || continue
    [ "$(sha256sum "$OPT/app/$page" | cut -d ' ' -f 1)" != "$original" ] || continue
    install -m 640 -o root -g "$NAME" "$OPT/app/$page" "$ETC/$page"
    echo "   you had changed $page: it is now $ETC/$page, and an update won't touch it"
  done <<EOT
a79adda88a7692f1d6c2ac89bf18246a09fa32990edde000cc8f6dd77b7aa98f invoice_template.html
f9b3a4504e796905ab8977cf3be1ff6e8ecd4927894a7b721c1deeaf8f16d418 report_template.html
EOT
fi
# Passwords, and data of your clients: only root and the service read them, also what was there before.
chown -R root:"$NAME" "$ETC"
find "$ETC" -type d -exec chmod 750 {} +
find "$ETC" -type f -exec chmod 640 {} +

echo "== Code in $OPT"
install -d -m 755 -o root -g root "$OPT" "$OPT/app"
for f in "$OPT"/app/*.py "$OPT"/app/*.html; do
  [ -e "$f" ] || continue
  [ -e "$HERE/app/$(basename "$f")" ] || { rm -f "$f"; echo "   removed old $(basename "$f")"; }
done
install -m 644 -o root -g root "$HERE"/app/*.py "$HERE"/app/*.html "$OPT/app/"
install -m 644 -o root -g root "$HERE/$NAME.env.example" "$HERE/report.env.example" \
  "$HERE/invoice.example.json" "$HERE/recurring.example.json" "$OPT/"
# Settings that came with a later version than your file. They have a default, so nothing breaks.
new=""
for key in $(sed -n 's/^\([A-Z][A-Z0-9_]*\)=.*/\1/p' "$OPT/$NAME.env.example"); do
  grep -qE "^[#[:space:]]*${key}[[:space:]]*=" "$ETC/$NAME.env" || new="$new $key"
done
[ -z "$new" ] || echo "   not in $ETC/$NAME.env yet, optional (explained in $OPT/$NAME.env.example):$new"

echo "== systemd unit"
# systemd makes the same folder when the service starts, but invoice.py also works before that.
install -d -m 750 -o "$NAME" -g "$NAME" "$STATE"
install -m 644 -o root -g root "$HERE/systemd/$NAME.service" "/etc/systemd/system/$NAME.service"
systemctl daemon-reload

CHECK="sudo -u $NAME python3 $OPT/app/toolkit.py --check"
case $(systemctl show -p ActiveState --value "$NAME") in
  inactive | "")
    cat <<EOT

Installed. Next:
  1) Fill in what you want to use in $ETC/$NAME.env (see the README).
  2) Check it all, without sending anything:
       $CHECK
  3) Start it:  systemctl enable --now $NAME
     Watch it:  journalctl -u $NAME -f
EOT
    ;;
  *)
    systemctl restart "$NAME"
    sleep 3
    if ! systemctl is-active --quiet "$NAME"; then
      echo "!! $NAME does not start. The end of its log:" >&2
      journalctl -u "$NAME" -n 10 --no-pager -o cat >&2
      exit 1
    fi
    echo "$NAME was running: restarted with the new code. To check everything, without sending anything:"
    echo "  $CHECK"
    ;;
esac
