# VM 전용 운영 스크립트 백업 (ops/vm-scripts)

백업일: 2026-12-29 (사용자 승인 보완 항목 4)

척척이3 VM에만 있던 운영 스크립트 사본이다. 복사 전 각 파일에서 토큰·키·비밀번호·MAC 주소 리터럴 포함 여부를 검사했고, 아래 파일들은 비밀 리터럴이 없어 복사했다. 토큰·비밀은 스크립트 안에 없고 실행 시 VM의 별도 파일(예: `~/.config/nyangson/` 아래 토큰 파일)이나 환경변수에서 읽는다. 그 비밀 파일 자체는 이 저장소에 넣지 않는다.

## 백업된 파일

| 파일 | VM 원본 위치 | 크기(bytes) | SHA-256 |
|---|---|---:|---|
| `pc_https.py` | `~/.config/nyangson/pc_https.py` | 886 | `41af7add006703aa5061e3957639c060460c438f11b65295995cbc83bcf0a869` |
| `pc_via_phone.py` | `~/.config/nyangson/pc_via_phone.py` | 1778 | `cb0bac309017d6ba7b39c7066a89d1589eb1363cfdbcc9d1c8c83a67e57a5446` |
| `connect-proxy.py` | `~/jarvis-phone-relay/connect-proxy.py` | 2689 | `4de765ce0030bfeb6366fbcc8822875ca43ff8af265b680f35bfa229fd75a859` |
| `install-services.sh` | `~/jarvis-phone-relay/install-services.sh` | 780 | `9f40d2fa45170bc0dc742306c40ba4142f94ca304202ab21ac8b22f3341e589b` |
| `run-relay.sh` | `~/jarvis-phone-relay/run-relay.sh` | 716 | `215501f67cdc28cca73407e1e5a8738fc401741ebf54a14e8e6464e3a2014b1a` |
| `run-tunnel.sh` | `~/jarvis-phone-relay/run-tunnel.sh` | 727 | `aee2bff35ba9308fbf8f10cf7ced6bf31e96f936875012f6cd2b00b03c830d41` |
| `start-tunnel.sh` | `~/jarvis-phone-relay/start-tunnel.sh` | 1645 | `ea3f9f9a5931426d6ae1c72cbb0761055f1706a26b534bdeef6c301a456a0780` |
| `status.sh` | `~/jarvis-phone-relay/status.sh` | 860 | `d5e10009a2d1d7131487f361ca26c648c4b1fdfe504ab5d8efdf34b2fd813a2c` |
| `mirror-control.py` | `~/workspace/ts-spaces/nyangson-jabiseu-gwanjepan/mirror-control.py` | 22189 | `30219db7a2981e07adba1fe9f42e3575604dd296375b78cf293084240cf4521c` |
| `nyangson-task.py` | `~/workspace/tools/nyangson-task.py` | 1226 | `ca998a99bb00439cb1d462b95f0e43c2ce8c9603c24822ee4a5ce3de23b3504b` |

## 복사하지 않은 파일 (위치·이유만 기록)

| 파일 | VM 위치 | 이유 |
|---|---|---|
| `tailscale-adb-forward.py` | `~/workspace/tools/tailscale-adb-forward.py` | 기본 대상 주소로 개인 테일넷 IP가 하드코딩돼 있어 공개 저장소에 그대로 복사하지 않음. 복원 시 대상 주소는 인자로 넘기거나 VM에서 다시 지정할 것 |

## 복원 메모

- `run-relay.sh`·`run-tunnel.sh`·`start-tunnel.sh`·`status.sh`·`install-services.sh`·`connect-proxy.py`는 원래 `~/jarvis-phone-relay/`에 함께 두고 쓰는 한 벌이다(`install-services.sh`는 같은 폴더의 `nyangson-relay.service`를 참조).
- `pc_https.py`·`pc_via_phone.py`는 `~/.config/nyangson/`의 토큰·비밀 파일을 읽으므로, 스크립트만으로는 동작하지 않고 비밀 파일을 따로 복원해야 한다.
- `mirror-control.py`는 관제 공간 폴더(`~/workspace/ts-spaces/nyangson-jabiseu-gwanjepan/`)에서 도는 사본이며, 토큰은 VM 파일에서 읽는다.
- `nyangson-task.py`는 `~/workspace/tools/`에서 릴레이 로컬 주소로 작업을 넣는 도구이며, 관리자 토큰은 VM 파일에서 읽는다.
