# PacketLab 설계

TCP와 UDP로 같은 패킷 흐름을 동시에 보내고, 손실/지연을 주입했을 때 두 프로토콜이 어떻게 다르게 반응하는지 실시간으로 보여준다.

**핵심 메시지:** 손실을 넣으면 UDP는 손실률이 그대로 드러나고, TCP는 손실률 0%를 유지하는 대신 **재전송 횟수와 지연 스파이크**가 늘어난다. 즉 TCP는 손실을 재전송으로 숨긴다.

## 1. 구조와 포트

모든 프로세스는 맥 한 대(localhost)에서 실행한다.

```
sender.py ──TCP :9001──▶ ┌ server.py (asyncio 루프 1개) ┐ ──HTTP/SSE :8080──▶ 브라우저 대시보드
          ──UDP :9002──▶ │  TCP 수신 / UDP 수신          │
          ──UDP :9003──▶ │  제어 채널 (재전송 카운터)      │
                         │  stats 집계 / 대시보드 서버     │
                         └──────────────────────────────┘
```

**브라우저 중심 사용 (2026-11-25 결정):** 대시보드에 "실험 시작" 버튼을 둔다. 버튼을 누르면 server 프로세스가 같은 asyncio 루프 안에서 sender 코드(`send_both` 등)를 실행한다. 패킷은 여전히 lo0의 9001/9002 포트를 지나므로 손실/지연 주입이 그대로 적용된다. 터미널은 server 실행과 netem(sudo)에만 쓴다. `sender.py` CLI도 그대로 남긴다.

| 포트 | 용도 | 손실/지연 주입 대상? |
|---|---|---|
| 9001/tcp | 데이터 (TCP) | O |
| 9002/udp | 데이터 (UDP) | O |
| 9003/udp | 제어: sender가 TCP 재전송 카운터를 200ms마다 보고 (JSON) | X (항상 깨끗해야 함) |
| 8080/tcp | 대시보드 HTTP + SSE | X |
| 9101/9102 | (대안) proxy.py | — |

- sender는 같은 seq 흐름을 TCP와 UDP로 동시에 보낸다. TCP 소켓에는 `TCP_NODELAY`를 켜서 Nagle 알고리즘을 끈다.

## 2. 패킷 포맷

`struct` 형식은 `"!HBBIQH"`, 헤더는 18바이트이며 네트워크 바이트 순서(빅엔디언)를 쓴다.

| 필드 | 크기 | 내용 |
|---|---|---|
| magic | 2B | `0x504C` ("PL") |
| version | 1B | 1 |
| proto | 1B | 0=TCP, 1=UDP |
| seq | 4B | 시퀀스 번호 (uint32) |
| send_ts_ns | 8B | `time.time_ns()` 송신 시각 |
| payload_len | 2B | 뒤따르는 패딩 길이 |
| payload | N B | 패딩. 패킷 전체가 1200B 이하가 되도록 제한 |

- **TCP:** 바이트 스트림이라 메시지 경계가 없다. 헤더 18B를 읽고, 이어서 `payload_len`만큼 읽는다 (`readexactly`).
- **UDP:** 데이터그램 1개가 패킷 1개다. 데이터그램 길이가 `18 + payload_len`과 정확히 같아야 한다.

## 3. 측정 지표

| 지표 | TCP | UDP |
|---|---|---|
| 수신 수 / 처리량 | O | O |
| 손실률 (seq 구멍) | 항상 0% (재전송이 숨김) | O |
| 지연 평균·p95·시계열 | O (재전송 시 스파이크) | O |
| 순서 뒤바뀜 | 없음 (TCP가 순서 보장) | O |
| 지터 (RFC 3550) | O | O |
| **재전송 패킷 수 (필수)** | O | 해당 없음 |

### TCP 재전송 카운터 (필수 기능)

2026-11-18 이 맥(Darwin 23)에서 확인한 결과, `netstat -s -p tcp`를 sudo 없이 실행하면 모든 카운터가 0으로 나온다. 그래서 출처를 두 가지로 둔다.

