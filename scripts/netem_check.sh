#!/bin/bash
# Verifies that netem_off.sh really restores pf/dummynet to the original state.
#
#   sudo scripts/netem_check.sh
#
# Order: snapshot(before) -> on -> check it really changed -> off -> snapshot(after) -> diff
#        -> run off again (idempotency) -> snapshot(after2) -> diff
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
source "$DIR/netem_lib.sh"
require_root "$@"

[[ -f $STATE ]] && die "netem is already on. Run sudo scripts/netem_off.sh first"

OUT="$(mktemp -d /tmp/packetlab-netem-check.XXXXXX)"
chmod 755 "$OUT"
fail=0
pass() { echo "  [PASS] $*"; }
bad()  { echo "  [FAIL] $*"; fail=1; }

# Wherever the check stops, always run off at the end
trap '[[ -f $STATE ]] && "$DIR/netem_off.sh" >/dev/null 2>&1' EXIT

echo "1) Save original state"
snapshot > "$OUT/before.txt"

echo "2) Run netem_on.sh"
if "$DIR/netem_on.sh" --loss 0.1 --delay 20 > "$OUT/on.log" 2>&1; then
    pass "netem_on.sh exit code 0"
else
    bad "netem_on.sh failed:"; sed 's/^/      /' "$OUT/on.log"
fi
snapshot > "$OUT/during.txt"

echo "3) Check that it is on"
pfctl -s info 2>/dev/null | grep -q '^Status: Enabled' && pass "pf enabled" || bad "pf not enabled"
dnctl list 2>/dev/null | grep -qE "^0*${PIPE}:" && pass "pipe $PIPE exists" || bad "pipe $PIPE missing"
anchor_rules="$(pfctl -a "$ANCHOR" -s dummynet 2>/dev/null)"
grep -q "$TCP_PORT" <<<"$anchor_rules" && pass "TCP $TCP_PORT rule exists" || bad "TCP rule missing"
grep -q "$UDP_PORT" <<<"$anchor_rules" && pass "UDP $UDP_PORT rule exists" || bad "UDP rule missing"
[[ -f $STATE ]] && pass "token saved" || bad "state file missing"
if diff -q "$OUT/before.txt" "$OUT/during.txt" >/dev/null; then
    bad "snapshots before/after on are identical (snapshot missed the change)"
else
    pass "snapshots before/after on differ"
fi

echo "4) Run netem_off.sh and compare with original state"
"$DIR/netem_off.sh" > "$OUT/off1.log" 2>&1 && pass "netem_off.sh exit code 0" \
    || { bad "netem_off.sh failed:"; sed 's/^/      /' "$OUT/off1.log"; }
snapshot > "$OUT/after.txt"
if diff -u "$OUT/before.txt" "$OUT/after.txt" > "$OUT/diff1.txt"; then
    pass "before == after"
else
    bad "differs from original state:"; sed 's/^/      /' "$OUT/diff1.txt"
fi
[[ ! -f $STATE ]] && pass "state file removed" || bad "state file still present"

echo "5) Run netem_off.sh again (idempotency)"
"$DIR/netem_off.sh" > "$OUT/off2.log" 2>&1 && pass "second run exit code 0" \
    || { bad "second run failed:"; sed 's/^/      /' "$OUT/off2.log"; }
snapshot > "$OUT/after2.txt"
if diff -u "$OUT/before.txt" "$OUT/after2.txt" > "$OUT/diff2.txt"; then
    pass "before == after2"
else
    bad "state differs after second run:"; sed 's/^/      /' "$OUT/diff2.txt"
fi

chmod 644 "$OUT"/*
echo
echo "Snapshot files: $OUT"
if [[ $fail -eq 0 ]]; then
    echo "RESULT: PASS — netem_off.sh restores pf/dummynet to the original state"
else
    echo "RESULT: FAIL — see the [FAIL] lines above"
fi
exit $fail
