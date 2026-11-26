#!/bin/bash
# Adds loss and delay to packets arriving at the PacketLab data ports on loopback (lo0).
#
#   sudo scripts/netem_on.sh [--loss 0.05] [--delay 50] [--target both|tcp|udp]
#
#   --loss    packet loss rate 0..1 (default 0.05 = 5%)
#   --delay   added delay in ms (default 50)
#   --target  which protocol to apply it to (default both)
#
# Running it again while on just changes the values. To turn off: sudo scripts/netem_off.sh
set -euo pipefail
source "$(dirname "$0")/netem_lib.sh"
require_root "$@"

LOSS=0.05
DELAY=50
TARGET=both
while [[ $# -gt 0 ]]; do
    case "$1" in
        --loss)   LOSS="$2"; shift 2 ;;
        --delay)  DELAY="$2"; shift 2 ;;
        --target) TARGET="$2"; shift 2 ;;
        *) die "unknown option: $1" ;;
    esac
done
[[ $LOSS =~ ^[0-9]*\.?[0-9]+$ ]] && awk -v x="$LOSS" 'BEGIN{exit !(x <= 1)}' \
    || die "--loss must be a number between 0 and 1: $LOSS"
[[ $DELAY =~ ^[0-9]+$ ]] || die "--delay must be a non-negative integer (ms): $DELAY"
[[ $TARGET =~ ^(both|tcp|udp)$ ]] || die "--target must be both, tcp or udp: $TARGET"

# Our sub-anchor is only evaluated if the main ruleset has the com.apple/* dummynet anchor point
main_dn="$(pfctl -s dummynet 2>/dev/null || true)"
if ! grep -q 'dummynet-anchor "com.apple/\*"' <<<"$main_dn"; then
    echo "Current main dummynet ruleset:" >&2
    echo "${main_dn:-(empty)}" >&2
    die "main ruleset has no dummynet-anchor \"com.apple/*\". Rebooting reloads /etc/pf.conf."
fi

trap 'echo "Failed midway. Clean up with: sudo scripts/netem_off.sh" >&2' ERR

# 1) dummynet pipe: holds packets passing through it for DELAY ms and drops them with probability LOSS.
#    plr = packet loss rate
dnctl -q pipe "$PIPE" config delay "$DELAY" plr "$LOSS"

# 2) Put the rules that choose which packets go into the pipe into our anchor.
#    Why only 'in': on loopback the same packet passes both out and in,
#    so without a direction the delay and loss would be applied twice.
#    'to any port N' matches only the destination port. So for TCP
#      - only data segments (sender -> server:9001) are delayed/dropped
#      - ACKs (server:9001 -> sender) are not affected.
#    When data is lost no ACK comes back, so the sender's kernel retransmits
#    when the RTO expires or on duplicate ACKs (fast retransmit).
rules=""
if [[ $TARGET != udp ]]; then
    rules+="dummynet in quick on lo0 proto tcp from any to any port $TCP_PORT pipe $PIPE"$'\n'
fi
if [[ $TARGET != tcp ]]; then
    rules+="dummynet in quick on lo0 proto udp from any to any port $UDP_PORT pipe $PIPE"$'\n'
fi
printf '%s' "$rules" | pfctl -q -a "$ANCHOR" -f -

# 3) Enable pf. -E raises the reference count by 1 and returns a token.
#    Later, -X <token> releases only our reference; pf turns off only if no other program uses it.
if [[ ! -f $STATE ]]; then
    out="$(pfctl -E 2>&1)"
    token="$(awk '/Token/{print $NF}' <<<"$out")"
    [[ $token =~ ^[0-9]+$ ]] || die "could not read pfctl -E token: $out"
    echo "TOKEN=$token" > "$STATE"
fi

trap - ERR
echo "Loss/delay ON: loss=$LOSS delay=${DELAY}ms target=$TARGET (anchor $ANCHOR, pipe $PIPE)"
pfctl -a "$ANCHOR" -s dummynet 2>/dev/null
