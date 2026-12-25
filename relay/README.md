# 냥손 자비스 릴레이

기능 카탈로그: 관리자 토큰 Bearer로 조회한 `GET /health`의 `capabilities`에 화면/시스템/루틴/page2 부스터 액션·payload·제한·속도 규칙·가드·미지원이 전부 들어 있다. 관제 Muse는 작업 전 이걸 읽는다.

현재 릴레이 버전 — 릴레이 **0.10.60** · 관제 공간 안내 **0.10.72** · 프로토콜 **1.0** (`versions.json` 원본, `tools/sync_versions.py` 전파. health로 공간 업데이트 버튼에 제공)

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
| `RELAY_PUBLIC_URL` | (없음) | 공개 HTTPS 릴레이 주소 (pairing_link 기본값) |
| `RELAY_RENDEZVOUS_URL` | (없음) | 명시 랑데부 포인터 URL(구버전 호환). 없으면 비콘 칸 주소가 기본값 |
| `RELAY_BOARD` | `1` | 랑데부 비콘(Firebase) 사용. `0`이면 끈다 |
| `RELAY_BOARD_URL` | nyangson-board RTDB | 랑데부 비콘 데이터베이스 주소 |
| `RELAY_BOARD_API_KEY` | 내장 공개 키 | Firebase 웹 API 키(공개 식별자) |
| `RELAY_AUTOUPDATE` | `1` | 릴레이 자체 업데이트. `0`이면 끈다 |
| `RELAY_AUTOUPDATE_INTERVAL` | `21600` | 자동 업데이트 확인 주기(초) |
| `RELAY_AUTOUPDATE_INITIAL_DELAY` | `20` | 부팅 후 첫 확인까지(초) |
| `RELAY_UPDATE_MANIFEST_URL` | 공식 Pages MANIFEST | 자동 업데이트가 따를 MANIFEST |
| `RELAY_PROXY_FILE` | `~/.config/nyangson/proxy.env` | 프록시 자동 챙김 파일(600). bootstrap/keepalive가 에이전트 환경 프록시를 기록하고 릴레이 재시도가 먼저 읽는다. 값 로그 금지 |

## API

인증은 `Authorization: Bearer <token>` 헤더.