1. **주 출처: 소켓별 `getsockopt(IPPROTO_TCP, TCP_CONNECTION_INFO)`**
   - sudo가 필요 없고, 우리 TCP 연결 하나의 값만 정확히 얻을 수 있다.
   - `tcpi_txretransmitpackets` 필드를 읽는다. 112바이트 구조체를 `"=4B13I7Q"`로 파싱하며, 이 맥에서 동작을 확인했다.
   - sender가 이 값을 9003/udp로 server에 보고하고, server가 대시보드에 표시한다.
2. **교차 검증: `sudo netstat -s -p tcp`의 "data packets retransmitted" 실험 전후 차이**
   - 실험 스크립트에서 측정해 보고서 표에 넣는다.
   - 시스템 전체 카운터라서 다른 앱의 트래픽이 섞일 수 있다.

## 4. 대시보드 HTTP: 직접 구현 + http.server 대체 가능 구조

HTTP를 처리하는 부분과 대시보드 로직을 분리한다.

```
dashboard_core.py   # 전송 방식과 무관: 라우팅 표, 정적 파일 로딩, stats 스냅샷→SSE 메시지 문자열
http_raw.py         # 기본: asyncio.start_server로 요청 줄/헤더를 직접 파싱, SSE 스트리밍
http_fallback.py    # 대안: http.server.ThreadingHTTPServer (별도 스레드)
server.py --http raw|stdlib
experiment.py       # "실험 시작" 버튼: 파라미터 검증 + server 루프에서 sender 실행 (스레드 안전)
```

| 경로 | 메서드 | 내용 |
|---|---|---|
| `/` , `/app.js` | GET | 정적 파일 (`web/`, 고정 목록만 제공) |
| `/api/stats` | GET | 현재 stats 스냅샷 JSON |
| `/api/run` | GET / POST | 실험 상태 조회 / 실험 시작 (JSON 본문, 실행 중이면 409) |
| `/events` | GET | SSE: 0.25초마다 stats + 새 지연 샘플(seq, ms) + 실험 상태 |

- `POST /api/run`은 `Content-Type: application/json`만 받는다. 다른 웹사이트가 폼으로 몰래 실험을 시작시키는 것(CSRF)을 막기 위해서다. JSON 요청은 브라우저가 먼저 CORS 확인(preflight)을 보내는데, 우리 서버는 그것을 허용하지 않는다.
- 대시보드는 127.0.0.1에만 bind한다. 그래프는 외부 라이브러리 없이 canvas로 직접 그린다 (발표장이 오프라인이어도 동작).

- stats는 `snapshot()`이 락을 잡고 dict 복사본을 돌려주게 만든다. 그러면 fallback 스레드에서 읽어도 안전하다.
- **전환 기준:** 11/27 저녁까지 raw 구현으로 SSE 갱신이 안정적으로 동작하지 않으면 stdlib로 바꾼다. 이 예외는 대시보드에만 적용하고, TCP/UDP 데이터 경로는 계속 socket/asyncio를 쓴다.

## 5. 손실/지연 주입 (macOS)

### 주 방법: dummynet (`dnctl` + `pfctl` 하위 anchor)

**메인 룰셋은 건드리지 않는다** (2026-11-23 변경).
- macOS 기본 `/etc/pf.conf`는 부팅할 때 자동으로 로드되고, 안에 `dummynet-anchor "com.apple/*"`가 들어 있다.
- 같은 파일 주석에 "메인 룰셋을 flush하지 말 것"이라고 적혀 있다.
- 그래서 우리 규칙은 와일드카드가 평가하는 하위 anchor `com.apple/packetlab`에만 넣는다.

```
netem_on.sh  --loss 0.05 --delay 50 --target both|tcp|udp
  1) 메인 룰셋에 dummynet-anchor "com.apple/*"가 있는지 확인 (없으면 중단)
  2) dnctl pipe 9000 config delay .. plr ..
  3) anchor com.apple/packetlab에 "dummynet in quick on lo0 proto {tcp,udp} ... port {9001,9002} pipe 9000" 로드
  4) (처음 켤 때만) pfctl -E → 반환된 토큰을 /var/run/packetlab-netem.state에 저장
netem_off.sh   (여러 번 실행해도 안전)
  1) anchor에 빈 룰셋 로드 + -F dummynet   (우리 규칙만 제거)
  2) dnctl pipe delete 9000                (우리 pipe만 제거, 다른 pipe는 그대로)
  3) pfctl -X <토큰>                        (우리가 켠 참조만 반납)
```

