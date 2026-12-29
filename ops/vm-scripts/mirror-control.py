#!/usr/bin/env python3
"""냥손 관제 미러 갱신 (keepalive가 1분마다 실행).

관제 표면은 토큰 없는 전용 포트 127.0.0.1:8788이다(안내 0.10.79,
relayPort 8787 무시). 이 스크립트가 8788의 GET /control/state·
GET /control/ui를 읽어
control-state.json·control-ui.html·relay-state.json 미러 사본을
공간 폴더에 원자적으로 교체한다. 상태 미러는 checked_at 5분
신선할 때만 관제가 현재값으로 쓰므로, 이 갱신이 멈추면 온라인
표시(녹색 점)가 확인 실패로 떨어진다.

지정 음악 앱(기본 제트오디오 com.jetappfactory.jetaudio):
media_shuffle_all·media_play·media_play_pause 요청 payload
{music_app_name, music_app_package, open_if_no_session, shuffle_all}을
릴레이 POST /control/action에 그대로 실어 보낸다. 릴레이 0.10.50은
아직 media_shuffle_all(앱 열기+전체곡 셔플)을 지원하지 않아
unknown_control_action으로 거부하므로, 그때는 media_play 재생 키로
한 번 폴백하고(활성 세션이 있으면 재생됨) 결과 메시지에 지정 앱과
미지원 사유를 그대로 남긴다. 릴레이 지원이 붙으면 같은 payload로
제트오디오를 먼저 열어 셔플 재생이 시작된다.

버튼 DB 큐(재생 버튼 수정): 관제판 버튼(재생 등 변경 액션)은
백엔드가 토큰을 못 읽어 직접 실행이 막히고 대행 작업도 시작
실패한 실측이 있어, 백엔드가 DB(panel_state)에 요청을 기록하면
이 스크립트가 읽어 관리자 토큰으로 POST /control/action을 실행하고
화이트리스트 결과만 control-result.json으로 돌려준다. 요청은
3분 안에 신선할 때만 실행하고, claim한 요청은 다시 실행하지
않는다(media 토글 중복 방지).

토큰 값은 헤더로만 쓰고 출력·저장하지 않는다. board 칸(광고
쪽지 관련)은 미러 파일에서 제거한다. 성공하면 값 한 줄 JSON을
출력하고 0, 실패하면 사유 한 줄을 출력하고 1로 끝난다.
"""

import datetime
import json
import os
import pathlib
import re
import shutil
import time
import sqlite3
import sys
import urllib.error
import urllib.request

HOME = pathlib.Path.home()
SPACE = pathlib.Path(__file__).resolve().parent
BASE = "http://127.0.0.1:8788"
# install이 새로 두는 ~/.config/nyangson/admin-token이 현재 원본이다.
# 릴레이 폴더 admin.token은 옛 설치 잔재일 수 있어(값이 다르면 403)
# 뒤에 두고, 인증 실패 시 다음 후보로 재시도한다.
TOKEN_CANDIDATES = [
    HOME / ".config" / "nyangson" / "admin-token",
    HOME / ".config" / "nyangson" / "admin.token",
    HOME / "jarvis-phone-relay" / "admin.token",
]


def read_tokens() -> list:
    tokens = []
    for candidate in TOKEN_CANDIDATES:
        try:
            token = candidate.read_text().strip()
        except OSError:
            continue
        if (
            16 <= len(token) <= 200
            and not any(ch.isspace() for ch in token)
            and token not in tokens
        ):
            tokens.append(token)
    # 8788은 토큰이 필요 없다. 토큰이 없어도 빈 문자열 하나로 진행.
    return tokens or [""]


def get_json(path: str, token: str) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(BASE + path, headers=headers)
    # 루프백 조회는 egress 프록시를 거치면 안 된다.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=15) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not isinstance(body, dict):
        raise RuntimeError("bad_body:" + path)
    return body