| 메서드/경로 | 주체 | 설명 |
|---|---|---|
| `GET /health` | -/관리자 | 무인증(또는 틀린 토큰)은 `{ok, version, relay_version, protocol_version, lite}`만 반환한다. 관리자 토큰 Bearer가 맞을 때만 상세: 버전 구성요소·`online_devices`·`paired_devices`·`offline_devices`·`pending_pairs`·`last_pair_created_at`·`last_pair_claimed_at`·`device_summary`·`autoupdate`·`update_manifest_url`·`pairs`·`queued`·capabilities·board·supervisor·public_url·safeguards. 관리자 토큰을 터널 너머 공개 주소로 보내지 말고 로컬 주소+토큰 파일(`~/.config/nyangson/admin-token`)로 조회한다 |
| `GET /health?lite=1` | -/관리자 | 무인증은 최소 필드(`lite: true`)만. 관리자 토큰이 맞을 때만 lite 상세(capabilities 제외: 버전·온라인·device_summary·public_url·board·supervisor·autoupdate·pending_pairs·last_pair_*). 감독자·keepalive·광고 루프의 공개 주소 확인은 ok/버전만으로 판정한다 |
| `GET /control/ui` | 관리자 토큰 필수 | 관제 UI 본체 HTML(얇은 껍데기 방식, UI 버전=릴레이 버전). Space 껍데기 백엔드가 관리자 토큰으로 로컬 조회해 iframe 없이 같은 문서에 직접 렌더링(참조 구현 docs/control-shell-reference.tsx). 루프백만으로는 안 열리고 공개 프록시 허용목록 금지 |
| `GET /control/state` | 관리자 토큰 필수 | 관제 상태 카드용 lite 상태+`control_ui` 정보 |
| `POST /control/action` | 관리자 토큰 필수 | 관제 버튼 중계 허용목록(`state/pair_new/pairs_cleanup/autoupdate_check/rendezvous_publish`). `pair_new` 응답에서 `muse_token` 제거 |
| 폰 수 규칙 | - | '연결된 폰'은 `online_devices`만. `pairs`/`paired_devices`는 누적 기록이라 연결 수로 표시 금지. 만료된 미claim 코드는 집계 때 정리 |
| `POST /hello` | 폰 | 광고 패킷 `{apk_version, version_code, accessibility_enabled, desired_on, service_running}`. E2E 봉투로 보내면(direction=`hello`) 응답도 봉투다. 업데이트 후 실행·앱 열기·활성화 버튼 터치·접근성 변경·서비스 시작 때 폰이 스스로 보낸다. 공개 프록시 허용목록에 기기 토큰 엔드포인트로 열 것(pair/new·status는 금지) |
| `GET /status` | 관리자 | 폰별 마지막 접속·온라인·보고된 앱 버전·자동 업데이트 상태·`pending_pairs`·`last_pair_created_at`·`last_pair_claimed_at`. 관리자 전용, 공개 금지 |
| `GET /pairs` | 관리자 | 페어링 목록 `[{pair_id, device, claimed_at, created_at, last_seen, last_seen_at, online, pending, code_expires_at}]` + `pending_pairs`·`last_pair_created_at`·`last_pair_claimed_at`. 토큰·비밀 해시는 없음 |
| `POST /pairs/cleanup` | 관리자 | 만료된 미claim 페어링 + 마지막 접속(`last_seen_at`, 없으면 claimed/created) 90일 초과 페어링 삭제. `{ok, deleted, deleted_pair_ids}` 반환 |
| `POST /pair/revoke` | 폰/관리자 | 기기 토큰이면 자기 페어링, 관리자 토큰+`{pair_id}`면 해당 페어링을 폐기한다. 페어링·비밀(rendezvous_secret/board refresh)·대기 작업·체크포인트 전부 삭제. `{ok, revoked}` |
| `POST /pair/rotate` | 폰 | 새 `device_token`과 새 `rendezvous_secret`을 발급하고 옛 토큰 해시·옛 비밀을 즉시 교체한다. `{ok, pair_id, device_token, rendezvous_secret, rendezvous_url}`. `X-Nyangson-E2E: 1` 헤더면 옛 비밀로 암호화한 봉투(direction=`hello`, 옛 비밀)로 응답한다. 폰은 새 토큰·비밀을 저장해야 한다(옛 비콘은 새 비밀로 재송출됨) |
| `POST /pair/new {relay_url, rendezvous_url}` | Muse/공간 | `{pair_id, code, muse_token, expires_at, pairing_link, pairing_text}` 발급. 관리자 전용(루프백 또는 RELAY_ADMIN_TOKEN), 공개 금지. 사용자에게는 URL·코드 따로 주지 말고 pairing_link 하나를 탭 링크+복사 가능한 코드블록/복사 버튼으로 준다 |
| `POST /pair/claim` | 폰 | `{code, device}` → `{pair_id, device_token, device, rendezvous_secret, rendezvous_url}`. 코드는 1회용·만료, 같은 IP 10분 10회 실패 시 429. `{code, device, e2e_claim: 1}`이면 pairing_link의 일회성 `s` 비밀로 암호화한 E2E 봉투로 응답한다(아래 규격). `s`가 없는 옛 페어링에 e2e_claim을 보내면 평문 폴백 없이 `400 e2e_claim_unavailable` |
| `POST /rendezvous/pointer {relay_url, pair_id?}` | Muse | 서명된 랑데부 포인터 JSON 발급 + 랑데부 비콘 동시 송출(같은 seq). 관리자 전용(루프백 또는 RELAY_ADMIN_TOKEN), 공개 금지 |
| `POST /rendezvous/publish {relay_url}` | Muse | 모든 페어링의 랑데부 비콘 재송출(keepalive용). 관리자 전용, 공개 금지. CLI는 `relay.py --publish-board <공개 주소>` |
| `POST /tasks` | Muse | 작업 등록. `idempotency_key` 같으면 같은 작업 반환(중복 실행 방지) |
| `GET /tasks/next?timeout=5` | 폰 | 다음 작업 롱폴링(최대 10초), 없으면 `204`. `X-Nyangson-E2E: 1` 헤더면 작업 응답이 E2E 봉투(direction=`task`)다 |
| `POST /tasks/{id}/result` | 폰 | `{ok, result}` 결과 보고. 재보고는 멱등. E2E 봉투(direction=`result`)로 보내면 복호화해 저장하고 응답도 봉투다. 복호화 실패·E2E 헤더인데 평문이면 `400`, 평문 폴백 없음 |
| `GET /tasks/{id}?timeout=10` | Muse | 작업 상태/결과 롱폴링(조건변수, 짧게 폴링 금지). 완료 결과를 읽으면 릴레이에서 화면 내용 삭제 |
| `GET /checkpoints?timeout=10` · `GET /checkpoints/{id}?timeout=5` | Muse/폰 | 체크포인트·판단 롱폴링 |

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

