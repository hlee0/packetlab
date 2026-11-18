# PacketLab
컴퓨터네트워크 과제: TCP와 UDP의 동작 차이를 실시간으로 비교·시각화하는 도구.

## 규칙
- 백엔드 소켓 통신은 Python 표준 socket/asyncio로 직접 구현 (HTTP 라이브러리로 대체 금지)
- 코드에 TCP/UDP 관련 동작(연결 수립, 재전송, 유실 등)이 일어나는 곳에 한국어 주석으로 설명
- 기능 하나 완성할 때마다 테스트 후 커밋
- 나는 학생이라 코드를 이해해야 함: 새 개념이 나오면 짧게 설명해줘
- 예외: 대시보드 HTTP만은 일정이 밀리면 http.server로 교체 가능 (docs/DESIGN.md 4절)
- 단계마다 docs/ai-log.md에 요청 / 한 일 / 배운 점을 짧게 기록
- 설계는 docs/DESIGN.md 참고
