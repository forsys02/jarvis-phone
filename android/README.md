# 냥손 (Nyangson) 0.11.44 — 자비스 폰 단계1

현재 배포 APK: `docs/nyangson-0.11.44.apk` (부스터는 같은 폴더의
`-booster` 접미사 별도 산출물, MANIFEST `booster_apk_url` 참조)

설계: `~/workspace/proactivity/jarvis-phone-only-design-20261223.md` 단계1
(페어링 + snapshot + 승인된 탭/직접입력/검색한큐/두번째큐/스크롤/배치 + 시스템/루틴 + page2 부스터). page2 내장 ADB 의존성(libadb-android/spake2/BouncyCastle 최소 부분)은 빌드 시 버전+SHA-256 고정으로 내려받아 검증한다(저장소 미포함). Java 단일 패키지
`com.binu.nyangson`, Gradle 없이 수동 빌드.

## 빌드

```sh
./build.sh            # 기본 빌드: ../dist/nyangson-<버전>.apk + ../docs/ 복사 + MANIFEST sha256 갱신
./build.sh --booster  # 부스터 포함: ../dist/nyangson-<버전>-booster.apk (docs 복사 없음)
./build.sh --dev      # 임시 개발 키 서명, 산출물 -dev 표시 (docs 복사 없음)
./build.sh --no-docs  # dist에만 만들고 docs/MANIFEST는 건드리지 않음
```

- SDK `~/android-tools/sdk` (build-tools 36, platforms android-37.0), JDK `~/android-tools/jdk`
- 파이프라인: aapt2 → javac → d8 → zipalign → apksigner
- **기본 빌드에는 page2 부스터 코드가 없다.** `Booster`/`AdbManager`/
  `BoosterReceiver`와 libadb/spake2/BouncyCastle 의존성, 부스터 권한
  (`WRITE_SECURE_SETTINGS`, `CHANGE_WIFI_MULTICAST_STATE`)과 수신기 선언이
  기본 APK에 들어가지 않는다. 소스는 `src-booster/`로 분리됐고 기본 빌드는
  `src-default/`의 거부 전용 `BoosterBridge`가 대신 들어간다. 부스터 액션이
  기본 빌드로 오면 `booster_not_included`로 거부하고, 앱 UI 부스터 섹션은
  공간을 차지하지 않는다. 부스터 매니페스트는 build.sh가 기본본에 권한+
  수신기를 얹어 생성한다.
- 서명은 새 릴리스 키스토어 `~/.config/nyangson/nyangson-release.keystore`
  (비밀번호 파일 `~/.config/nyangson/keystore-pass.txt`, 둘 다 저장소 밖
  600 권한)가 기본이다. `NYANGSON_KEYSTORE`/`NYANGSON_KS_PASS`로 덮을 수
  있다. 키스토어가 없으면 오류로 멈추고 개발용 키를 몰래 만들지 않는다
  (`--dev`일 때만 임시 키 + 산출물 `-dev` 표시). 옛 공개 키스토어
  (`android/nyangson.keystore`, 기본 비밀번호 하드코딩)는 제거됐다.
- 기본 빌드가 MANIFEST sha/version을 바꾸면 기존 MANIFEST 서명은 무효가
  되므로 build.sh가 서명 필드를 지운다. **배포 전에 서명 도구로 다시
  서명해야 한다.**

## 구성

