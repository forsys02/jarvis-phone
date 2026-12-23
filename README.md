# 냥손 — 폰+Muse 자비스 (단계1)

PC 없이 내 Muse와 안드로이드 핸드폰만으로, 화면 읽기와 승인 후 탭 1회를 맡기는 하이브리드 자비스입니다.

## 설치 링크 사용법

**이 링크를 Muse에게 주고 설치해달라고 하세요.** 설치 페이지(GitHub Pages `docs/`) 링크를 Muse 채팅에 붙여넣고 아래 프롬프트를 그대로 보내면, Muse가 설치 순서 안내부터 페어링, 첫 화면 읽기까지 끌고 갑니다.

```text
이 링크를 보고 냥손(자비스 폰) 단계1 설치를 도와줘: <여기에 설치 페이지 링크 붙여넣기>

1) 링크의 설치 안내대로 APK 다운로드·설치, 제한된 설정 허용, 접근성 켜기,
   배터리 최적화 예외까지 한 단계씩 안내해줘. 내가 막히는 화면을 말하면 그 지점부터 풀어줘.
2) 자비스 공간(관제판)을 만들어서 페어링 코드 발급 버튼, 작업 승인 카드,
   진행/결과 표시를 넣어줘. 공간 설계는 저장소의 docs/blueprint.md 프롬프트를 써줘.
3) 릴레이에서 페어링 코드를 발급해 이 채팅과 공간에 보여줘.
   내가 냥손 앱에 릴레이 URL과 코드를 입력할게. 코드는 10분·1회용이야.
4) 연결되면 첫 작업으로 지금 폰 화면을 읽는 snapshot 작업을 보내고, 결과를 요약해줘.
5) 탭이 필요한 작업은 실행 전에 무엇을 누를지 승인 카드로 먼저 보여주고,
   내가 승인한 뒤에만 보내줘.
구매·결제·삭제·송금·비밀번호/인증번호 입력은 절대 자동으로 하지 마.
```

직접 설치하려면 [`docs/install.html`](docs/install.html) 안내를 따라 APK([`docs/nyangson-0.1.0.apk`](docs/nyangson-0.1.0.apk), 버전·SHA-256은 [`docs/MANIFEST.json`](docs/MANIFEST.json))를 받으면 됩니다. 안드로이드 11 이상 전용입니다.

## 구조 — 뇌 / 관제판 / 손 / 신경

| 구성 | 역할 | 위치 |
|---|---|---|
| 뇌 — Muse | 이해·판단·계획, 승인 요청, 결과 검증·보고 | Muse 채팅/에이전트 |
| 관제판 — 자비스 공간(Space) | 설치 안내, 페어링 코드 표시, 승인 카드, 진행/결과, 감사 로그 | [`docs/blueprint.md`](docs/blueprint.md) 프롬프트로 생성 |
| 손 — 냥손 APK | 접근성 서비스로 화면 읽기(snapshot)·승인된 탭 1회, 상시 알림+중지 버튼 | [`android/`](android/) |
| 신경 — 릴레이 | 페어링, 작업 큐, 결과 회수. 폰이 밖으로 폴링(아웃바운드) | [`relay/relay.py`](relay/relay.py) |

- 공간은 웹페이지라 다른 앱 화면을 읽거나 누를 수 없습니다. 관제판까지가 한계고, 실제 손은 APK입니다.
- APK에 LLM 키를 넣지 않습니다. 판단은 Muse, 실행은 승인된 고정 액션만 합니다.
- 폰 인바운드 포트가 없습니다. NAT/공유기 설정/테일스케일이 필요 없고, 폰이 릴레이로 롱폴링만 합니다.
- APK는 개인 토큰 없는 범용 파일입니다. 개인화는 페어링으로만 합니다: 6자리 코드(10분·1회용)를 앱에 입력하면 `device_token`을 받아 저장하고(코드 자체는 저장 안 함), 이후 전부 Bearer 인증으로 폴링합니다.

## 단계1 범위와 안전 경계

되는 것:

- 페어링: 코드 발급 → APK 입력 → 기기 토큰 등록.
- `snapshot`: 현재 화면 구조(노드·라벨·클릭 가능 영역, 최대 200노드)를 읽어 Muse에 반환. 비밀번호 칸은 `***`로 마스킹합니다.
- 승인 후 탭 1회: Muse가 계획 카드를 띄우고 사용자가 승인한 뒤에만 `tap`(라벨 또는 좌표) 작업을 릴레이에 넣습니다.
- 작업 허가증: 대상 앱 패키지(`target_package`), 허용 액션, 만료 시간(기본 10분), 멱등 키. 만료된 작업은 실행하지 않습니다. 대상 앱이 전경이 아니면 APK가 즉시 중단합니다.

