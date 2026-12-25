#!/bin/bash
# open.sh prompter|remote|multicam: one of the pages on the Pi's own screen. The prompter opens full screen, the others in a window
BROWSER="$(command -v chromium || command -v chromium-browser)" || { echo "No Chromium here" >&2; exit 1; }
PORT="${PORT:-8000}"
# As the screen has always been opened, but for --kiosk, which has no way back to a window
COMMON=(--ozone-platform=wayland --noerrdialogs --disable-infobars --disable-session-crashed-bubble --no-first-run --password-store=basic
    --disable-features=Translate --check-for-update-interval=31536000 --overscroll-history-navigation=0
    --autoplay-policy=no-user-gesture-required)
case "${1:-}" in
    # The browser's usual profile, as before: the buttons and keys chosen on this screen are kept there
    prompter) exec "$BROWSER" "${COMMON[@]}" --start-fullscreen --app="http://127.0.0.1:$PORT/" ;;
    # A profile each. Asked for again, a browser adds a window: the open one makes way
    remote) PAGE="http://127.0.0.1:$PORT/remote" ;;
    multicam) PAGE="http://127.0.0.1:${MULTICAM_PORT:-8080}/" ;;
    *) echo "usage: open.sh prompter|remote|multicam" >&2; exit 2 ;;
esac
PROFILE="$HOME/.config/gorillagear-screen/$1"
OPEN="$(readlink "$PROFILE/SingletonLock" 2>/dev/null | sed 's/.*-//')"
if [ -n "$OPEN" ] && tr '\0' ' ' < "/proc/$OPEN/cmdline" 2>/dev/null | grep -qF -- "--user-data-dir=$PROFILE"; then
    kill "$OPEN"
    for _ in $(seq 40); do kill -0 "$OPEN" 2>/dev/null || break; sleep 0.2; done
fi
exec "$BROWSER" "${COMMON[@]}" --user-data-dir="$PROFILE" --app="$PAGE"