| 파일 | 역할 |
|---|---|
| `MainActivity` | 온보딩 체크리스트+접근성 마법사(1단계 켜보기→2단계 앱 정보 ⋮ 제한된 설정 허용→3단계 다시 열기, 자동 ✅ 감지), 맨 위 [▶ 냥손 활성화 · 관제에 알리기] 터치 활성화(서비스 시작+광고 패킷), 앱 열기 즉시 광고 패킷, 한 번에 페어링 링크, 연결/중지, 상태 표시 |
| `Hello` | 광고 패킷: 실행/활성화 터치/접근성 변경/서비스 시작 때 `POST /hello`로 버전·접근성 상태를 관제에 먼저 알림 |
| `HandService` | AccessibilityService. snapshot(full/compact/touchable/diff/summary, 최대 200노드 우선순위 절단, 비밀번호 마스킹, generation/hash), tap_text/tap_xy, type_text(키보드 무관 ACTION_SET_TEXT 직접입력), search_text(잔제 교체+IME 엔터 한큐), tap_best/scroll_find_tap/scroll_find/scroll_find_toggle(폰 안 후보 점수), scroll, deep_link, back/home, open_app, wait/wait_text/wait_package(이벤트 대기) |
| `JobExecutor` | 릴레이 액션(화면+시스템+루틴, 전체 목록은 health capabilities)을 내부 steps로 변환·실행. batch 최대 50단계·observe=diff·expect/if_package, 창 가드, 만료 검사, 단계별 elapsed_ms |
| `RelayService` | 포그라운드 서비스+상시 알림(중지 버튼), 폴링 루프, 시작·접근성 변경·5분마다 광고 패킷 재전송 |
| `Booster`/`AdbManager`/`BoosterReceiver` (`src-booster/`) | page2 고급 부스터(필요한 사람만, `--booster` 빌드에만 포함): 상태 감지, 설정/Tailscale 화면 이동, 무선디버깅 페어링(알림 RemoteInput 코드 입력, mDNS 포트 발견), 내장 ADB(127.0.0.1 전용, AndroidKeyStore 키, 화이트리스트 셸), 자기 권한 부여, 재부팅 복구(접근성 목록은 자기 항목만 병합해 다른 서비스를 지우지 않음), Tailscale 인텐트 켜기/끄기+검증. 릴레이 액션은 앱 허용 토글(기본 OFF) 게이트 |
| `Security`/`ConfirmActivity` | 민감 액션 폰 확인(30초 무응답=거부), 기능별 토글, 민감 앱 하드 차단, 감사 로그 최근 100건, snapshot 마스킹 |
| `ChaChaPoly`/`E2e` | ChaCha20-Poly1305 순수 Java(RFC 8439, minSdk 26 대응) + 릴레이 E2E 봉투 |
| `UpdateVerifier` | MANIFEST RSA-3072 서명 검증. 서명된 payload의 apk_url/sha256/apk_version만 신뢰 |
| `RelayClient` | 아웃바운드 HTTP 클라이언트. 페어링 claim, Bearer 롱폴링, 결과 POST (org.json) |

## 안전 가드 (풀 수 없게 고정)

- 위험 텍스트(구매/결제/삭제/송금/비밀번호/인증번호/이체/출금/주문하기 등)는
  tap_text 요청 자체와 매칭된 노드, tap_xy 좌표 아래 노드까지 검사해 거부.
  `allow_dangerous` 같은 우회 스위치 없음.
- 비밀번호 칸은 snapshot에서 `***`로 마스킹, 텍스트 검색 대상에서도 제외.
- 창 가드: 작업에 `target_package`가 있으면 현재 앱이 일치해야 한다.
  사용자가 앱을 바꾸면 즉시 중단.
- 릴레이로 받는 액션 전체·payload·제한은 `GET /health` capabilities 카탈로그가 기준이다(화면+시스템+루틴). `type`은 키보드 무관 직접입력, `payload.value` 최대 2000자. `batch`는 steps 최대 50·중첩 금지·snapshot 최대 2·observe=diff 기본·expect 신호, 실패 지점 정지.
- 단계1 제외: 스크린샷(canTakeScreenshot 없음), ADB, 음성.

## 릴레이 규약 (relay/relay.py와 동일)

폰은 밖으로만 연결한다(인바운드 포트 없음). 릴레이 주소는 앱에서 입력.
페어링 코드는 1회용이라 저장하지 않고, claim으로 받은 `device_token`만
SharedPreferences에 저장한다. 이후 요청은 전부 Bearer 인증이다.

```
POST {relay}/pair/claim   {"code":"123456", "device":"<제조사 모델명>"}
  -> {"pair_id":..., "device_token":..., "device":...}
GET  {relay}/tasks/next?timeout=5   Authorization: Bearer <device_token>
  -> 204                              작업 없음 (250ms 뒤 재폴링, 백오프)
  -> {"id":..., "action":"<health capabilities 카탈로그의 액션>", "payload":{...},
      "target_package":"com.example"(선택), "allowed_actions":[...],
      "expires_at":epoch_seconds, ...}
POST {relay}/tasks/{id}/result      Authorization: Bearer <device_token>
  {"ok":true, "result":{...}}  또는  {"ok":false, "error":"...", "result":{"error":"...", ...}}
```

