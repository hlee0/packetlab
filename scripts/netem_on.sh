#!/bin/bash
# 루프백(lo0)에서 PacketLab 데이터 포트로 들어오는 패킷에 손실과 지연을 넣는다.
#
#   sudo scripts/netem_on.sh [--loss 0.05] [--delay 50] [--target both|tcp|udp]
#
#   --loss    패킷 손실률 0~1 (기본 0.05 = 5%)
#   --delay   추가 지연 ms (기본 50)
#   --target  어느 프로토콜에 적용할지 (기본 both)
#
# 이미 켜진 상태에서 다시 실행하면 값만 바꾼다. 끄려면 sudo scripts/netem_off.sh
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

# 메인 룰셋에 com.apple/* dummynet 앵커 지점이 있어야 우리 하위 앵커가 평가된다
main_dn="$(pfctl -s dummynet 2>/dev/null || true)"
if ! grep -q 'dummynet-anchor "com.apple/\*"' <<<"$main_dn"; then
    echo "Current main dummynet ruleset:" >&2
    echo "${main_dn:-(empty)}" >&2
    die "main ruleset has no dummynet-anchor \"com.apple/*\". Rebooting reloads /etc/pf.conf."
fi

trap 'echo "Failed midway. Clean up with: sudo scripts/netem_off.sh" >&2' ERR

# 1) dummynet pipe: 이 파이프를 지나는 패킷을 DELAY ms 붙잡아 두고, LOSS 확률로 버린다.
#    plr = packet loss rate
dnctl -q pipe "$PIPE" config delay "$DELAY" plr "$LOSS"

# 2) 어떤 패킷을 파이프로 보낼지 정하는 규칙을 우리 앵커에 넣는다.
#    'in'만 쓴 이유: 루프백에서는 같은 패킷이 out과 in을 모두 지나가서,
#    방향을 지정하지 않으면 지연과 손실이 두 번 적용된다.
#    'to any port N'은 목적지 포트만 본다. 그래서 TCP의 경우
#      - 데이터 세그먼트(sender → server:9001)만 지연·손실되고
#      - ACK(server:9001 → sender)는 영향을 받지 않는다.
#    데이터가 유실되면 ACK가 오지 않으므로, sender 커널이 RTO 만료나
#    중복 ACK(fast retransmit)를 계기로 재전송한다.
rules=""
if [[ $TARGET != udp ]]; then
    rules+="dummynet in quick on lo0 proto tcp from any to any port $TCP_PORT pipe $PIPE"$'\n'
fi
if [[ $TARGET != tcp ]]; then
    rules+="dummynet in quick on lo0 proto udp from any to any port $UDP_PORT pipe $PIPE"$'\n'
fi
printf '%s' "$rules" | pfctl -q -a "$ANCHOR" -f -

# 3) pf 켜기. -E는 참조 카운트를 1 올리고 토큰을 돌려준다.
#    나중에 -X <토큰>으로 우리 참조만 반납하면, 다른 프로그램이 pf를 쓰고 있지 않은 경우에만 꺼진다.
if [[ ! -f $STATE ]]; then
    out="$(pfctl -E 2>&1)"
    token="$(awk '/Token/{print $NF}' <<<"$out")"
    [[ $token =~ ^[0-9]+$ ]] || die "could not read pfctl -E token: $out"
    echo "TOKEN=$token" > "$STATE"
fi

trap - ERR
echo "Loss/delay ON: loss=$LOSS delay=${DELAY}ms target=$TARGET (anchor $ANCHOR, pipe $PIPE)"
pfctl -a "$ANCHOR" -s dummynet 2>/dev/null