## E2E 봉투 규격 (터널 구간 평문 방지)

ChaCha20-Poly1305(RFC 8439) 봉투로 작업·결과·hello·claim 응답을
암호화해 터널 제공자가 TLS 종료 지점에서 평문을 못 보게 한다.
릴레이 VM 자체는 복호화하므로 릴레이 운영자(Muse)에게는 평문이다.

- 봉투: `{"e2e": 1, "nonce": "<base64 12바이트>", "ct": "<base64>"}`
  `ct`는 암호문 뒤에 16바이트 Poly1305 태그가 붙은 값이다.
  claim 봉투만 `"pair_id"` 필드를 함께 싣는다(폰이 AAD를 만들 수
  있게. pair_id는 비밀이 아니다).
- 평문: 원래 JSON 객체를 `ensure_ascii=False`,
  `separators=(",", ":")`로 직렬화한 UTF-8 바이트.
- 키: `SHA256(secret_bytes + b"nyangson-e2e-v1")` (32바이트).
  - task/result/hello: `secret_bytes`는 `rendezvous_secret`
    (64자 hex)을 디코드한 32바이트.
  - claim: `secret_bytes`는 `SHA256(pairing_secret UTF-8)` 원본
    32바이트. pairing_secret은 pairing_link의 `&s=` 파라미터 값이고
    릴레이는 그 해시만 저장한다. 폰은 s 값에서 같은 해시를 계산한다.
- AAD: `(pair_id + "|" + direction)` UTF-8. direction은
  `task`(릴레이→폰 작업), `result`(폰→릴레이 결과와 그 응답),
  `hello`(폰 hello와 그 응답, rotate 응답도 옛 rendezvous_secret으로
  이 방향을 쓴다), `claim`(claim 응답) 중 하나.
- 적용: 폰이 `X-Nyangson-E2E: 1` 헤더로 `GET /tasks/next`를 폴링하면
  작업 응답이 봉투다(작업 없으면 그대로 `204`). 결과·hello는 봉투
  본문으로 보내고 응답도 봉투다. claim은 본문에 `e2e_claim: 1`을
  실으면(값 자체가 아니라 사용 의사 표시) s 비밀로 응답을 암호화한다.
  rotate는 E2E 헤더가 있으면 옛 비밀로 응답을 암호화한다.
- 복호화 실패는 `400 e2e_decrypt_failed`, E2E를 요청했는데 비밀이
  없으면 `409 e2e_secret_missing`. 어느 경우도 평문으로 폴백하지
  않는다. 헤더·봉투가 없는 옛 폰은 기존 평문 경로를 그대로 쓴다
  (하위호환). 체크포인트 snapshot 업로드/판단은 아직 평문 경로다.

## MANIFEST 서명 (자동업데이트·bootstrap)

MANIFEST.json은 RSA-3072 PKCS#1 v1.5 + SHA-256(RS256)으로 서명된다.
top-level 필드는 하위호환으로 유지하고 `signed_payload_b64`,
`signature_b64`, `signature_alg: "RS256"`,
`signing_key_fingerprint`(공개키 DER SHA256 지문
`25528c1463c93d5620cc378aa59ec54338780c44fd97060206018412a1dcdb1e`)를
추가한다. 서명 대상 payload는 top-level에서 서명 계열 필드
(`signature`/`signature_b64`/`signed_payload_b64`)를 뺀 전체를
`sort_keys`, `separators=(",", ":")`, `ensure_ascii=False`로
직렬화한 바이트이며 `signature_alg`·`signing_key_fingerprint`도
payload 안에 포함된다.