작업 변환(APK 내부): 릴레이는 `steps` 배열을 검증하지 않으므로 받지 않고,
단일 액션을 steps 1개로 바꾼다.

| 릴레이 task | 내부 step |
|---|---|
| `action:"snapshot"` | `{"action":"snapshot"}` |
| `action:"tap"`, `payload.label`/`text`/`target`/`content_description` | `{"action":"tap_text","text":라벨,"exact":payload.exact}` |
| `action:"tap"`, `payload.x`/`payload.y` | `{"action":"tap_xy","x":x,"y":y}` |

`expires_at`은 릴레이 epoch 초를 내부 epoch ms로 바꿔 만료를 검사한다.
결과 `result.steps[]`에 단계별 결과가, 실패 시 `result.error`에 사유가 들어간다
(예: `SecurityException: danger_guard: 결제`, `guard_mismatch: ...`).
기기 토큰이 401로 거부되면 폴링을 멈추고 새 페어링 코드를 요구한다.

주의: `usesCleartextTraffic=true`라 http 릴레이도 붙는다(LAN 테스트용).
실사용 릴레이는 https를 쓸 것.

## 설치 후 순서 (사용자)

1. APK 설치 → "알 수 없는 앱 설치 허용"
2. 냥손 실행 → 접근성 마법사 1단계 접근성에서 냥손 켜보기(“제한된 설정” 팝업 정상) → 2단계 앱 정보 바로 열기 ⋮ 제한된 설정 허용 → 3단계 접근성 다시 열어 켜기 → 배터리 예외 → 페어링
3. 접근성 켜짐 ✅ 확인 후 배터리 최적화 예외
4. 마지막에 한 번에 연결 링크 탭/복사 버튼으로 페어링 (URL·코드 따로 입력 없음, 코드는 저장 안 함)
5. 이후 안 쳐다봐도 됨. 중지는 앱 버튼 또는 상시 알림의 중지 버튼.
| `RoutineStore`/`RoutineScheduler`/`RoutineReceiver` | 루틴 폰 저장, AlarmManager 예약(정확 알람 폴백 표시), 재부팅·시간대 복구, 감사 로그 |
| `RoutineManager` | routine_create/list/delete/set_enabled/run 처리, 예시 루틴(08:00 와이파이 끄기, 09:00 오늘자 뉴스공장) |
| `SystemActions` | wifi/bluetooth(패널+접근성 검증)/dnd/volume/brightness/flashlight/youtube_play/notify/screen_off(접근성 전역 잠금+꺼짐 검증) |

### 설치 모드 허가증 (0.6.0)

설치 중 냥손↔설정↔앱 정보를 오갈 때 창 가드에 막히지 않도록, 사용자가 냥손 앱에서 직접 **“설치 도움 시작 (10분)”**을 누른 경우에만 10분짜리 허가증이 발급됩니다. 릴레이/Muse가 임의로 켤 수 없습니다.

- 완화되는 것은 허용 패키지(냥손·설정·설치 프로그램·Play 스토어·브라우저 등) 전이 안의 창 가드뿐입니다.
- snapshot은 요약·마스킹 모드(입력값 제외, 비밀번호 desc/hint까지 마스킹, 최대 30회·1초 간격)로만 받습니다. 허용 목록 밖 앱은 전체 화면 없이 패키지만 보고하고 멈춥니다.
- 입력·좌표 탭은 설치 모드에서 금지되고, 탭은 정확한 허용 라벨(다음/계속/완료/열기/확인/닫기)만 됩니다.
- 구매·결제·삭제·송금·비밀번호 위험 가드는 설치 모드에서도 그대로 고정됩니다. 제한된 설정 허용·설치 확인·지문/PIN은 본인이 직접 누릅니다.
- 만료·상한 도달·사용자 중지 시 자동 폐기되고, 상시 알림과 앱 상태에 남은 시간이 표시됩니다.

