#!/bin/bash
# Prints the system-wide cumulative count of retransmitted TCP segments (for cross-checking).
#
#   sudo scripts/netstat_retrans.sh
#
# Run it once before and once after an experiment; the difference is the retransmissions in between.
# It is a system-wide total, so other apps' retransmissions are mixed in.
# On this Mac it prints only 0 without sudo.
set -euo pipefail
[[ $EUID -eq 0 ]] || echo "warning: without sudo this may print 0" >&2
netstat -s -p tcp | awk '/data packets? \(.*\) retransmitted/ {print $1; found=1; exit} END {exit !found}'