릴레이 자동업데이트와 `bootstrap_relay.py`는 고정된 공개키 모듈러스로
서명을 검증하고, payload 안 값만 신뢰한다(top-level 값이 payload와
다르면 거부). 서명 검증 실패·누락(서명 없는 옛 MANIFEST 포함)이면
교체를 거부한다. 최초 마이그레이션은 bootstrap 경로로 한다.
감독자 동기화 해시(`supervisor_sha256`)와 `bootstrap_sha256`도
서명된 payload 기준이다. 서명은 `tools/sign_manifest.py`
(개인키 기본 `~/.config/nyangson/release-signing-key.pem`),
`tools/sync_versions.py`가 MANIFEST를 바꾸면 낡은 서명을 제거하고
재서명 필요를 출력한다.

자동업데이트 적용 시 `autoupdate_state`에 이전/새 버전·해시
(`previous_version`/`new_version`/`previous_sha256`/`new_sha256`)와
`last_update_at`, 백업 파일명을 기록하고, 재시작 실패 시 백업으로
롤백하며 `rolled_back_at`을 남긴다.

## 보관·정리 정책

- 결과: Muse가 읽으면 즉시 삭제, 안 읽으면 `RELAY_RESULT_TTL`
  (기본 3600초) 뒤 삭제. 완료 작업 기록 자체는 7일 뒤 삭제.
- 체크포인트: snapshot은 판단 후 즉시, pending이어도 1시간 뒤
  snapshot만 삭제하고 pending 24시간/decided 1시간 뒤 기록 삭제.
- 만료된 미claim 페어링은 집계·정리 때 자동 삭제. claim된 페어링은
  `POST /pairs/cleanup`(관리자)으로 90일 무접속 시 정리한다.
- snapshot 등 결과는 저장 전에 마스킹한다: 카드번호(13~19자리 연속
  숫자, 공백/하이픈 구분 포함)는 마지막 4자리만 남기고, 주민번호
  패턴(6자리-7자리)은 뒷자리를 가린다.
- 정리 주기: 릴레이 내장 스레드가 10분마다 `cleanup_once`를 돌린다.
- 공개 주소의 단일 원본은 감독자 상태 파일
  `~/.config/nyangson/relay-state.json`이다. 옛 `tunnel-url.txt`는
  감독자 ensure/init 때 제거한다.


## 위험 가드 (단계1, 해제 불가)

- `GET /health` capabilities는 릴레이가 아는 액션 카탈로그다. 폰에 먼저 들어간 새 일반 액션은 릴레이 업데이트 없이 통과해 APK가 최종 검증하고(없는 액션은 폰이 거부), 셸·코드실행·결제류 이름과 file_/adb_/routine_/booster_ 예약 네임스페이스의 모르는 액션은 `403`이다. 루틴 저장 단계는 아는 액션만 받는다. `type` payload는 `{"value":"안녕"}`(선택 `target`/`label`/`hint`, `clear`)이며 비밀번호 칸·위험 라벨 칸은 `403`, 값 누락/2000자 초과는 `400`. `batch` steps는 최대 50·중첩 금지·observe=diff 기본, 단계마다 같은 가드 적용.
- `tap` 대상 라벨에 구매/결제/삭제/송금/이체/비밀번호/인증번호
  (영문 purchase/payment/delete/transfer/password 등 포함)가 있으면 `403`.
- `payload.is_password=true` 인 탭은 `403`.
- 가드를 푸는 플래그는 없다. 구매·결제·비밀번호는 항상 사용자가 직접 한다.

## 보안 메모

- `muse_token`/`device_token`/페어링 코드는 평문으로 저장하지 않는다(SHA-256 해시만).
- 토큰은 발급 응답에서 한 번만 보인다. 잃어버리면 새로 페어링한다.
- 외부에 열 때는 HTTPS 리버스 프록시 뒤에 두고, 릴레이 자체 포트는 닫는다.
- E2E 봉투를 쓰는 폰은 작업·결과·hello·claim 응답이 터널 구간에서
  암호화된다. 그래도 민감 정보·비밀번호·토큰을 작업 payload에
  넣지 않는다(릴레이 VM에서는 평문이다).

