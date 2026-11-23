# netem_*.sh 공용 설정과 함수. 직접 실행하지 말고 source해서 쓴다.
#
# 설계 원칙: 메인 pf 룰셋은 절대 건드리지 않는다.
#   macOS 기본 /etc/pf.conf에는 'dummynet-anchor "com.apple/*"'가 들어 있다.
#   '*'는 com.apple 아래의 모든 하위 anchor를 평가하라는 뜻이다.
#   그래서 우리 규칙은 하위 anchor인 com.apple/packetlab에만 넣고,
#   끌 때는 그 anchor만 비운다.
#   /etc/pf.conf 주석에도 "메인 룰셋을 flush하지 말 것"이라고 적혀 있다.

ANCHOR="com.apple/packetlab"
PIPE=9000                              # dummynet pipe 번호 (다른 도구와 겹치지 않게 큰 수)
STATE="/var/run/packetlab-netem.state" # pfctl -E가 준 토큰을 저장하는 파일
TCP_PORT="${TCP_PORT:-9001}"
UDP_PORT="${UDP_PORT:-9002}"
# 제어 채널(9003)과 대시보드(8080)는 손실 주입 대상에서 뺀다

die() { echo "오류: $*" >&2; exit 1; }

require_root() {
    [[ $EUID -eq 0 ]] || die "root 권한이 필요합니다. sudo $0 $* 로 실행하세요"
}

# 비교용 pf/dummynet 상태 스냅샷.
# 카운터나 가동 시간처럼 저절로 바뀌는 값은 빼고 "설정"만 출력한다.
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
