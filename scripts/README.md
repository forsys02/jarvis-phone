# 냥손 스크립트/스킬 카탈로그 — raw 링크로 받아 쓰세요

**원칙: 스크립트는 파일로 주고받지 않고 GitHub에 올려 raw 링크로 받아 쓴다.**
관제 Muse는 폰 작업 전에 이 카탈로그를 먼저 체크하고, 이미 있는 스크립트/스킬은
raw 링크로 내려받아 `catalog.json`의 sha256과 대조한 뒤 쓴다. 없는 작업만 새로 만들고,
새로 만든 스크립트는 개인정보·비밀 하드코딩 없이 여기에 등록해 다음 사람이 링크로 쓰게 한다.

- 기계용 카탈로그: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/catalog.json
- 사람용 목록: https://github.com/forsys02/jarvis-phone/tree/main/scripts
- 한 번에 받아 검증: `python3 tools/fetch_script.py <id>`

| id | 용도 | 만든 쪽 | 링크 | sha256 앞자리 |
|---|---|---|---|---|
| `camera` | 카메라 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/camera.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/camera.py) | `ad164ff5ffb848e4…` |
| `coupang` | 쿠팡 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/coupang.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/coupang.py) | `b4aae056e5b576a2…` |
| `coupang-cart-template` | 쿠팡 장바구니 연습 템플릿 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/examples/coupang-cart-template.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/examples/coupang-cart-template.py) | `54d1878ebbf921b7…` |
| `coupang_play` | 쿠팡플레이 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/coupang_play.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/coupang_play.py) | `5a352b00863259eb…` |
| `dcinside` | 디시인사이드 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/dcinside.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/dcinside.py) | `92465d6f9d69004b…` |
| `diagnose` | 냥손 진단 보고 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/tools/diagnose.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/tools/diagnose.py) | `70c27ec097d00f6e…` |
| `hiby` | HiBy Music 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/hiby.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/hiby.py) | `2df44436a7fe83f1…` |
| `hometax` | 홈택스 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/hometax.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/hometax.py) | `6b03ebc04c6b66c5…` |
| `hometax-tax-invoice-template` | 홈택스 전자세금계산서 연습 템플릿 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/examples/hometax-tax-invoice-template.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/examples/hometax-tax-invoice-template.py) | `852844814a59f655…` |
| `install` | 냥손 소스 복제 설치 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/tools/install.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/tools/install.py) | `973605cc8a32e775…` |
| `jetaudio` | jetAudio 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/jetaudio.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/jetaudio.py) | `65a6863a3941c56c…` |
| `kakao_notify` | 카카오톡 자기계정 알림/요약/끝말잇기 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/kakao_notify.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/kakao_notify.py) | `921a7e016f96d061…` |
| `kakaotalk` | 카카오톡 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/kakaotalk.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/kakaotalk.py) | `afa3431711e4634b…` |
| `korail` | 코레일톡 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/korail.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/korail.py) | `842a1b4a7bb4f7ee…` |
| `kurly` | 컬리 일반 장바구니 담기 | 척척이 (구름이 정리) | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/kurly.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/kurly.py) | `4c3c0be5558488ae…` |
| `muse` | 뮤즈앱 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/muse.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/muse.py) | `9c0e1671439be447…` |
| `music` | 음악앱 통합 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/music.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/music.py) | `33a59779f5f9eb49…` |
| `mxplayer` | MX Player 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/mxplayer.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/mxplayer.py) | `9a670efc98ad2a47…` |
| `nplayer` | nPlayer 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/nplayer.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/nplayer.py) | `ffc9206e99a9dc99…` |
| `one_cue_core` | 원큐 공통 코어 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/one_cue_core.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/one_cue_core.py) | `66c6a11ba718b9f3…` |
| `samsung_music` | 삼성 뮤직 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/samsung_music.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/samsung_music.py) | `75090f23dc5d6244…` |
| `sbrowser` | 삼성 브라우저 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/sbrowser.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/sbrowser.py) | `2f0289c00e800a07…` |
| `settings` | 안드로이드 설정 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/settings.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/settings.py) | `bec68ec697426bdd…` |
| `slrclub` | SLR클럽 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/slrclub.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/slrclub.py) | `80b0391cb04a2eaa…` |
| `smoke_check` | 냥손 스모크 체크 (안정화 회귀 감지) | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/smoke_check.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/smoke_check.py) | `fdde11986c74a094…` |
| `spotify` | Spotify 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/spotify.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/spotify.py) | `8557860e99904ba6…` |
| `vlc` | VLC 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/vlc.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/vlc.py) | `248880019d17b680…` |
| `youtube` | 유튜브 원큐 | 구름이 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/youtube.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/youtube.py) | `266783d63d073900…` |

## 사용법·안전 가드