- 주소 기본값은 퀵터널+랑데부 비콘이다(제작자 운영 Firebase, 서명·암호화 비콘만 중계, 익명 계정 자기 칸만 쓰기). 설정·키는 홈 폴더에 둔다.
- VM이 교체돼 퀵터널 주소가 바뀌어도 랑데부 비콘이 새 주소를 알려줘 폰이 스스로 갈아탄다. 공간 상태 카드에 health·비콘 송출 상태를 보여준다.
- E2E 봉투를 쓰면 제3자 터널 제공자는 TLS 종료 지점에서 작업·결과
  평문을 볼 수 없다. 릴레이 VM은 복호화하므로 평문을 본다. 옛 폰의
  평문 경로와 체크포인트 snapshot은 터널 구간에서 평문이다.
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

## 주소 방식은 하나만 — 퀵터널+랑데부 비콘

주소 방식은 퀵터널+랑데부 비콘 하나입니다. 자기 도메인·고정 주소·DDNS 전제 안내는 열외라 뺐습니다. `tools/fixed_relay.py`는 keepalive(릴레이 생존 확인·랑데부 비콘 재송출·프록시 기록)용 내부 도구로만 남고, 사용자 대면 설치 흐름에서는 쓰지 않습니다.

## 랑데부 비콘 (0.7.0 포인터, 랑데부 비콘 기본값) — VM 리셋·주소 변경 자동 재연결

VM 교체로 프로세스가 사라졌다 다시 떠도 `relay_data.json`(홈 폴더)의 페어링은
살아 있습니다. 문제는 퀵터널 주소가 바뀌면 폰이 새 주소를 모른다는 점이라,
제작자 운영 랑데부 비콘 공개 저장소(Firebase RTDB nyangson-board)에 비콘을 붙여 해결합니다.

1. 페어링마다 릴레이가 익명 계정을 만들어 랑데부 비콘 자기 칸
   (`pointers/<uid>`)을 차지합니다. 가입·도메인은 필요 없습니다. 규칙은
   공개 읽기, 쓰기는 자기 칸만, 비콘은 4096자 이하 문자열입니다.
2. `POST /pair/new` 기본 rendezvous_url이 그 칸 주소라 pairing_link에
   포함돼 폰 자동 재연결이 켜집니다. 비콘 저장소가 닿지 않아도 페어링은
   성공합니다. 이미 페어링된 폰은 hello 응답의 rendezvous_url로 켜집니다.
3. 비콘(v2)는 relay_url을 AES-256-GCM으로 암호화하고 HMAC 서명을 붙입니다.
   키는 device_token 해시에서 유도해 릴레이와 폰만 풀 수 있고, 랑데부 비콘
   운영자도 릴레이 주소를 못 봅니다. 작업·결과 데이터는 비콘 저장소를 거치지
   않고 폰↔릴레이 직접 갑니다.
4. 송출 시점: 페어링 claim 후, 주소 변경 시 `POST /rendezvous/pointer`,
   릴레이 시작 시와 6시간마다 낡은 비콘(하루 경과/주소 변경) 재송출,
   keepalive용 `POST /rendezvous/publish`·CLI `--publish-board`,
5. 폰은 폴링 연속 3회 실패 시(백오프 2→4→8→16→30초) 칸을 인증 헤더 없이
   읽어 서명·pair_id·seq 단조 증가·7일 신선도를 검증하고 복호화한 뒤,
   통과할 때만 주소만 교체합니다. 재페어링·탭 0번. 토큰 거부(401) 때도
   포인터로 주소가 실제로 바뀔 때만 계속합니다.
6. 데이터 파일 자체가 사라지면 재페어링이 필요합니다.

## page2 고급 부스터 액션 (0.10.1)

필요한 사람만 여는 선택 기능이다. `booster_status`(읽기 전용) 외에는
사용자가 냥손 앱 page2에서 "고급 부스터 허용"을 켠 경우에만 폰이 실행한다.
릴레이는 enqueue에서 화면 화이트리스트·페어링 코드 6자리·ADB 셸
화이트리스트(메타문자 거부)를 다시 검사한다. 루틴에는
`adb_pair`/`adb_shell`/`adb_grant_self`/`booster_open`을 예약할 수 없다.

