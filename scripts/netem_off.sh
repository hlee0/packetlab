#!/bin/bash
# Undoes everything netem_on.sh changed. Safe to run many times (idempotent).
#
#   sudo scripts/netem_off.sh
#
# What it undoes:
#   1) rules in our anchor (com.apple/packetlab) -> emptied (the main ruleset was never touched)
#   2) dummynet pipe 9000                       -> deleted (other pipes are left alone)
#   3) pf enable reference                      -> only our token is released
set -uo pipefail   # no -e: if one step fails, the remaining cleanup must still run
source "$(dirname "$0")/netem_lib.sh"
require_root "$@"

status=0

# 1) Loading an empty ruleset replaces all rules in the anchor with nothing
if ! printf '' | pfctl -q -a "$ANCHOR" -f - 2>/dev/null; then
    echo "warning: could not clear anchor $ANCHOR" >&2; status=1
fi
pfctl -q -a "$ANCHOR" -F dummynet 2>/dev/null || true   # once more, to be sure

# 2) Delete only our pipe. If it is already gone, move on
if dnctl list 2>/dev/null | grep -qE "^0*${PIPE}:"; then
    dnctl -q pipe delete "$PIPE" || { echo "warning: could not delete pipe $PIPE" >&2; status=1; }
fi

# 3) Release our pf reference
if [[ -f $STATE ]]; then
    # shellcheck source=/dev/null
    source "$STATE"
    if pfctl -X "${TOKEN:-}" >/dev/null 2>&1; then
        rm -f "$STATE"
    else
        echo "warning: pfctl -X ${TOKEN:-?} failed (token may already be released). Removing state file." >&2
        rm -f "$STATE"
        status=1
    fi
fi

if [[ $status -eq 0 ]]; then
    echo "Loss/delay OFF"
fi
exit $status