### 랑데부 비콘 — VM 리셋·주소 변경 자동 재연결 (0.7.0, 랑데부 비콘 기본값)

VM이 교체되거나 무료 퀵터널 주소가 바뀌면 폰은 옛 주소만 두드리게 됩니다.
랑데부 포인터는 그때 재페어링·탭 없이 스스로 갈아타는 장치입니다.

- 기본값은 제작자 운영 랑데부 비콘(공개 저장소, Firebase RTDB nyangson-board)입니다. 서명+AES-GCM 암호화된 주소 비콘만 중계하고 작업·결과 데이터는 폰과 릴레이가 직접 주고받으며, 비콘은 암호문이라 비콘 저장소 운영자도 릴레이 주소를 볼 수 없습니다. 페어링마다 익명 계정을 만들어 자기 칸에만 쓰므로 가입·도메인·결제가 필요 없습니다. 비콘 저장소가 닿지 않아도 페어링 자체는 성공하고, RELAY_BOARD=0으로 끌 수 있습니다.
  릴레이가 페어링마다 익명 계정 칸을 만들고, 현재 릴레이 주소를
  AES-GCM으로 암호화한 비콘(pair_id·seq·발급 시각·HMAC 서명 포함)를
  송출합니다. 내 도메인 정적 파일/GitHub Pages에 v1 평문 서명 JSON을
  올려두는 방식도 옵션으로 남아 있습니다.
- `POST /pair/new`가 기본으로 비콘 칸을 만들어 페어링 링크에
  `rendezvous` 주소로 넣습니다. `rendezvous_url`을 명시하거나
  `RELAY_RENDEZVOUS_URL`을 설정하면 그 고정 포인터를 존중합니다.
  이미 페어링된 폰은 hello 응답의 `rendezvous_url`을 저장해
  재페어링 없이 랑데부 비콘으로 마이그레이션됩니다.
  이미 페어링된 폰은 `nyangson://rendezvous?pointer=<고정 주소>` 링크 탭이나
  냥손의 “복사한 랑데부 주소로 자동 재연결 켜기” 버튼으로 재페어링 없이 켭니다.
- 폰 폴링이 연속 3회 실패하면(백오프 2→4→8→16→30초) 냥손이 고정 주소를
  인증 헤더 없이 읽어 서명·pair_id·seq 단조 증가·7일 신선도를 검증하고,
  통과할 때만 릴레이 주소만 교체합니다. 기기 토큰은 `relay_data.json`에
  살아 있어 그대로 씁니다. 검증 실패 시 주소는 바꾸지 않습니다.
- 서명 키는 SHA-256(device_token)이고 암호 키도 거기서 유도합니다.
  비콘 칸은 익명 계정 본인만 쓸 수 있고, 남이 비콘을 덮어써도
  서명·복호화가 실패해 폰은 주소를 바꾸지 않습니다. v1 파일 포인터는
  릴레이 주소가 보이므로 주소 자체를 비밀로 취급하지 마세요.
- 송출 시점: 릴레이 시작 시(공개 주소를 알 때), claim 완료 후,
  주소 변경 시 `POST /rendezvous/pointer`(비콘 저장소에도 함께 송출),
  그리고 하루 1회 자동 재송출(신선도 7일). keepalive에서는
  `POST /rendezvous/publish`나 `relay.py --publish-board <주소>`를
  부르면 낡은 비콘만 다시 송출합니다. v1 파일 포인터는
  `tools/rendezvous_pointer.py`로 발급해 고정 주소에 송출합니다.
- 한계: `relay_data.json` 자체가 사라지면 토큰이 죽어 재페어링이 필요합니다.
  데이터 파일은 홈 폴더에 두고 백업하세요. 포인터가 7일 넘게 갱신되지
  않으면 폰은 낡은 포인터를 거부합니다(옛 터널 주소 재사용 공격 방지).


## P0 보안 (서명 교체 · E2E · 폰 확인)

### 새 서명 마이그레이션 (사용자 조치 필요)