| 액션 | payload | 설명 |
|---|---|---|
| `booster_status` | - | 개발자 옵션/무선디버깅/ADB 페어링·접속/자기 권한/Tailscale 설치·VPN·tailnet IP |
| `booster_open` | `{screen}` | device_info/developer/wireless_debug/vpn/tailscale_install/tailscale_app/tailscale_app_info |
| `adb_pair` | `{code}` | 사용자가 본 6자리. mDNS 포트 발견, 코드 저장 안 함 |
| `adb_connect` / `adb_grant_self` | - | 127.0.0.1 자기 adbd 접속 / WRITE_SECURE_SETTINGS 자기 부여 |
| `adb_shell` | `{command}` | 화이트리스트만 (id/getprop/settings/input 숫자 등) |
| `wireless_debug_on/off` | - | 권한 부여 후 직접 토글, 없으면 화면 열고 사람 게이트 |
| `tailscale_on/off` | - | 공개 자동화 인텐트 후 VPN 활성 검증 |

## 자체 업데이트·앱 버전 자동 확인

릴레이는 Muse가 신경 쓰지 않아도 최신으로 붙는다. 부팅 20초 뒤와
30분마다 서명된 MANIFEST를 확인해(서명 검증 실패 시 거부), `relay_version`이 더 새것이고 프로토콜
메이저가 같으며 `relay_sha256` 검증·구문 검사·`relay.py --check` 실행
검사를 통과하고 작업 큐·체크포인트가 비었을 때만 백업
(`relay.py.bak-<옛버전>`) 후 원자 교체하고 스스로 재시작한다. 바쁘면
60초 뒤 재시도하고, 해시 불일치·프로토콜 메이저 변경·다운로드 실패면
옛 파일 그대로 두고 `health.autoupdate.last_result`에 이유를 남긴다.
배포본은 저장소 `docs/relay.py`이며 `tools/sync_versions.py`가
`relay/relay.py`에서 복사하고 해시를 MANIFEST에 기록한다(직접 수정 금지).
자동 업데이트가 없는 옛 릴레이(0.10.3 이하)는 한 줄로 끌어올린다:

```bash
curl -fsSL https://forsys02.github.io/jarvis-phone/bootstrap_relay.py -o /tmp/bootstrap_relay.py
python3 /tmp/bootstrap_relay.py --relay-url <현재 공개 릴레이 주소>
```

부트스트랩은 MANIFEST 서명을 먼저 검증하고(실패 시 교체 거부),
돌고 있는 relay.py를 찾아 해시·`--check` 검증 후 백업·교체·
같은 명령/환경으로 재시작하고, health `relay_version`이 MANIFEST와
일치할 때만 성공한다(실패 시 롤백, `relay_data.json`은 안 건드림).
릴레이가 죽어 프로세스가 없어도 기본 설치 후보 경로
(`~/jarvis-phone-relay/relay.py` 기본 설치 위치,
`~/.config/nyangson/relay.py`, `~/workspace/jarvis-phone-relay/relay.py`,
`~/workspace/nyangson/relay.py`, `~/workspace/jarvis-phone/relay/relay.py`,
`~/nyangson/relay.py`, `~/jarvis-phone/relay/relay.py`, `~/relay.py`;
옆에 `relay_data.json`/`run-relay.sh` 있는 설치본 우선, 다른 위치는
`NYANGSON_RELAY_PATH`로 명시)에서 relay.py를
찾아, 파일이 최신이면 교체 없이 relay.py 옆 `run-relay.sh`(없으면
`python3 relay.py`)로 기동해 health까지 확인하므로 keepalive 한 줄로
죽은 릴레이가 복구된다(2026-12-25 실측 기반). 기동 실패 시 사유·
new_pid·로그 경로가 JSON 출력에 남는다.
설치·업데이트 완료 조건은 이 일치 실측 + 랑데부 비콘이 현재 공개 주소로
송출된 것(관리자 health/status의 board 확인)이다. 무인증 health는
버전만 나오므로 board 확인은 로컬 주소+관리자 토큰으로 한다.

폰 앱 버전·접근성 상태는 냥손이 실행/활성화 터치/접근성 변경 때
`POST /hello` 광고 패킷으로 먼저 알리고, 폴링·결과·체크포인트·페어링
때도 실제 설치 versionName을 `X-Nyangson-Version` 헤더로 보고한다.
릴레이는 이를 마지막 접속·hello 시각과 함께 기록하고, 관제는 관리자
health `device_summary`(상세는 관리자 `GET /status`)의 앱 버전을 MANIFEST
`apk_version`과 자동 대조해 옛것일 때만 다운로드 버튼을 펼친다
(설치 확인은 본인 직접). 옛 릴레이는 /hello가 없어 404를 주며,
냥손 활성화 버튼이 그 사실을 그대로 안내한다.