안 되는 것 (가드 해제 불가):

- 허용 액션은 `snapshot`/`tap`뿐입니다. 셸, 텍스트 입력, 다단계 `steps` 봉투는 릴레이 경로로 받지 않습니다.
- **구매·결제·삭제·송금·이체·비밀번호·인증번호** 라벨 탭과 비밀번호 칸 탭은 릴레이가 enqueue에서 `403`으로 거부하고, APK도 라벨과 실제 노드 글자를 다시 검사해 거부합니다. 가드를 푸는 플래그는 없습니다. 그 구간은 항상 사용자가 직접 누릅니다.
- 비밀번호/인증 화면 캡쳐, 화면 꺼짐·잠금 중 몰래 작업은 하지 않습니다. 작업 중에는 상시 알림과 중지 버튼이 떠 있고, 접근성을 끄면 즉시 무력화되는 것이 킬 스위치입니다.

## 릴레이 실행법

Python 표준 라이브러리만 씁니다.

```bash
cd relay
RELAY_PORT=8787 RELAY_DATA=./relay_data.json python3 relay.py
python3 -m unittest test_relay -v   # 테스트
```

| 환경변수 | 기본값 | 뜻 |
|---|---|---|
| `RELAY_HOST` | `127.0.0.1` | 바인드 주소 (외부 공개 시 HTTPS 리버스 프록시 뒤에 둘 것) |
| `RELAY_PORT` | `8787` | 포트 |
| `RELAY_DATA` | `relay_data.json` | JSON 영속 파일 (토큰은 SHA-256 해시만 저장, gitignore 대상) |
| `RELAY_PAIR_TTL` | `600` | 페어링 코드 유효 시간(초) |
| `RELAY_TASK_TTL` | `600` | 작업 기본 만료(초) |

API 요약 (자세한 내용은 [`relay/README.md`](relay/README.md)):

- `POST /pair/new` → `{code, muse_token}` / `POST /pair/claim {code, device}` → `{device_token}`
- `POST /tasks` (muse 토큰) 작업 등록 / `GET /tasks/next?timeout=5` (기기 토큰) 롱폴링
- `POST /tasks/{id}/result` (기기 토큰) `{ok, result}` / `GET /tasks/{id}` (muse 토큰) / `GET /health`

단계1 릴레이는 E2E 암호화 전 단계입니다. 민감 정보·비밀번호·토큰을 작업 payload에 넣지 마세요.

## 공간(관제판) 생성

[`docs/blueprint.md`](docs/blueprint.md)의 "공간 생성 프롬프트 (전문)"을 그대로 Muse에게 보내면 관제판 공간을 만듭니다. 상태/페어링/승인/진행·결과/감사 로그/설치 링크 카드 구성이 들어 있습니다.

## 소스 빌드법

Gradle 없이 수동 빌드합니다. JDK와 Android SDK(build-tools, platforms)가 필요합니다.

```bash
cd android
./build.sh
# 출력: ../dist/nyangson-0.1.0.apk
#       ../docs/nyangson-0.1.0.apk 복사 (GitHub Pages에서 바로 받게)
#       ../docs/MANIFEST.json sha256 갱신
```

- 기본 경로: JDK `~/android-tools/jdk`(`JAVA_HOME`으로 덮기 가능), SDK `~/android-tools/sdk`(`ANDROID_SDK_ROOT`로 덮기 가능).
- 파이프라인: aapt2 → javac → d8 → zipalign → apksigner(sign+verify).
- `android/nyangson.keystore`는 **업데이트 서명을 유지하기 위해 저장소에 포함**합니다. 기본 비밀번호(`nyangson-dev`, `NYANGSON_KS_PASS`로 덮기 가능)는 **비밀이 아닙니다** — 사이드로드 개발용 기본값입니다. 정식 배포 전에는 자기 키스토어와 비밀번호로 교체하세요. 키를 잃으면 기존 설치본을 업데이트할 수 없습니다.

## 솔직한 한계

- 안드로이드 전용입니다. iOS는 접근성 서비스 상당물이 없어 같은 방식이 안 됩니다.
- 보안 키보드/생체인증/결제 비밀번호 화면은 읽지도 누르지도 않습니다.
- 앱 UI가 바뀌면 플레이북 갱신이 필요합니다. 실패 지점에서 멈추고 묻는 구조를 유지합니다.