`pfctl -E`와 `-X`는 참조 카운트 방식이다. 그래서 시스템이 원래 pf를 켜 두었다면 그 상태를 건드리지 않는다.

### netem_off.sh 검증 절차 (마일스톤 4)

sudo는 사용자가 터미널에서 직접 실행한다. 이 절차를 `scripts/netem_check.sh`로 만들었다.

1. `snapshot before`: 다음 출력을 파일로 저장한다. 카운터나 가동 시간처럼 저절로 바뀌는 값은 뺀다.
   - pf 상태 (Enabled/Disabled)
   - enable 참조 목록 (`pfctl -s References`)
   - 메인 룰셋: `pfctl -s rules`, `-s nat`, `-s dummynet`
   - com.apple 하위 anchor 목록과 우리 anchor의 규칙
   - `dnctl list`
2. `netem_on.sh`를 실행한 뒤, 상태가 **실제로 바뀌었는지** 확인한다 (pipe와 anchor 규칙이 존재해야 함).
3. `netem_off.sh`를 실행한 뒤 `snapshot after`를 저장한다.
4. `diff before after`가 비어 있어야 통과다.
5. 기능 확인: 손실 주입 없이 UDP 1000개를 보냈을 때 손실 0%여야 한다.
6. 예외 경로: on 도중 실패하거나, off를 두 번 실행해도 오류 없이 원래 상태로 돌아와야 한다 (멱등성).

### 대안

- **proxy.py:** 애플리케이션 레벨 proxy로, UDP의 손실과 지연을 줄 수 있다. TCP는 proxy에서 연결이 끊기는 구조라 손실을 주면 재전송 대신 스트림 깨짐이 일어난다. 그래서 TCP에는 지연만 줄 수 있다.
- **Network Link Conditioner:** 루프백에 적용되는지 불확실해서 참고용으로만 둔다.

## 6. 디렉터리

```
packetlab/   protocol.py tcp_receiver.py udp_receiver.py control.py stats.py server.py sender.py experiment.py dashboard_core.py http_raw.py http_fallback.py proxy.py tcpinfo.py
web/         index.html app.js
scripts/     netem_lib.sh netem_on.sh netem_off.sh netem_check.sh netstat_retrans.sh
tests/       pytest
docs/        DESIGN.md ai-log.md
```

## 7. 마일스톤 (2026-11-18 ~ 12-01)

각 단계는 테스트 → 커밋 → `docs/ai-log.md` 기록 순서로 마무리한다.

| # | 기간 | 내용 | 완료 기준 |
|---|---|---|---|
| 1 | 11/18–19 | `protocol.py` | pack/unpack 왕복, 바이트 배치, 잘못된 입력 거부 테스트 |
| 2 | 11/20–21 | TCP 수신 + sender(TCP) | 1000개 순서대로 수신, 붙은/쪼개진 패킷 프레이밍 테스트 |
| 3 | 11/22–23 | UDP 수신 + sender(UDP) + `stats.py` | 손실·순서 뒤바뀜·지터 단위 테스트 |
| 4 | 11/24–25 | 손실 주입 + **재전송 카운터** | netem 스크립트와 off 검증 통과, `tcpinfo.py`로 재전송 수 증가 확인, sudo netstat 교차 검증 |
| 5 | 11/26–28 | 대시보드 (raw HTTP/SSE) + 실험 시작 버튼 | 지연 그래프, 손실률, **TCP 재전송 수** 실시간 표시, 브라우저에서 실험 시작. 11/27 판정 후 필요하면 stdlib로 전환 |
| 6 | 11/29–30 | 실험 | 손실 0/1/5/10% × 지연 0/50ms 결과 캡처 |
| 7 | 12/01 | **README + GitHub 공개** | 실행 방법·스크린샷·실험 결과가 담긴 README. 공개 전에 개인정보·비밀값 점검. 저장소 생성과 push는 사용자 확인 후 진행 |
