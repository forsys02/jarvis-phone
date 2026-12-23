# 자비스 폰 릴레이 (단계1)

Muse ↔ 폰(APK) 사이 작업 큐. 폰이 밖으로 폴링하는 아웃바운드 방식이라
폰에 인바운드 포트를 열지 않는다. Python 표준 라이브러리만 쓴다.

릴레이는 공용 서버가 아니다. 각자 자기 Muse가 자기 VM의 홈 폴더 아래에
설치하고, 폰이 닿을 HTTPS URL을 준비한다. VM 교체 후에는 같은 데이터 파일로
다시 띄운다.

## 실행

```bash
RELAY_PORT=8787 RELAY_DATA=./relay_data.json python3 relay.py
```

| 환경변수 | 기본값 | 뜻 |
|---|---|---|
| `RELAY_HOST` | `127.0.0.1` | 바인드 주소 (외부 공개 시 리버스 프록시 뒤에 둘 것) |
| `RELAY_PORT` | `8787` | 포트 |
| `RELAY_DATA` | `relay_data.json` | JSON 영속 파일 (토큰은 해시만 저장) |
| `RELAY_PAIR_TTL` | `600` | 페어링 코드 유효 시간(초) |
| `RELAY_TASK_TTL` | `600` | 작업 기본 만료(초) |
| `RELAY_ADMIN_TOKEN` | (없음) | 설정 시 코드 발급에 이 Bearer 필요, 없으면 코드 발급은 루프백 전용 |
| `RELAY_RESULT_TTL` | `3600` | 완료 결과 보관 상한(초). Muse가 읽으면 즉시 삭제 |

## API

인증은 `Authorization: Bearer <token>` 헤더.

| 메서드/경로 | 주체 | 설명 |
|---|---|---|
| `GET /health` | - | `{ok, version, pairs, queued}` |
| `POST /pair/new {relay_url}` | Muse/공간 | `{pair_id, code, muse_token, expires_at, pairing_link, pairing_text}` 발급. 관리자 전용(루프백 또는 RELAY_ADMIN_TOKEN), 공개 금지. 사용자에게는 URL·코드 따로 주지 말고 pairing_link 하나를 탭 링크+복사 가능한 코드블록/복사 버튼으로 준다 |
| `POST /pair/claim` | 폰 | `{code, device}` → `{pair_id, device_token, device}`. 코드는 1회용·만료, 같은 IP 10분 10회 실패 시 429 |
| `POST /tasks` | Muse | 작업 등록. `idempotency_key` 같으면 같은 작업 반환(중복 실행 방지) |
| `GET /tasks/next?timeout=5` | 폰 | 다음 작업 롱폴링(최대 10초), 없으면 `204` |
| `POST /tasks/{id}/result` | 폰 | `{ok, result}` 결과 보고. 재보고는 멱등 |
| `GET /tasks/{id}` | Muse | 작업 상태/결과 조회. 완료 결과를 읽으면 릴레이에서 화면 내용 삭제 |

작업 본문 예:

```json
{
  "action": "snapshot",
  "target_package": "com.example.app",
  "payload": {},
  "idempotency_key": "2026-12-23-snapshot-1",
  "ttl_seconds": 600
}
```

상태 전이: `queued → delivered → done|failed`, 만료 시 `expired`
(만료된 작업은 폰에 전달되지 않고 결과도 받지 않는다 — 늦은 실행 방지).

## 위험 가드 (단계1, 해제 불가)

- 허용 액션은 `snapshot`/`tap`/`type`/`scroll`/`wait`/`wait_text`/`back`/`home`/`open_app`/`deep_link`/`batch` 뿐이다. 셸 등 그 외 액션은 `403`. `type` payload는 `{"value":"안녕"}`(선택 `target`/`label`/`hint`, `clear`)이며 비밀번호 칸·위험 라벨 칸은 `403`, 값 누락/2000자 초과는 `400`. `batch` steps는 최대 20·중첩 금지·snapshot 최대 2, 단계마다 같은 가드 적용.
- `tap` 대상 라벨에 구매/결제/삭제/송금/이체/비밀번호/인증번호
  (영문 purchase/payment/delete/transfer/password 등 포함)가 있으면 `403`.
- `payload.is_password=true` 인 탭은 `403`.
- 가드를 푸는 플래그는 없다. 구매·결제·비밀번호는 항상 사용자가 직접 한다.

## 보안 메모

- `muse_token`/`device_token`/페어링 코드는 평문으로 저장하지 않는다(SHA-256 해시만).
- 토큰은 발급 응답에서 한 번만 보인다. 잃어버리면 새로 페어링한다.
- 외부에 열 때는 HTTPS 리버스 프록시 뒤에 두고, 릴레이 자체 포트는 닫는다.
- 단계1은 내용 암호화(E2E) 전 단계다. 민감 정보·비밀번호·토큰을
  작업 payload에 넣지 않는다.

- 터널은 하나로 고정한다: ① 내 도메인 HTTPS 리버스 프록시(VM에서 TLS 종료) ② 내 도메인 네임드 터널 ③ 무료 퀵터널 `localhost.run`(`lhr.life`) 하나만. 업체를 바꾸면 사이트 정보 공유 카드가 도메인마다 새로 뜨고 주소도 바뀔 수 있으므로, 변경 이유와 새 도메인을 먼저 알리고 승인받는다.
- 고정 주소가 기본이다. 퀵터널 주소가 바뀌면 공간 상태 카드에 현재 URL·변경 여부·health·복사 버튼을 보여주고 폰 재입력을 안내한다.
- E2E가 아니므로 릴레이 VM은 평문을 보고, 제3자 터널 제공자는 TLS 종료 지점에서 작업·결과를 볼 수 있다. 장기 사용은 VM에서 TLS가 종료되는 내 도메인 주소를 쓴다.
- 키워드 가드는 라벨 기반이라 아이콘·이미지 버튼과 다른 표현을 놓칠 수 있다. 승인 카드의 대상 앱·라벨 확인과 중지 버튼이 함께 있어야 한다.

## 테스트

```bash
python3 -m unittest test_relay -v
```

실제 HTTP 서버를 띄워 페어링→작업→결과 왕복, 멱등키, 코드 1회용,
위험 가드, 토큰 해시 저장을 검증한다.
- 루틴(0.3.0): `routine_create/list/delete/set_enabled/run` 작업과 시스템 액션
  (`wifi_on/off` 등, `youtube_play`, `notify`)을 허용한다. 루틴 단계는
  작성 시 검증(시각/요일/액션 허용목록/위험 단계 거부)한다.
- 체크포인트: 폰이 `POST /checkpoints`(device)로 snapshot+질문을 올리고,
  Muse가 `GET /checkpoints`로 보고 `POST /checkpoints/{id}/decision`
  (continue/branch/stop/ask_user)으로 답한다. 폰은 `GET /checkpoints/{id}`로
  판단을 받아 이어 실행한다. snapshot은 판단 후 릴레이에서 지운다.