- `camera`: python3 camera.py [--facing front] [--app samsung|xiaomi --shutter] — 한 장 촬영까지만, 상시 촬영·동영상 녹화·삭제 금지
- `coupang`: python3 coupang.py --query '<검색어>' — 담기까지만, 결제 금지
- `coupang-cart-template`: 템플릿을 읽고 자기 값은 인자/환경변수로만 넣어 실행 — 담기/확인까지만, 실제 결제 금지
- `coupang_play`: python3 coupang_play.py [--query '<검색어>'] — 검색·이어보기·재생까지만, 결제 금지
- `dcinside`: python3 dcinside.py [--gallery '<갤러리 이름>'] — 갤러리 검색·읽기까지만, 글쓰기·댓글 금지, 갤러리 이름은 인자
- `diagnose`: python3 diagnose.py (JSON 한 덩어리 출력, 문제·완료 보고에 첨부) — 읽기 전용, 비밀 값 출력 금지(존재·권한만), 릴레이가 죽어도 동작
- `hiby`: python3 hiby.py [--query '<검색어>'] — 검색·재생/일시정지/다음곡까지만
- `hometax`: python3 hometax.py --supply-amount '<금액>' — 최종 비밀번호 화면까지만
- `hometax-tax-invoice-template`: 템플릿을 읽고 자기 값은 인자/환경변수로만 넣어 실행 — 최종 비밀번호 화면까지만 준비, 발행·비밀번호는 사람 직접
- `install`: python3 install.py (설치 지도 규격 파일 트리 배치+릴레이 기동+health 확인, 크론 본문·다음 단계 JSON 출력) — 서명 MANIFEST 검증+파일별 sha256 대조 후에만 배치, 데이터·페어링·토큰 보존, 비밀 값 출력 금지, 멱등
- `jetaudio`: python3 jetaudio.py [--shuffle-all] [--control play-pause|next|prev] — 셔플·재생 제어까지만, 삭제·구매 금지
- `kakao_notify`: python3 kakao_notify.py --dry-run --friend-name '<방 제목>' --message '<문구>' — 방 제목 정확 일치 게이트 후에만 전송, 전송 말풍선 검증, IME 무변경. 친구·방·기기 값은 인자로만 넣고 하드코딩 금지
- `kakaotalk`: python3 kakaotalk.py --room '<방>' --message '<문구>' — 제목 게이트 후 전송
- `korail`: python3 korail.py [--from-station '<출발역>'] [--to-station '<도착역>'] [--lookup] — 열차 조회까지만, 예매·결제 금지, 역 이름은 인자, 위치 권한은 앱 사용 중에만 허용
- `kurly`: python3 kurly.py '<검색어>' ['<검색어2>' ...] [--qty 1] (릴레이 주소·페어링 파일은 --relay-url/--pair-file 인자 또는 NYANGSON_RELAY_URL/NYANGSON_PAIR_FILE 환경변수) | 라이브 광고 영상 닫기: python3 kurly.py --close-live-ad [--screen-width 1080 --screen-height 2340] (캡쳐 확인→영상 가운데 탭→250ms→오른쪽 위 X 탭 1초 안→캡쳐로 닫힘 확인, 스와이프·길게 누르기 금지) — 담기까지만, 결제·주문 금지. 자동완성 탭 금지(검색 아이콘으로 결과 확인), 담았어요 문구 검증, 개인 값 하드코딩 없음 라이브 광고 영상은 구조 덤프에 안 잡히므로 캡쳐로 확인하고, 좌표는 1080x2340 기준 (870,1870)/(965,1385)를 화면 크기 비례 환산
- `muse`: python3 muse.py [--space '<공간 이름>'] [--radio start|stop] [--chat] — 공간 열기·방송 시작/종료까지만. 웹뷰 버튼은 좌표 비율+스크린샷 ON AIR 검증, 공간 이름은 인자
- `music`: python3 music.py --shuffle-all | --control play-pause|next|prev | --volume 80 | --player samsung|jetaudio|hiby — 셔플·재생 제어·검색까지만, 삭제·결제 금지
- `mxplayer`: python3 mxplayer.py [--query '<검색어>'] — 폴더 열기·검색·재생까지만, 삭제 금지
- `nplayer`: python3 nplayer.py [--query '<검색어>'] — 로컬 파일 찾기·재생까지만, 삭제 금지
- `one_cue_core`: 앱별 py가 import — 결제·삭제·발행 라벨 batch 거부
- `samsung_music`: python3 samsung_music.py [--query '<검색어>'] [--shuffle-all] [--control play-pause|next|prev] — 검색·셔플·재생 제어까지만, 삭제 금지
- `sbrowser`: python3 sbrowser.py [--url '<주소>'] [--read-aloud] — 주소 열기·읽어주기까지만, 주소는 인자
- `settings`: python3 settings.py [--screen wifi|display|sound|apps|accessibility] [--status] [--search '<검색어>'] [--tasker-map] — 설정 화면 열기·상태 조회·밝기/시간만, 보안/잠금/개발자 화면 제외
- `slrclub`: python3 slrclub.py [--board '<게시판 이름>'] — 게시판 열기·읽기까지만, 글쓰기·댓글 금지, 게시판 이름은 인자
- `smoke_check`: python3 smoke_check.py [--only coupang,kurly] [--query '<검색어>'] — 시나리오 10개 안전한 지점까지만, 담기·구매·결제·삭제·비밀번호 없음, 아파트너 목록 확인만
- `spotify`: python3 spotify.py [--query '<검색어>'] — 검색·재생까지만, 로그인·결제 금지
- `vlc`: python3 vlc.py [--query '<검색어>'] — 파일 찾기·재생까지만, 삭제 금지
- `youtube`: python3 youtube.py [--query '<검색어>'] [--tab 홈|Shorts|구독|알림] — 검색 엔터 결과 확인·재생까지만, 검색어는 인자

