#!/bin/bash
# 시스템 전체 TCP 재전송 세그먼트 누적 수를 출력한다 (교차 검증용).
#
#   sudo scripts/netstat_retrans.sh
#
# 실험 전후에 한 번씩 실행해서 차이를 보면, 그 사이에 일어난 재전송 수를 알 수 있다.
# 시스템 전체 합계라서 다른 앱의 재전송도 섞인다.
# 이 맥에서는 sudo 없이 실행하면 0만 나온다.
set -euo pipefail
[[ $EUID -eq 0 ]] || echo "warning: without sudo this may print 0" >&2
netstat -s -p tcp | awk '/data packets? \(.*\) retransmitted/ {print $1; found=1; exit} END {exit !found}'