def write_atomic(path: pathlib.Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


QUEUE_ACTIONS = {
    "pair_new",
    "pairs_cleanup",
    "autoupdate_check",
    "rendezvous_publish",
    "media_play_pause",
    "media_play",
    "media_pause",
    "media_next",
    "media_previous",
    "media_stop",
    "media_fast_forward",
    "media_rewind",
    "media_volume_up",
    "media_volume_down",
    "media_volume_mute",
    "media_shuffle_all",
    # 새로 붙은 작업 액션(2026-12-25): 화면 끄기·폰 음성 재생/정지.
    "screen_off",
    "audio_play",
    "audio_stop",
    # 릴레이 관제 하단 버튼 이름(안내 0.10.79).
    "quick_screen_off",
    "quick_audio_tts",
}
QUEUE_FRESH_SECONDS = 180


def _text(value, limit):
    return value[:limit] if isinstance(value, str) and value else None


def _count(value):
    return int(value) if isinstance(value, (int, float)) and value >= 0 else None


def _bool(value):
    return value if isinstance(value, bool) else None


def public_relay_url():
    """현재 공개 주소(상태 파일). 랑데부 재송출은 relay_url이 없으면
    board_disabled_or_bad_url로 published 0이 된다(2026-12-25 실측)."""
    for candidate in (
        HOME / ".config" / "nyangson" / "relay-state.json",
        SPACE / "relay-state.json",
        SPACE / "control-state.json",
    ):
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except Exception:
            continue
        url = data.get("public_url") or data.get("relay_url")
        if isinstance(url, str) and url.startswith("https://"):
            return url.rstrip("/")
    return None


def post_action(action: str, token: str, payload=None):
    body = {"action": action}
    if payload:
        body["payload"] = payload
    if action == "rendezvous_publish":
        url = public_relay_url()
        if url:
            body["relay_url"] = url
        # 비콘 재송출은 force가 없으면 already_fresh_use_force로
        # published=0이다. DB 큐 payload의 force를 그대로 전달하고,
        # 큐 경로에서는 재송출 의도 자체가 force다.
        body["force"] = True
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(
        BASE + "/control/action",
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=20) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            body = json.loads(error.read().decode("utf-8"))
        except Exception:
            body = {}
        return error.code, body if isinstance(body, dict) else {}


def whitelist_result(action: str, status: int, body: dict) -> dict:
    """릴레이 응답에서 화면에 필요한 값만 고른다. muse_token·pair_id
    같은 비밀·식별자는 여기서 걸러진다."""
    result = {
        "action": action,
        "ok": status < 400 and body.get("ok") is not False,
        "message": _text(body.get("message"), 200),
        "status": _text(body.get("status"), 120),
        "device": _text(body.get("device"), 120),
        "volume_percent": None,
        "music_active_after": None,
        "verified": None,
        "dispatched": None,
        "screen_on": None,
        "already": None,
        "playing": None,
        "finished": None,
        "source": None,
        "duration_ms": None,
        "error": None,
        "step_error": None,
        "busy": _bool(body.get("busy")),
        "started": _bool(body.get("started")),
        "published": _count(body.get("published")),
        "skipped": _count(body.get("skipped")),
        "failed": _count(body.get("failed")),
        "deleted": _count(body.get("deleted")),
        "task_id": _text(body.get("task_id"), 120),
        "queued": _bool(body.get("queued")),
    }
    inner = body.get("result") if isinstance(body.get("result"), dict) else {}
    result["error"] = (
        _text(inner.get("error"), 200)
        or _text(body.get("error"), 200)
        or _text(body.get("last_error"), 200)
    )
    steps = inner.get("steps") if isinstance(inner.get("steps"), list) else []
    step = steps[0] if steps and isinstance(steps[0], dict) else {}
    # 빠른 실행 연타 사유(superseded_by_newer_quick/quick_busy) 보존.
    result["step_error"] = _text(step.get("error"), 200)
    result["volume_percent"] = _count(step.get("volume_percent"))
    result["music_active_after"] = _bool(step.get("music_active_after"))
    result["verified"] = _bool(step.get("verified"))
    result["dispatched"] = _bool(step.get("dispatched"))
    # screen_off/audio_* 결과는 steps[0] 또는 result 본문에 온다.
    flat = step or inner
    result["screen_on"] = _bool(flat.get("screen_on"))
    result["already"] = _bool(flat.get("already"))
    result["playing"] = _bool(flat.get("playing"))
    result["finished"] = _bool(flat.get("finished"))
    result["source"] = _text(flat.get("source"), 40)
    result["duration_ms"] = _count(flat.get("duration_ms"))
    if result["verified"] is None:
        result["verified"] = _bool(flat.get("verified"))
    if action == "pair_new":
        code = body.get("code")
        link = body.get("pairing_link")
        if (
            isinstance(code, str)
            and re.fullmatch(r"\d{8}", code)
            and isinstance(link, str)
            and link.startswith("nyangson://pair?")
        ):
            result["code"] = code
            result["pairing_link"] = link[:2000]
            result["expires_in"] = _count(body.get("expires_in")) or 600
            created = body.get("created_at")
            result["created_at"] = (
                created if isinstance(created, (int, float)) else None
            )
        elif result["ok"]:
            result["ok"] = False
            result["message"] = result["message"] or "페어링 링크를 만들지 못했어요"
    if action == "rendezvous_publish" and isinstance(
        body.get("published"), (int, float)
    ):
        result["message"] = (
            f"비콘 {int(body['published'])}개 재송출"
            f" · 건너뜀 {int(body.get('skipped') or 0)}개"
            f" · 실패 {int(body.get('failed') or 0)}개"
        )
        result["ok"] = status < 400 and not result["error"]
    if (
        not result["ok"]
        and action in ("screen_off", "audio_play", "audio_stop")
        and result["error"] == "unknown_control_action"
    ):
        result["message"] = (
            "작업 액션은 붙었지만 릴레이 관제 버튼 중계"
            "(/control/action 허용목록)에는 아직 없어요. "
            "척척이에게 말하면 작업으로 바로 실행해요"
        )
    if not result["ok"] and not result["message"]:
        result["message"] = result["error"] or f"릴레이가 거부했어요 ({status})"
    return result


PACKAGE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+")


def whitelist_payload(raw):
    """DB 큐 payload에서 지정 음악 앱 필드만 골라 릴레이로 보낸다."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    if parsed.get("force") is True:
        return {"force": True}
    # audio_play/quick_audio_tts payload: 읽을 문장만(최대 1000자).
    text = parsed.get("text")
    if isinstance(text, str) and text.strip():
        return {"text": text[:1000], "language": "ko-KR"}
    package = parsed.get("music_app_package")
    if not isinstance(package, str) or not PACKAGE_RE.fullmatch(package):
        return None
    name = parsed.get("music_app_name")
    return {
        "music_app_name": name[:40] if isinstance(name, str) and name else "제트오디오",
        "music_app_package": package[:120],
        "open_if_no_session": True,
        "shuffle_all": parsed.get("shuffle_all") is True,
    }


def read_db_request():
    """공간 DB의 버튼 요청(panel_state)을 읽기 전용으로 읽는다."""
    db_path = SPACE / "app.db"
    if not db_path.exists():
        return None
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        columns = {
            row[1]
            for row in con.execute("PRAGMA table_info(panel_state)").fetchall()
        }
        payload_expr = (
            "control_request_payload_json"
            if "control_request_payload_json" in columns
            else "NULL"
        )
        row = con.execute(
            "SELECT control_request_action, control_request_at, "
            f"control_result_at, {payload_expr} FROM panel_state WHERE id = 1"
        ).fetchone()
    finally:
        con.close()
    if not row:
        return None
    return {
        "action": row[0],
        "requested_at": row[1],
        "result_at": row[2],
        "payload": whitelist_payload(row[3]),
    }


def process_queue(tokens: list):
    """DB 버튼 요청이 신선하면 claim해 한 번만 실행한다.

    반환값은 출력 요약용 dict 또는 None(요청 없음/이미 처리됨).
    어떤 경우에도 예외를 던지지 않는다(미러 갱신을 막지 않기 위해)."""
    try:
        request = read_db_request()
    except Exception:
        return None
    if not request or not request.get("action") or not request.get("requested_at"):
        return None
    action = request["action"]
    requested_at = request["requested_at"]
    # 결과가 이미 이번 요청 뒤에 기록됐으면 처리 완료다.
    if request.get("result_at") and request["result_at"] >= requested_at:
        return None
    fresh = False
    try:
        parsed = datetime.datetime.fromisoformat(
            str(requested_at).replace("Z", "+00:00")
        )
        age = (
            datetime.datetime.now(datetime.timezone.utc) - parsed
        ).total_seconds()
        fresh = -30 <= age <= QUEUE_FRESH_SECONDS
    except ValueError:
        fresh = False
    if action not in QUEUE_ACTIONS or not fresh:
        return None
    # claim: 같은 요청 시각을 두 번 실행하지 않는다. 실행 전에
    # claim 파일을 남겨 스크립트가 중간에 죽어도 재실행하지 않는다.
    claim_path = SPACE / ".control-claimed.json"
    try:
        claimed = json.loads(claim_path.read_text(encoding="utf-8"))
    except Exception:
        claimed = {}
    if claimed.get("requested_at") == requested_at and claimed.get("action") == action:
        return None
    summary = {"ok": False, "action": action}
    try:
        write_atomic(
            claim_path,
            json.dumps({"action": action, "requested_at": requested_at}),
        )
        payload = request.get("payload")
        result = None
        for token in tokens:
            try:
                status, body = post_action(action, token, payload)
            except Exception as error:
                # 전송 뒤 실패는 실행 여부를 알 수 없어 재시도 금지.
                result = {
                    "action": action,
                    "ok": False,
                    "message": f"릴레이 호출 실패: {str(error)[:120]}",
                }
                break
            # 늦은 결과(릴레이 0.10.60): 5초를 넘는 미디어 실행은
            # queued/delivered+task_id로 돌아온다. media_status로
            # 최대 25초 폴링해 늦은 성공을 결과로 남긴다(거짓 실패
            # 방지). 폴링 실패는 원래 결과로 닫는다.
            if (
                action.startswith("media_")
                and status < 400
                and body.get("status") in ("queued", "delivered")
                and isinstance(body.get("task_id"), str)
            ):
                deadline = time.time() + 25
                while time.time() < deadline:
                    time.sleep(2)
                    try:
                        poll_status, poll_body = post_action(
                            "media_status",
                            token,
                            {
                                "task_id": body["task_id"],
                                "wait_seconds": 2,
                            },
                        )
                    except Exception:
                        break
                    if poll_status >= 400:
                        break
                    body = poll_body
                    status = poll_status
                    if body.get("status") in ("done", "failed", "expired"):
                        break
            result = whitelist_result(action, status, body)
            if status in (401, 403):
                continue  # 실행되지 않았음이 확실해 다음 토큰 시도
            # 셔플 폴백: 릴레이가 media_shuffle_all을 모르면(0.10.50
            # unknown_control_action) 재생 키를 한 번 보내 활성
            # 세션(제트오디오 등)이 있으면 재생되게 하고, 사유를 남긴다.
            if (
                action == "media_shuffle_all"
                and not result.get("ok")
                and (
                    result.get("error") == "unknown_control_action"
                    or status == 400
                )
            ):
                try:
                    fb_status, fb_body = post_action(
                        "media_play", token, payload
                    )
                    fb = whitelist_result("media_play", fb_status, fb_body)
                except Exception:
                    fb = None
                app_name = (payload or {}).get("music_app_name", "제트오디오")
                if fb and fb.get("music_active_after") is True:
                    result = {
                        **fb,
                        "action": action,
                        "message": f"{app_name} 재생 중이에요 (셔플은 릴레이 지원 대기)",
                    }
                else:
                    result = {
                        **(fb or result),
                        "action": action,
                        "ok": False,
                        "message": (
                            f"활성 세션이 없어 {app_name} 재생이 시작되지 "
                            "않았어요. 릴레이의 앱 열기+셔플 지원이 필요해요"
                        ),
                    }
            elif (
                payload
                and action in ("media_play", "media_play_pause")
                and result.get("music_active_after") is False
            ):
                result["message"] = (
                    f"활성 세션이 없어 {payload['music_app_name']} 재생이 "
                    "시작되지 않았어요. 릴레이의 앱 열기 지원이 필요해요"
                )
            break
        if result is None:
            result = {
                "action": action,
                "ok": False,
                "message": "8788 관제 포트에 닿지 못했어요",
            }
        result["requested_at"] = requested_at
        result["completed_at"] = datetime.datetime.now(
            datetime.timezone.utc
        ).isoformat().replace("+00:00", "Z")
        write_atomic(
            SPACE / "control-result.json",
            json.dumps(result, ensure_ascii=False, indent=1),
        )
        summary = {"ok": bool(result.get("ok")), "action": action}
        return summary
    except Exception as error:
        summary["reason"] = str(error)[:120]
        return summary


def main() -> int:
    try:
        tokens = read_tokens()
        # 버튼 큐를 먼저 실행해 아래 상태 미러가 실행 뒤 값을 담게 한다.
        queue_summary = process_queue(tokens)
        state = ui = None
        last_error = None
        for token in tokens:
            try:
                state = get_json("/control/state", token)
                ui = get_json("/control/ui", token)
                break
            except Exception as error:  # 403이면 다음 토큰 후보 시도
                last_error = error
                state = ui = None
        if state is None or ui is None:
            raise last_error or RuntimeError("control_unreachable")
        html = ui.get("html") or ""
        if "<html" not in html.lower():
            raise RuntimeError("ui_html_missing")
        state.pop("board", None)
        write_atomic(
            SPACE / "control-state.json",
            json.dumps(state, ensure_ascii=False, indent=1),
        )
        write_atomic(SPACE / "control-ui.html", html)
        relay_state = HOME / ".config" / "nyangson" / "relay-state.json"
        if relay_state.exists():
            shutil.copyfile(relay_state, SPACE / "relay-state.json")
        device = state.get("device_summary") or {}
        print(
            json.dumps(
                {
                    "ok": True,
                    "relay_version": state.get("relay_version")
                    or state.get("version"),
                    "space_version": state.get("space_version"),
                    "ui_version": ui.get("ui_version"),
                    "online_devices": state.get("online_devices"),
                    "paired_devices": state.get("paired_devices"),
                    "pending_pairs": state.get("pending_pairs"),
                    "apk_version": device.get("apk_version"),
                    "accessibility_enabled": device.get(
                        "accessibility_enabled"
                    ),
                    "checked_at": state.get("checked_at"),
                    "control_queue": queue_summary,
                },
                ensure_ascii=False,
            )
        )
        return 0
    except Exception as error:  # 사유만 한 줄, 토큰·본문은 출력 금지
        print(json.dumps({"ok": False, "reason": str(error)[:200]}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