## 중간진입 (resume) 규칙

모든 원큐는 단계마다 `step_id`를 갖고, 섹션 진입점에는 화면 서명
`when_package`+`when_text`를 단다. `resume_auto` 기본 ON이라 냥손이
현재 화면을 보고 지금이 몇 번 step인지 스스로 판단해 가장 늦은
섹션에서 합류한다(program·batch 공통). 명시 진입은
`--start-at-step <step_id|번호>`, 끄기는 `--no-resume-auto`.
서명은 그 화면에서만 보이는 글자로 보수적으로 잡고, 위험·민감
단계(구매·삭제·전송·비밀번호·민감 앱)에는 서명을 달지 않는다.

## 둘이 합치는 법 (구름이·척척이)

척척이는 PC 접근이 없으므로 **GitHub `scripts/`가 공용 폴더**다. PC `C:\srt` 쪽 사본은
구름이가 pull해서 맞추는 거울일 뿐, 원본은 여기다.

1. 새 스크립트는 `scripts/<id>.py` 파일 1개와 `scripts/catalog.d/<id>.json` 조각 1개만 추가한다.
   조각 필드: `id, name, path, usage, safety, author`. 공용 파일은 손으로 고치지 않는다.
2. `python3 tools/build_scripts_catalog.py`를 돌리면 `catalog.json`과 이 README가 재생성된다.
3. 커밋·푸시 전에 `git pull --rebase`. 각자 자기 파일만 건드리므로 동시 작업해도 충돌이 없다.
   생성 파일(`catalog.json`·README)에서 충돌이 나면 아무 쪽이나 받고 빌더를 다시 돌리면 끝이다.
4. 같은 스크립트를 고칠 때는 만든 쪽이 먼저 고치고, 다른 쪽은 raw로 받아 sha256 확인 후 쓴다.
   고친 뒤에는 빌더를 다시 돌려 해시를 갱신한다.

구매·결제·삭제·송금·비밀번호·인증번호는 어떤 스크립트도 자동 실행하지 않는다.
자기 값(방 이름·기기·금액·계정)은 실행 시 인자/환경변수로만 넣고 저장소에 커밋하지 않는다.
카탈로그 해시 검증: `python3 tools/check_scripts_catalog.py`

## 확정 운용 규칙 (2027-01-01)

- 화면 읽기 타임아웃: 화면 읽기가 1분 이내에 끝나지 않으면 실패로 보고하고 멈춘다. 무한 대기·무보고 재시도 금지.
- ADB 키보드 복원: 폰 자동화 입력은 ADB 키보드를 쓰되, 작업을 최종 마친 경우 원래 키보드(플레이키보드)로 복원하고 전후 입력기 값을 확인해 보고한다.
- 팝업 닫기: 「x일간 열지 않기/오늘 하루 보지 않기/다시 보지 않기」 옵션이 미체크면 먼저 체크한 뒤 닫는다.
- 장바구니 테스트 선택 요약: 담기 테스트가 끝나면 담은 항목·수량·장바구니 개수 전후를 요약해 보고한다. 구매·결제·삭제는 하지 않는다.
- 세금계산서: 공급가액은 부가세 제외 금액으로 입력하고 작성일자를 입력한다. 최종 비밀번호 화면에서 멈추고, 입력 요약(공급가액·부가세·작성일자·영수/청구)을 먼저 알린 뒤 비밀번호는 사람이 직접 입력한다.
- 설치 완료 기준: 릴레이 페어링 토큰을 저장까지 해야 설치 완료다. 토큰 저장 전에는 완료로 보고하지 않는다.
- 관제 UI: 설치·활성화는 자동 진행하고, 안 되는 것만 객관식으로 묻는다. 폰 상태·빠른 실행을 앞에 두고 설치 순서는 접힌 토글로 둔다.
