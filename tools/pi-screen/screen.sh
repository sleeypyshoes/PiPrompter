#!/bin/bash
# The Pi's own screen, with windows or without, on a Pi that has no desktop:
#   sudo bash screen.sh windows   the prompter opens full screen as before, and can be made a window
#   sudo bash screen.sh plain     as it was: the prompter and nothing else, always full screen
#   bash screen.sh                says which it is
# It adds one small file beside the autocue-kiosk service, and "plain" takes that file away. The screen goes dark for some
# seconds; the prompter itself, a phone and the cameras carry on. With a desktop on the Pi, use: autocue --window
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
SERVICE=autocue-kiosk
FILE="${SYSTEMD_DIR:-/etc/systemd/system}/$SERVICE.service.d/windows.conf"

if [ $# -eq 0 ]; then [ -e "$FILE" ] && echo windows || echo plain; exit 0; fi
[ "$(id -u)" = 0 ] || { echo "Run it with sudo" >&2; exit 1; }
case "$1" in
    windows)
        # Everything is looked at before anything is changed
        systemctl cat "$SERVICE" >/dev/null || { echo "There is no $SERVICE service here" >&2; exit 1; }
        command -v labwc >/dev/null || apt-get install -y -q labwc
        LABWC="$(command -v labwc)"
        chmod +x "$HERE/session.sh" "$HERE/open.sh"
        mkdir -p "$(dirname "$FILE")"
        cat > "$FILE" <<EOF
# Written by $HERE/screen.sh. "screen.sh plain" takes it away
[Service]
Environment=SCREEN_DIR=$HERE
ExecStart=
ExecStart=$LABWC -C $HERE/labwc -s $HERE/session.sh
EOF
        ;;
    plain) rm -f "$FILE" ;;
    *) echo "usage: sudo bash screen.sh [windows|plain]" >&2; exit 2 ;;
esac
systemctl daemon-reload
systemctl restart "$SERVICE" || true       # whether it worked is looked at below
for _ in $(seq "${WAIT:-40}"); do systemctl is-active --quiet "$SERVICE" && break; sleep 1; done      # it waits for the prompter first
TIMES="$(systemctl show -p NRestarts --value "$SERVICE")"
sleep "${SETTLE:-8}"                                 # started, it has to stay: it is started again and again if not
if systemctl is-active --quiet "$SERVICE" && [ "$(systemctl show -p NRestarts --value "$SERVICE")" = "$TIMES" ]; then echo "The screen is on: $1"; exit 0; fi
echo "The screen did not start. journalctl -u $SERVICE -n 50 says why" >&2
if [ "$1" = windows ]; then
    rm -f "$FILE"; systemctl daemon-reload; systemctl restart "$SERVICE" || true
    echo "It is back to how it was (plain)" >&2
fi
exit 1