## 실측·프록시 주의 (2026-12-24)

- 주소 강제 변경 실측 완료: 레드미 APK 0.10.9(22)·릴레이 0.10.10, seq 10
  비콘 송출 성공 직후 기존 터널을 끄자 폰이 탭 없이 새 주소로 갈아탔고
  기존 터널 종료→hello 약 13.7초, 온라인은 0으로 떨어지지 않았다.
- systemd 등 서비스 환경에는 에이전트 환경의 egress 프록시 자격이 없어
  비콘 송출이 URLError로 실패할 수 있다(실측: 서비스에 프록시를 넣자
  송출 성공). 릴레이 0.10.11부터 bootstrap/keepalive가 에이전트 환경
  프록시를 `~/.config/nyangson/proxy.env`(권한 600, 값 로그 금지)에
  기록하고, 비콘/자동업데이트 재시도는 그 파일→`/etc/environment`→
  직접 순으로 시도한다. keepalive cron에
  `bootstrap_relay.py --write-proxy-only`를 함께 걸면 자격 교체에도
  따라간다. `fixed_relay.py ensure`도 같은 파일을 기록한다.

## 퀵터널 감독자 — 랑데부 완전 자동화 (필수)

터널이 죽거나 주소가 회전해도 Muse가 손대지 않게, `tools/tunnel_supervisor.py`를 1분 cron에 건다. 감독자는 터널 생존·공개 URL health를 점검하고, 죽었으면 새 퀵터널을 띄워 새 URL 확보 → `POST /rendezvous/publish`로 릴레이에 현재 공개 주소 등록+랑데부 비콘 송출 → `~/.config/nyangson/relay-state.json` 갱신까지 한큐로 돈다. 릴레이 health는 등록된 `public_url`을 내보내고, 관제 공간 상태 카드는 새로고침마다 상태 파일/health에서 현재 주소를 읽는다(옛 주소 기록 금지, health 실패 시 상태 파일 재읽기+새 주소 재시도 후에만 확인 실패).

```bash
curl -fsSL https://forsys02.github.io/jarvis-phone/tunnel_supervisor.py -o ~/.config/nyangson/tunnel_supervisor.py
python3 ~/.config/nyangson/tunnel_supervisor.py init --force
python3 ~/.config/nyangson/tunnel_supervisor.py install-cron
python3 ~/.config/nyangson/tunnel_supervisor.py ensure
```

설치·업데이트 완료 판정에는 감독자 cron 등록+ensure ok+상태 파일 현재 주소 확인이 포함된다. 멱등·flock 잠금·실패 백오프(최대 10분)·프록시 파일 기록 연동, 로그에 비밀값 없음. ensure 한 번은 전체 50초 예산 안에 반드시 끝나고(단계 타임아웃은 남은 예산에서 배분, 진행 상태는 중간 기록), health 대기 중인 후보 터널은 살아 있는 동안 새로 띄우지 않고 재사용해 재확인한다(백오프 중에도 재확인, 3분 넘게 응답 없으면 교체). 동시 ensure는 잠금으로 하나만 돈다. 상태가 `new_tunnel_health_pending`에 머물면 감독자 파일이 옛것인지부터 확인한다. 공개 주소 health 조회(토큰 없음)는 프록시 파일(`~/.config/nyangson/proxy.env`)→`/etc/environment`→환경→직접 순으로 시도한다(egress 프록시 필수 VM에서 직접 연결만 하면 공개 health가 항상 실패해 pending이 누적된다). 루프백 조회와 관리자 토큰이 실리는 `POST /rendezvous/publish`는 프록시 금지·직접 연결만 한다. 광고 루프의 주소 health 판정도 같은 규칙이다. 광고 루프(60초 틱)는 현재 주소가 마지막 광고 주소(`health.board.advertise.address`)와 다르면 10분 주기를 기다리지 않고 즉시 재송출+읽기 확인하고, 같은 주소면 10분 주기를 유지하며, 송출 실패 시 지수 백오프(60초→최대 600초)를 지킨다.
