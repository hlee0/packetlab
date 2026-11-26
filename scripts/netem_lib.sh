# Shared settings and functions for netem_*.sh. Do not run directly; source it.
#
# Design rule: never touch the main pf ruleset.
#   The default macOS /etc/pf.conf contains 'dummynet-anchor "com.apple/*"'.
#   The '*' means every sub-anchor under com.apple is evaluated.
#   So our rules go only into the sub-anchor com.apple/packetlab,
#   and turning off only empties that anchor.
#   The comments in /etc/pf.conf also say not to flush the main ruleset.

ANCHOR="com.apple/packetlab"
PIPE=9000                              # dummynet pipe number (large, to avoid clashing with other tools)
STATE="/var/run/packetlab-netem.state" # file holding the token returned by pfctl -E
TCP_PORT="${TCP_PORT:-9001}"
UDP_PORT="${UDP_PORT:-9002}"
# The control channel (9003) and dashboard (8080) are excluded from loss injection

die() { echo "error: $*" >&2; exit 1; }

require_root() {
    [[ $EUID -eq 0 ]] || die "root required. Run: sudo $0 $*"
}

# Snapshot of pf/dummynet state for comparison.
# Prints only the configuration, leaving out values that change by themselves (counters, uptime).
snapshot() {
    echo "## pf status"
    pfctl -s info 2>/dev/null | awk '/^Status:/{print $2}'
    echo "## pf enable references"
    pfctl -s References 2>/dev/null
    echo "## main filter rules"
    pfctl -s rules 2>/dev/null
    echo "## main nat/rdr rules"
    pfctl -s nat 2>/dev/null
    echo "## main dummynet rules"
    pfctl -s dummynet 2>/dev/null
    echo "## com.apple sub-anchors"
    pfctl -a com.apple -s Anchors 2>/dev/null
    echo "## $ANCHOR dummynet rules"
    pfctl -a "$ANCHOR" -s dummynet 2>/dev/null
    echo "## dnctl pipes"
    dnctl list 2>/dev/null
}
