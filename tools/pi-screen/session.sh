#!/bin/bash
# What the Pi's screen shows: the prompter, full screen. Its Exit button (or F11) makes it a window, and back again.
# Closed, it comes back full screen: the screen is never left empty. Started by labwc (see screen.sh)
cd "$(dirname "$(readlink -f "$0")")" || exit 1
for _ in $(seq 90); do curl -fs "http://127.0.0.1:${PORT:-8000}/" >/dev/null && break; sleep 1; done
while kill -0 "${LABWC_PID:-$PPID}" 2>/dev/null; do          # not after the screen itself has gone
    ./open.sh prompter
    # A browser that is open already takes the page over, and what we started ends at once: wait for that one instead
    while OPEN="$(readlink "$HOME/.config/chromium/SingletonLock" 2>/dev/null | sed 's/.*-//')" && [ -n "$OPEN" ] && kill -0 "$OPEN" 2>/dev/null; do sleep 2; done
    sleep 2
done
