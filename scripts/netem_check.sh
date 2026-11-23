#!/bin/bash
# netem_off.sh가 pf/dummynet을 정말 원래 상태로 되돌리는지 검증한다.
#
#   sudo scripts/netem_check.sh
#
# 순서: 스냅샷(before) → on → 실제로 바뀌었는지 확인 → off → 스냅샷(after) → diff
#       → off를 한 번 더 실행(멱등성) → 스냅샷(after2) → diff
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
source "$DIR/netem_lib.sh"
require_root "$@"

[[ -f $STATE ]] && die "이미 켜져 있습니다. 먼저 sudo scripts/netem_off.sh 를 실행하세요"

OUT="$(mktemp -d /tmp/packetlab-netem-check.XXXXXX)"
chmod 755 "$OUT"
fail=0
pass() { echo "  [통과] $*"; }
bad()  { echo "  [실패] $*"; fail=1; }

# 검증 도중 어디서 멈추든 끝나면 반드시 off를 실행한다
trap '[[ -f $STATE ]] && "$DIR/netem_off.sh" >/dev/null 2>&1' EXIT

echo "1) 원래 상태 저장"
snapshot > "$OUT/before.txt"

echo "2) netem_on.sh 실행"
if "$DIR/netem_on.sh" --loss 0.1 --delay 20 > "$OUT/on.log" 2>&1; then
    pass "netem_on.sh 종료 코드 0"
else
    bad "netem_on.sh 실패:"; sed 's/^/      /' "$OUT/on.log"
fi
snapshot > "$OUT/during.txt"

echo "3) 켜진 상태 확인"
pfctl -s info 2>/dev/null | grep -q '^Status: Enabled' && pass "pf 켜짐" || bad "pf가 켜지지 않음"
dnctl list 2>/dev/null | grep -qE "^0*${PIPE}:" && pass "pipe $PIPE 존재" || bad "pipe $PIPE 없음"
anchor_rules="$(pfctl -a "$ANCHOR" -s dummynet 2>/dev/null)"
grep -q "$TCP_PORT" <<<"$anchor_rules" && pass "TCP $TCP_PORT 규칙 존재" || bad "TCP 규칙 없음"
grep -q "$UDP_PORT" <<<"$anchor_rules" && pass "UDP $UDP_PORT 규칙 존재" || bad "UDP 규칙 없음"
[[ -f $STATE ]] && pass "토큰 저장됨" || bad "상태 파일 없음"
if diff -q "$OUT/before.txt" "$OUT/during.txt" >/dev/null; then
    bad "on 전후 스냅샷이 같음 (스냅샷이 변화를 잡지 못함)"
else
    pass "on 전후 스냅샷이 다름"
fi

echo "4) netem_off.sh 실행 후 원래 상태와 비교"
"$DIR/netem_off.sh" > "$OUT/off1.log" 2>&1 && pass "netem_off.sh 종료 코드 0" \
    || { bad "netem_off.sh 실패:"; sed 's/^/      /' "$OUT/off1.log"; }
snapshot > "$OUT/after.txt"
if diff -u "$OUT/before.txt" "$OUT/after.txt" > "$OUT/diff1.txt"; then
    pass "before == after"
else
    bad "원래 상태와 다름:"; sed 's/^/      /' "$OUT/diff1.txt"
fi
[[ ! -f $STATE ]] && pass "상태 파일 삭제됨" || bad "상태 파일이 남아 있음"

echo "5) netem_off.sh를 한 번 더 실행 (멱등성)"
"$DIR/netem_off.sh" > "$OUT/off2.log" 2>&1 && pass "두 번째 실행도 종료 코드 0" \
    || { bad "두 번째 실행 실패:"; sed 's/^/      /' "$OUT/off2.log"; }
snapshot > "$OUT/after2.txt"
if diff -u "$OUT/before.txt" "$OUT/after2.txt" > "$OUT/diff2.txt"; then
    pass "before == after2"
else
    bad "두 번째 실행 후 상태가 다름:"; sed 's/^/      /' "$OUT/diff2.txt"
fi

chmod 644 "$OUT"/*
echo
echo "스냅샷 파일: $OUT"
if [[ $fail -eq 0 ]]; then
    echo "결과: 통과 — netem_off.sh가 pf/dummynet을 원래 상태로 되돌립니다"
else
    echo "결과: 실패 — 위 [실패] 항목을 확인하세요"
fi
exit $fail