릴리스 서명 키가 교체됐다. 옛 키로 설치된 냥손은 새 APK로 덮어쓸 수
없으므로(서명 불일치) **기존 앱 삭제 → 새 APK 설치 → 접근성 재활성화
(제한된 설정 허용 포함) → 재페어링**이 필요하다. 삭제하면 페어링
토큰·랑데부 비밀·루틴·설정이 함께 사라진다. 업데이트 확인은 서명된
MANIFEST만 신뢰하므로, 서명 안 된 MANIFEST로는 업데이트가 거부된다.

### MANIFEST 서명 검증

`MANIFEST.json` top-level의 `signed_payload_b64`(서명 대상 JSON 바이트),
`signature_b64`, `signature_alg=RS256`, `signing_key_fingerprint`를
고정 공개키(RSA-3072 PKCS#1 v1.5 + SHA-256, DER 지문
`a9ebd49837083529a2bdaddec3c672ee6917ecac5452f73e147e88eae55c4a72`)로
검증하고, payload 안 `apk_url`/`sha256`/`apk_version`만 신뢰한다.
apk_url은 설치 주소와 같은 https 호스트만, sha256은 필수다. 검증 실패
시 업데이트를 거부한다.

### E2E 봉투

작업/결과/hello 내용이 릴레이를 암호문으로 지난다.
키 = `SHA256(rendezvous_secret_bytes + "nyangson-e2e-v1")`,
봉투 = `{"e2e":1,"nonce":b64,"ct":b64}` (ChaCha20-Poly1305, ct||tag),
AAD = `pair_id|방향(task/result/hello/claim)`. 폴링에
`X-Nyangson-E2E: 1` 헤더를 붙인다. 평문 작업 응답은 마이그레이션
기간에만 허용하고 감사 로그에 평문 수신으로 표시한다. 체크포인트
(snapshot+질문)는 아직 봉투 규약 밖이라 평문이다 — 요약/마스킹과
민감 앱 차단이 적용된 snapshot만 올라간다.

페어링 링크의 `&s=` 일회성 비밀이 있으면 claim에 `e2e_claim:1`을
넣고 응답 봉투를 `SHA256(SHA256(s UTF-8) + "nyangson-e2e-v1")` 키,
AAD `pair_id|claim`(pair_id 동봉)으로 복호화해 토큰·비밀을 받는다.
s가 있는데 평문 응답이 오면 다운그레이드로 거부한다. s 없는 옛
링크는 기존 평문 claim을 허용한다. s 자체는 릴레이에 보내지 않고
저장하지 않으며, 확인 다이얼로그 취소 시 입력칸에서도 지운다.

### 민감 액션 폰 확인

아래 액션이 포함된 작업(batch·루틴 예약 실행·체크포인트 분기 포함)은
실행 전에 폰 확인 화면(액션 종류만 표시, 입력값·파일 내용 표시 금지)을
띄우고 동의해야 실행된다. 30초 무응답/거부면 작업 거부 결과를 돌려준다.
일상 액션(snapshot/tap/type/search/scroll/wait/open_app 등)은 확인
없이 기존 속도를 유지한다. 앱 설정 "민감 작업 확인" 기본 ON, 끄면
감사 로그에 기록된다.

민감 액션: `file_write` `file_delete` `file_rename` `file_mkdir`
`airplane_on/off` `location_on/off` `mobile_data_on/off`
`hotspot_on/off` `deep_link` `settings_open` `adb_*` `tailscale_*`
`wireless_debug_*` `routine_create` `routine_delete`.
좌표 탭(`tap_xy`, adb `input tap/swipe`)은 좌표 위치 노드 라벨을
조회해 위험 라벨이면 거부하고, 조회 불가(캔버스 등)면 민감 액션으로
분류해 같은 폰 확인을 거친다. 루틴 생성 결과에는
`contains_sensitive_actions`/`sensitive_actions`가 실리고, 예약
실행 때도 같은 확인을 거친다(무응답=거부).

### 감사 로그 · 폐기 · 회전 · 킬 스위치

최근 작업 100건(시각, 액션 종류, 결과 ok/거부/실패, 평문/E2E 여부)을
앱 내부에 저장하고 앱 화면에 목록으로 보여준다. 화면 내용·입력값·
파일 내용은 저장하지 않는다.

