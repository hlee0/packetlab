#!/bin/bash
# netem_on.sh가 바꾼 것을 모두 되돌린다. 여러 번 실행해도 안전하다 (멱등).
#
#   sudo scripts/netem_off.sh
#
# 되돌리는 것:
#   1) 우리 앵커(com.apple/packetlab)의 규칙  → 비움 (메인 룰셋은 처음부터 건드리지 않았음)
#   2) dummynet pipe 9000                    → 삭제 (다른 pipe는 건드리지 않음)
#   3) pf 활성화 참조                         → 우리 토큰만 반납
set -uo pipefail   # 일부 단계가 실패해도 나머지 정리는 계속해야 하므로 -e는 쓰지 않는다
source "$(dirname "$0")/netem_lib.sh"
require_root "$@"

status=0

# 1) 빈 룰셋을 로드하면 앵커 안의 규칙이 모두 빈 것으로 교체된다
if ! printf '' | pfctl -q -a "$ANCHOR" -f - 2>/dev/null; then
    echo "warning: could not clear anchor $ANCHOR" >&2; status=1
fi
pfctl -q -a "$ANCHOR" -F dummynet 2>/dev/null || true   # 한 번 더 확실하게

# 2) 우리 pipe만 삭제한다. 이미 없으면 그냥 넘어간다
if dnctl list 2>/dev/null | grep -qE "^0*${PIPE}:"; then
    dnctl -q pipe delete "$PIPE" || { echo "warning: could not delete pipe $PIPE" >&2; status=1; }
fi

# 3) pf 참조 반납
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