- [연결 폐기]: 확인 후 `POST /pair/revoke` → 로컬 토큰·랑데부 비밀·
  페어링 정보 삭제 + 서비스 중지. 오프라인으로 폐기가 실패해도 로컬
  삭제는 진행하고 그 사실을 표시한다.
- [지금 전체 중지] 킬 스위치: 릴레이 서비스 중지 + desired_on=false +
  예약 루틴 전부 비활성화 + 설치 도움 종료.
- [토큰 회전]: `POST /pair/rotate`로 새 토큰·비밀 저장. 마지막 회전
  후 30일이 지나면 hello 시점에 자동 회전을 시도하고, 실패하면 기존
  것을 유지하며 하루 뒤 다시 시도한다. rotate 응답 봉투는 옛 비밀
  키, direction=hello다.

### 민감 앱 하드 차단 · 기능 토글 · 마스킹

은행·인증·결제 앱은 snapshot 상세/탭/입력/검색/스크롤/wait_text를
차단하고(snapshot은 패키지만 반환, 결과에 `blocked_sensitive_app`),
Muse가 여는 것(open_app)도 막는다. 기본 차단은 앱 라벨 키워드
(은행·뱅킹·증권·보험·캐피탈·인증서·본인인증·공동인증·금융인증·
신용카드·체크카드·카드사·간편결제·모바일결제·자산운용·투자증권,
접미 카드/페이, 영문 bank/banking/securities/brokerage — 카드게임·
페이지 오탐 방지) + 앱 설정에서 편집하는 패키지 차단 목록이다.
설치 모드 허용 목록 안의 앱은 설치 흐름이 우선이라 차단하지 않는다.

기능별 토글(앱 설정): 파일 접근(기본 OFF, 폴더 허용과 연동),
설정 변경(기본 ON, 민감 확인 대상), 루틴(기본 ON), 부스터(기본 OFF,
부스터 빌드의 허용 토글). 꺼진 기능 액션은 `feature_disabled`로
거부한다.

snapshot 마스킹: 카드번호(13~19자리 연속, 4-4-4-4/4-6-5 그룹),
주민번호, 이메일, 휴대전화를 가리고 비밀번호 필드는 기존대로 `***`다.

### 설치 모드·컴포넌트 하드닝

- 설치 모드 허용 액션을 화이트리스트(snapshot/tap_text/scroll/back/
  home/open_app/wait/wait_text/wait_package/checkpoint)로 바꿨다.
  adb_shell·youtube_play·notify·volume_set·deep_link·routine_* 같은
  우회로가 막히고, 접근성이 꺼져 있어도 시스템 액션이 새지 않는다.
  탭은 허용 라벨 정확 일치만, 허가증은 부팅 횟수+elapsedRealtime으로
  판정해 재부팅 후 잔존과 벽시계 조작 연장이 안 된다. 카카오톡은
  허용 패키지에서 뺐다(요약 snapshot 대화 유출 방지).
- `RoutineReceiver`는 exported=false다. BOOT_COMPLETED/
  TIMEZONE_CHANGED/TIME_SET 시스템 브로드캐스트는 exported=false로도
  수신되고, 알람 PendingIntent는 자기 앱이라 그대로 동작한다.
  MainActivity는 런처+딥링크라 exported=true가 필요하고 딥링크·
  클립보드·붙여넣기·직접 입력 모든 페어링 경로가 호스트·교체 확인
  다이얼로그를 거친다. HandService는 BIND_ACCESSIBILITY_SERVICE
  권한이 걸린 exported=true(시스템만 바인딩), RelayService/
  ApkProvider/BoosterReceiver/ConfirmActivity는 exported=false다.
- youtube_play는 허용 호스트(youtube.com 계열/youtu.be)의 영상
  URL과 11자 영상 ID만 받아 표준 watch URL로 재구성한다. 임의 URL
  주입은 변환 단계에서 거부한다.
- 부스터 ADB의 접근성 복구는 현재 목록을 읽어 자기 항목만 병합하고,
  쓴 뒤 다시 읽어 기존 항목 보존을 검증하며, 실패하면 원래 목록으로
  복원한다. 릴레이 adb_shell 허용 목록에서
  `enabled_accessibility_services` 교체 패턴은 제거했다.
