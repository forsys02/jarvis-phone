#!/usr/bin/env python3
"""Jarvis phone stage-1 relay: outbound-only task queue between Muse and phone.

Stdlib only. The phone polls out; nothing connects into the phone.
Tokens are stored only as SHA-256 hashes. State persists to a JSON file.

Env:
  RELAY_PORT            listen port (default 8787)
  RELAY_HOST            listen host (default 127.0.0.1)
  RELAY_DATA            JSON state file (default ./relay_data.json next to cwd)
  RELAY_PAIR_TTL        pairing code lifetime seconds (default 600)
  RELAY_TASK_TTL        default task lifetime seconds (default 600)
  RELAY_ADMIN_TOKEN     if set, POST /pair/new requires this Bearer token;
                        if unset, /pair/new is loopback-only (never public)
  RELAY_PUBLIC_URL      public HTTPS relay URL; used to build one-tap pairing_link
  RELAY_RESULT_TTL      seconds a completed result is kept before purge
                        (default 3600; also purged once Muse reads it)
  RELAY_RENDEZVOUS_URL  fixed HTTPS URL of the signed rendezvous pointer
                        file (e.g. a GitHub Pages JSON). Included in the
                        pairing link so the phone can find the relay again
                        after a VM reset / quick-tunnel address change,
                        without re-pairing. See README "랑데부 포인터".

API (JSON, Authorization: Bearer <token>):
  GET  /health                     -> {ok, version, ...counts}
  POST /pair/new {relay_url?, rendezvous_url?}
                                   -> {pair_id, code, muse_token, expires_at,
                                       pairing_link, pairing_text}  (one-tap pairing)
  POST /pair/claim {code, device}  -> {pair_id, device_token, device,
                                       rendezvous_url}
  POST /rendezvous/pointer {relay_url, pair_id?}   (admin only)
                                   -> signed pointer JSON to publish at the
                                      fixed rendezvous URL. The phone verifies
                                      the HMAC before switching relay address.
  POST /tasks          (muse)      -> task   (idempotency_key supported)
  GET  /tasks/next     (device)    -> task | 204   (?timeout=5 long-poll, max 10)
  POST /tasks/{id}/result (device) -> task
  GET  /tasks/{id}     (muse)      -> task

Stage-1+routine guard: snapshot/tap/type/scroll/wait/wait_text/back/home/
open_app/deep_link/batch + system actions (wifi/bluetooth/dnd/volume/
brightness/flashlight/youtube_play/notify) + routine_create/list/delete/
set_enabled/run (Muse-authored time routines stored on phone, checkpoint
steps pause for Muse decision via /checkpoints); dangerous tap/type targets
(purchase/payment/delete/transfer/password, Korean equivalents) are
rejected at enqueue time and cannot be unlocked by any flag.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

VERSION = "0.9.2"
BLUEPRINT_VERSION = "0.9.2"  # 공간 생성 프롬프트/설계도 버전 (공간 업데이트 버튼 대조용)
UPDATE_MANIFEST_URL = os.environ.get(
    "RELAY_UPDATE_MANIFEST_URL",
    "https://forsys02.github.io/jarvis-phone/MANIFEST.json")
ALLOWED_ACTIONS = {"snapshot", "tap", "type", "search", "tap_best",
                   "scroll_find_tap", "scroll", "wait",
                   "wait_text", "wait_package", "back", "home", "open_app",
                   "deep_link", "batch",
                   "wifi_on", "wifi_off", "bluetooth_on", "bluetooth_off",
                   "dnd_on", "dnd_off", "volume_set", "brightness_set",
                   "flashlight_on", "flashlight_off", "youtube_play", "notify",
                   "routine_create", "routine_list", "routine_delete",
                   "routine_set_enabled", "routine_run"}
ROUTINE_STEP_ACTIONS = (ALLOWED_ACTIONS - {"batch", "routine_create", "routine_list",
                        "routine_delete", "routine_set_enabled", "routine_run"}) | {"checkpoint"}
BLOCKED_SCHEMES = {"file", "content", "intent", "javascript", "data", "blob", "about"}
DANGER_WORDS = (
    "구매", "결제", "삭제", "송금", "이체", "비밀번호", "인증번호",
    "purchase", "payment", "pay now", "delete", "transfer", "password",
    "checkout", "buy now",
)
MAX_BODY = 256 * 1024


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now() -> float:
    return time.time()


class Store:
    def __init__(self, path: str):
        self.path = path
        # RLock+Condition: 폴링 sleep 없이 작업/판단 도착 순간 깨운다.
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.data = {"pairs": {}, "tasks": {}, "checkpoints": {}}
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self.data["pairs"] = loaded.get("pairs", {})
                    self.data["tasks"] = loaded.get("tasks", {})
                    self.data["checkpoints"] = loaded.get("checkpoints", {})
            except (OSError, ValueError):
                pass  # corrupt state file: start empty rather than crash

    def save_locked(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False)
        os.replace(tmp, self.path)


class Relay:
    def __init__(self, data_path: str, pair_ttl: int = 600, task_ttl: int = 600,
                 admin_token: str = None, result_ttl: int = 3600,
                 claim_max_failures: int = 10, claim_window: int = 600):
        self.store = Store(data_path)
        self.pair_ttl = pair_ttl
        self.task_ttl = task_ttl
        self.admin_token = admin_token or None
        self.result_ttl = result_ttl
        self.claim_max_failures = claim_max_failures
        self.claim_window = claim_window
        self._claim_failures = {}  # client_ip -> [failure timestamps]

    def admin_ok(self, token, client_ip):
        """Pairing-code issuance is admin-only: Bearer RELAY_ADMIN_TOKEN if
        configured, otherwise loopback callers only. Never public."""
        if self.admin_token:
            return bool(token) and hmac.compare_digest(token, self.admin_token)
        return client_ip in ("127.0.0.1", "::1", "localhost")

    # ---- auth helpers -------------------------------------------------
    def _pair_by_token(self, token, field):
        if not token:
            return None
        digest = _hash(token)
        for pair in self.store.data["pairs"].values():
            stored = pair.get(field)
            if stored and hmac.compare_digest(stored, digest):
                return pair
        return None

    def pair_for_muse(self, token):
        return self._pair_by_token(token, "muse_token_hash")

    def pair_for_device(self, token):
        return self._pair_by_token(token, "device_token_hash")

    # ---- pairing ------------------------------------------------------
    @staticmethod
    def _valid_https_url(url):
        return (isinstance(url, str) and url.startswith("https://")
                and len(url) <= 2048 and not any(c.isspace() for c in url))

    def pair_new(self, relay_url=None, rendezvous_url=None):
        rendezvous = (rendezvous_url
                      or os.environ.get("RELAY_RENDEZVOUS_URL") or "").strip().rstrip("/")
        if rendezvous and not self._valid_https_url(rendezvous):
            rendezvous = ""  # bad pointer URL: pairing still works, no auto-reconnect
        code = "%06d" % secrets.randbelow(1_000_000)
        muse_token = secrets.token_urlsafe(32)
        pair_id = uuid.uuid4().hex
        expires_at = _now() + self.pair_ttl
        with self.store.lock:
            self.store.data["pairs"][pair_id] = {
                "pair_id": pair_id,
                "code_hash": _hash(code),
                "code_expires_at": expires_at,
                "code_used": False,
                "muse_token_hash": _hash(muse_token),
                "device_token_hash": None,
                "device": None,
                "rendezvous_url": rendezvous or None,
                "rendezvous_seq": 0,
                "created_at": _now(),
            }
            self.store.save_locked()
        result = {"pair_id": pair_id, "code": code, "muse_token": muse_token,
                  "expires_at": expires_at}
        # 한 번에 페어링: 사용자는 URL과 코드를 따로 입력하지 않는다.
        # Muse/공간은 pairing_link 하나만 탭 가능한 링크/복사 버튼/QR로 보여준다.
        public = (relay_url or os.environ.get("RELAY_PUBLIC_URL") or "").strip().rstrip("/")
        if public.startswith(("https://", "http://")):
            link = "nyangson://pair?relay=%s&code=%s" % (quote(public, safe=""), code)
            if rendezvous:
                link += "&rendezvous=" + quote(rendezvous, safe="")
                result["rendezvous_url"] = rendezvous
            result["relay_url"] = public
            result["pairing_link"] = link
            result["pairing_text"] = "냥손 한 번에 연결: " + link
        return result

    def _claim_rate_limited(self, client_ip):
        now = _now()
        fails = [t for t in self._claim_failures.get(client_ip, [])
                 if now - t < self.claim_window]
        self._claim_failures[client_ip] = fails
        return len(fails) >= self.claim_max_failures

    def _claim_failed(self, client_ip):
        self._claim_failures.setdefault(client_ip, []).append(_now())

    def pair_claim(self, code, device, client_ip="unknown"):
        if not code or not device:
            return None, (400, "code_and_device_required")
        if self._claim_rate_limited(client_ip):
            return None, (429, "too_many_claim_attempts")
        digest = _hash(str(code))
        with self.store.lock:
            for pair in self.store.data["pairs"].values():
                if not hmac.compare_digest(pair["code_hash"], digest):
                    continue
                if pair["code_used"]:
                    self._claim_failed(client_ip)
                    return None, (409, "code_already_used")
                if _now() > pair["code_expires_at"]:
                    self._claim_failed(client_ip)
                    return None, (410, "code_expired")
                device_token = secrets.token_urlsafe(32)
                pair["code_used"] = True
                pair["device_token_hash"] = _hash(device_token)
                pair["device"] = str(device)[:128]
                pair["claimed_at"] = _now()
                self.store.save_locked()
                self._claim_failures.pop(client_ip, None)
                return {"pair_id": pair["pair_id"],
                        "device_token": device_token,
                        "device": pair["device"],
                        "rendezvous_url": pair.get("rendezvous_url")}, None
        self._claim_failed(client_ip)
        return None, (404, "code_not_found")

    # ---- rendezvous pointer (VM reset / tunnel address change) --------
    def rendezvous_pointer(self, relay_url, pair_id=None):
        """Signed pointer the phone can trust from a fixed public URL.

        The VM may be reset and a quick-tunnel address changes with it; the
        phone only knows the old address. Muse republishes this JSON at the
        fixed rendezvous URL (own domain / GitHub Pages) after every boot or
        address change. The phone fetches it after repeated poll failures,
        verifies the HMAC, and swaps only the relay address — the device
        token in relay_data.json survives the reset, so no re-pairing and
        no user tap is needed.

        Key: SHA-256(device_token) raw bytes. The phone derives it from its
        token; the relay already stores exactly that hash, so no new secret
        is stored. Anyone who can merely write the public pointer file
        cannot forge a signature and redirect the phone (which would leak
        the device token to a fake relay). seq is monotonic per pair so an
        old pointer cannot be replayed over a newer one.
        """
        public = (relay_url or "").strip().rstrip("/")
        if not self._valid_https_url(public):
            return None, (400, "rendezvous_relay_url_must_be_https")
        with self.store.lock:
            pair = None
            if pair_id:
                pair = self.store.data["pairs"].get(str(pair_id))
            else:
                claimed = [p for p in self.store.data["pairs"].values()
                           if p.get("device_token_hash")]
                if claimed:
                    pair = max(claimed, key=lambda p: p.get("claimed_at", 0))
            if not pair:
                return None, (404, "pair_not_found")
            if not pair.get("device_token_hash"):
                return None, (409, "pair_not_claimed_yet")
            pair["rendezvous_seq"] = int(pair.get("rendezvous_seq", 0)) + 1
            seq = pair["rendezvous_seq"]
            issued_at = int(_now())
            message = "nyangson-rendezvous-v1\n%s\n%s\n%d\n%d" % (
                pair["pair_id"], public, seq, issued_at)
            sig = hmac.new(bytes.fromhex(pair["device_token_hash"]),
                           message.encode("utf-8"), hashlib.sha256).hexdigest()
            self.store.save_locked()
            return {"v": 1, "pair_id": pair["pair_id"], "relay_url": public,
                    "seq": seq, "issued_at": issued_at, "sig": sig}, None

    # ---- tasks --------------------------------------------------------
    @classmethod
    def _danger_check(cls, action, payload):
        if action not in ALLOWED_ACTIONS and action != "checkpoint":
            return "action_not_allowed_stage1"
        if action == "batch":
            steps = payload.get("steps")
            if not isinstance(steps, list) or not steps:
                return "batch_needs_steps"
            if len(steps) > 50:
                return "batch_too_many_steps"
            if sum(1 for st in steps if isinstance(st, dict)
                   and st.get("action") == "snapshot") > 2:
                return "batch_too_many_snapshots"
            for st in steps:
                if not isinstance(st, dict):
                    return "batch_step_must_be_object"
                step_action = str(st.get("action", ""))
                if step_action == "batch":
                    return "nested_batch_not_allowed"
                step_payload = st.get("payload") or {}
                if not isinstance(step_payload, dict):
                    return "payload_must_be_object"
                err = cls._danger_check(step_action, step_payload)
                if err:
                    return err
            return None
        if action == "tap":
            text = " ".join(str(payload.get(k, "")) for k in
                            ("label", "text", "target", "content_description"))
            if payload.get("is_password"):
                return "danger_blocked_password_field"
            if any(w in text.lower() for w in DANGER_WORDS):
                return "danger_blocked"
        elif action == "type":
            if payload.get("is_password"):
                return "danger_blocked_password_field"
            # 입력칸 라벨만 검사한다. 쓸 글자(value) 자체는 검사하지 않는다.
            label = " ".join(str(payload.get(k, "")) for k in
                             ("label", "target", "content_description", "hint"))
            if any(w in label.lower() for w in DANGER_WORDS):
                return "danger_blocked"
            value = payload.get("value", payload.get("text_to_type", ""))
            if not isinstance(value, str):
                return "value_must_be_string"
            if not value and not payload.get("clear"):
                return "value_required"
            if len(value) > 2000:
                return "value_too_long"
        elif action == "search":
            if payload.get("is_password"):
                return "danger_blocked_password_field"
            label = " ".join(str(payload.get(k, "")) for k in
                             ("label", "target", "content_description", "hint"))
            if any(w in label.lower() for w in DANGER_WORDS):
                return "danger_blocked"
            value = payload.get("value", payload.get("query", ""))
            if not isinstance(value, str) or not value.strip():
                return "search_needs_value"
            if len(value) > 2000:
                return "value_too_long"
        elif action in ("tap_best", "scroll_find_tap"):
            query = " ".join(str(payload.get(k, "")) for k in
                             ("query", "label", "text", "target"))
            if not query.strip():
                return "tap_best_needs_query"
            if any(w in query.lower() for w in DANGER_WORDS):
                return "danger_blocked"
            try:
                max_scrolls = int(payload.get("max_scrolls", 8))
            except (TypeError, ValueError):
                return "bad_max_scrolls"
            if not 0 <= max_scrolls <= 20:
                return "bad_max_scrolls"
            if str(payload.get("direction", "down")).lower() not in (
                    "down", "up", "left", "right"):
                return "bad_direction"
        elif action == "wait_package":
            pkg = str(payload.get("package") or payload.get("pkg")
                      or payload.get("target_package") or "")
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", pkg):
                return "bad_package"
        elif action == "snapshot":
            if str(payload.get("mode", "full")) not in (
                    "full", "compact", "touchable", "diff", "summary"):
                return "bad_snapshot_mode"
        elif action == "scroll":
            if str(payload.get("direction", "down")).lower() not in (
                    "down", "up", "left", "right"):
                return "bad_direction"
        elif action == "wait_text":
            if not str(payload.get("text", "")).strip():
                return "wait_text_needs_text"
        elif action == "open_app":
            pkg = str(payload.get("package") or payload.get("pkg")
                      or payload.get("target_package") or "")
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", pkg):
                return "bad_package"
        elif action == "deep_link":
            uri = str(payload.get("uri") or payload.get("url") or "")
            if not uri or len(uri) > 2048:
                return "bad_uri"
            scheme = uri.split(":", 1)[0].lower() if ":" in uri else ""
            if not re.fullmatch(r"[a-z][a-z0-9+.-]*", scheme):
                return "bad_uri_scheme"
            if scheme in BLOCKED_SCHEMES:
                return "danger_blocked_scheme"
        elif action in ("volume_set", "brightness_set"):
            try:
                pct = int(payload.get("percent"))
            except (TypeError, ValueError):
                return "bad_percent"
            if not 0 <= pct <= 100:
                return "bad_percent"
        elif action == "youtube_play":
            if not any(str(payload.get(k, "")).strip() for k in ("query", "url", "video_id")):
                return "youtube_needs_query_or_url"
            if len(str(payload.get("query", ""))) > 200:
                return "bad_query"
        elif action == "notify":
            if not str(payload.get("text", "")).strip():
                return "notify_needs_text"
        elif action == "checkpoint":
            if str(payload.get("on_timeout", "stop_and_report")) not in (
                    "stop_and_report", "continue"):
                return "bad_on_timeout"
        elif action.startswith("routine_"):
            return cls._routine_check(action, payload)
        return None

    @classmethod
    def _routine_check(cls, action, payload):
        if action == "routine_list":
            return None
        if action in ("routine_delete", "routine_set_enabled", "routine_run"):
            rid = str(payload.get("id", ""))
            return None if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rid) else "bad_routine_id"
        routine = payload.get("routine")
        if not isinstance(routine, dict):
            return "routine_required"
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(routine.get("id", ""))):
            return "bad_routine_id"
        if not str(routine.get("name", "")).strip() or len(str(routine["name"])) > 100:
            return "bad_routine_name"
        trigger = routine.get("trigger") or {}
        if trigger.get("type") != "time" or not re.fullmatch(
                r"([01]\d|2[0-3]):[0-5]\d", str(trigger.get("time", ""))):
            return "bad_trigger_time"
        days = trigger.get("days") or []
        if not isinstance(days, list) or any(
                not isinstance(d, int) or d < 1 or d > 7 for d in days):
            return "bad_trigger_days"
        if routine.get("missed_policy", "skip") not in ("skip", "run_late"):
            return "bad_missed_policy"
        steps = routine.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
            return "bad_routine_steps"
        for st in steps:
            if not isinstance(st, dict):
                return "routine_step_must_be_object"
            step_action = str(st.get("action", ""))
            if step_action not in ROUTINE_STEP_ACTIONS:
                return "routine_action_not_allowed: " + step_action
            step_payload = st.get("payload") or {}
            if not isinstance(step_payload, dict):
                return "payload_must_be_object"
            err = cls._danger_check(step_action, step_payload) \
                if step_action != "checkpoint" else cls._danger_check("checkpoint", step_payload)
            if err:
                return err
        return None

    def task_create(self, pair, body):
        action = str(body.get("action", "snapshot"))
        payload = body.get("payload") or {}
        if not isinstance(payload, dict):
            return None, (400, "payload_must_be_object")
        danger = self._danger_check(action, payload)
        if danger:
            status = 400 if danger.startswith((
                "value_", "bad_", "batch_needs", "batch_too", "batch_step",
                "wait_text_needs", "payload_must")) else 403
            return None, (status, danger)
        idem = body.get("idempotency_key")
        ttl = body.get("ttl_seconds", self.task_ttl)
        try:
            ttl = max(10, min(int(ttl), 3600))
        except (TypeError, ValueError):
            return None, (400, "bad_ttl_seconds")
        with self.store.lock:
            if idem:
                for task in self.store.data["tasks"].values():
                    if (task["pair_id"] == pair["pair_id"]
                            and task.get("idempotency_key") == idem):
                        return self._public(task), None  # idempotent replay
            task = {
                "id": uuid.uuid4().hex,
                "pair_id": pair["pair_id"],
                "action": action,
                "payload": payload,
                "target_package": body.get("target_package"),
                "observe": body.get("observe") or payload.get("observe"),
                "allowed_actions": sorted(ALLOWED_ACTIONS),
                "idempotency_key": idem,
                "status": "queued",
                "result": None,
                "created_at": _now(),
                "expires_at": _now() + ttl,
                "delivered_at": None,
                "completed_at": None,
            }
            self.store.data["tasks"][task["id"]] = task
            self.store.save_locked()
            self.store.cond.notify_all()  # 폰 롱폴링 즉시 깨움
            return self._public(task), None

    def _expire_locked(self, task):
        if task["status"] in ("queued", "delivered") and _now() > task["expires_at"]:
            task["status"] = "expired"
            return True
        return False

    def task_next(self, pair, timeout):
        deadline = _now() + timeout
        with self.store.cond:
            while True:
                changed = False
                candidate = None
                for task in sorted(self.store.data["tasks"].values(),
                                   key=lambda t: t["created_at"]):
                    if task["pair_id"] != pair["pair_id"]:
                        continue
                    if self._expire_locked(task):
                        changed = True
                        continue
                    if task["status"] == "queued" and candidate is None:
                        candidate = task
                if candidate is not None:
                    candidate["status"] = "delivered"
                    candidate["delivered_at"] = _now()
                    self.store.save_locked()
                    return self._public(candidate)
                if changed:
                    self.store.save_locked()
                left = deadline - _now()
                if left <= 0:
                    return None
                self.store.cond.wait(left)  # sleep 폴링 없음

    def task_result(self, pair, task_id, body):
        with self.store.lock:
            task = self.store.data["tasks"].get(task_id)
            if not task or task["pair_id"] != pair["pair_id"]:
                return None, (404, "task_not_found")
            if self._expire_locked(task):
                self.store.save_locked()
                return None, (410, "task_expired")
            if task["status"] in ("done", "failed"):
                return self._public(task), None  # idempotent result replay
            ok = body.get("ok", True)
            task["status"] = "done" if ok else "failed"
            task["result"] = body.get("result")
            task["completed_at"] = _now()
            self.store.save_locked()
            self.store.cond.notify_all()  # Muse 결과 롱폴링 즉시 깨움
            return self._public(task), None

    def _purge_result_locked(self, task):
        """Screen content does not linger: drop result+payload, keep metadata."""
        if task.get("result") is not None or task.get("payload"):
            task["result"] = None
            task["payload"] = {}
            task["result_purged"] = True
            return True
        return False

    def _purge_old_results_locked(self):
        changed = False
        for task in self.store.data["tasks"].values():
            done_at = task.get("completed_at")
            if (task["status"] in ("done", "failed") and done_at
                    and _now() - done_at > self.result_ttl):
                changed = self._purge_result_locked(task) or changed
        return changed

    def task_get(self, pair, task_id, timeout=0):
        """timeout>0이면 완료까지 롱폴링한다(Muse 쪽 폴링 왕복 제거)."""
        deadline = _now() + max(0.0, timeout)
        with self.store.cond:
            while True:
                task = self.store.data["tasks"].get(task_id)
                if not task or task["pair_id"] != pair["pair_id"]:
                    return None, (404, "task_not_found")
                self._expire_locked(task)
                if task["status"] in ("done", "failed", "expired"):
                    public = self._public(task)
                    if task["status"] in ("done", "failed"):
                        self._purge_result_locked(task)
                    self.store.save_locked()
                    return public, None
                left = deadline - _now()
                if left <= 0:
                    self.store.save_locked()
                    return self._public(task), None
                self.store.cond.wait(left)

    @staticmethod
    def _public(task):
        return {k: task.get(k) for k in (
            "id", "action", "payload", "target_package", "observe",
            "allowed_actions",
            "idempotency_key", "status", "result", "result_purged", "created_at",
            "expires_at", "delivered_at", "completed_at")}

    # ---- checkpoints (routine brain intervention) ----------------------
    def checkpoint_create(self, pair, body):
        question = str(body.get("question", ""))[:500]
        cp = {"id": uuid.uuid4().hex, "pair_id": pair["pair_id"],
              "routine_id": str(body.get("routine_id", ""))[:64],
              "question": question, "snapshot": body.get("snapshot"),
              "status": "pending", "decision": None, "branch_steps": None,
              "created_at": _now()}
        with self.store.lock:
            self.store.data.setdefault("checkpoints", {})[cp["id"]] = cp
            self.store.save_locked()
            self.store.cond.notify_all()
        return {k: cp[k] for k in ("id", "routine_id", "question", "status", "created_at")}

    def checkpoint_list(self, pair, timeout=0):
        deadline = _now() + max(0.0, timeout)
        with self.store.cond:
            while True:
                pending = [{k: cp.get(k) for k in ("id", "routine_id", "question",
                                                     "snapshot", "status",
                                                     "created_at")}
                           for cp in self.store.data.get("checkpoints", {}).values()
                           if cp["pair_id"] == pair["pair_id"]
                           and cp["status"] == "pending"]
                if pending:
                    return pending
                left = deadline - _now()
                if left <= 0:
                    return pending
                self.store.cond.wait(left)

    def checkpoint_decide(self, pair, cp_id, body):
        decision = str(body.get("decision", ""))
        if decision not in ("continue", "branch", "stop", "ask_user"):
            return None, (400, "bad_decision")
        branch = body.get("branch_steps") or []
        if decision == "branch":
            if not isinstance(branch, list) or not 1 <= len(branch) <= 10:
                return None, (400, "bad_branch_steps")
            for st in branch:
                if not isinstance(st, dict) or str(st.get("action", "")) not in ROUTINE_STEP_ACTIONS - {"checkpoint"}:
                    return None, (403, "branch_action_not_allowed")
                err = self._danger_check(str(st["action"]), st.get("payload") or {})
                if err:
                    return None, (403, err)
        with self.store.lock:
            cp = self.store.data.get("checkpoints", {}).get(cp_id)
            if not cp or cp["pair_id"] != pair["pair_id"]:
                return None, (404, "checkpoint_not_found")
            cp["status"] = "decided"; cp["decision"] = decision
            cp["branch_steps"] = branch if decision == "branch" else None
            cp["snapshot"] = None  # screen content does not linger
            self.store.save_locked()
            self.store.cond.notify_all()  # 폰 판단 롱폴링 즉시 깨움
            return {"id": cp_id, "status": "decided", "decision": decision}, None

    def checkpoint_get_device(self, pair, cp_id, timeout=0):
        deadline = _now() + max(0.0, timeout)
        with self.store.cond:
            while True:
                cp = self.store.data.get("checkpoints", {}).get(cp_id)
                if not cp or cp["pair_id"] != pair["pair_id"]:
                    return None, (404, "checkpoint_not_found")
                if cp["status"] == "decided":
                    out = {"id": cp_id, "status": cp["status"],
                           "decision": cp["decision"],
                           "branch_steps": cp["branch_steps"]}
                    del self.store.data["checkpoints"][cp_id]
                    self.store.save_locked()
                    return out, None
                left = deadline - _now()
                if left <= 0:
                    return {"id": cp_id, "status": cp["status"],
                            "decision": None, "branch_steps": None}, None
                self.store.cond.wait(left)

    def health(self):
        with self.store.lock:
            if self._purge_old_results_locked():
                self.store.save_locked()
            tasks = self.store.data["tasks"].values()
            return {"ok": True, "version": VERSION,
                    "blueprint_version": BLUEPRINT_VERSION,
                    "space_prompt_version": BLUEPRINT_VERSION,
                    "update_manifest_url": UPDATE_MANIFEST_URL,
                    "pairs": len(self.store.data["pairs"]),
                    "queued": sum(1 for t in tasks if t["status"] == "queued"),
                    "safeguards": {
                        "pair_new_admin_only": True,
                        "claim_rate_limit": self.claim_max_failures,
                        "result_purge_after_read": True,
                        "result_ttl_seconds": self.result_ttl,
                        "allowed_actions": sorted(ALLOWED_ACTIONS),
                        "routines": True, "checkpoints": True,
                        "rendezvous_pointer": True,
                        "speed": {"event_wait": True,
                                  "act_and_observe": True,
                                  "snapshot_modes": ["full", "compact",
                                                     "touchable", "diff",
                                                     "summary"],
                                  "second_cue_tap_best": True,
                                  "search_one_shot": True,
                                  "condition_long_poll": True}}}


def make_handler(relay: Relay):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _send(self, status, obj=None):
            body = b"" if obj is None else json.dumps(
                obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return None
            raw = self.rfile.read(length) if length else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                return None
            return parsed if isinstance(parsed, dict) else None

        def _token(self):
            auth = self.headers.get("Authorization", "")
            return auth[7:].strip() if auth.lower().startswith("bearer ") else None

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path == "/health":
                return self._send(200, relay.health())
            if path == "/tasks/next":
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                qs = parse_qs(parsed.query)
                try:
                    timeout = float(qs.get("timeout", ["5"])[0])
                except ValueError:
                    timeout = 5.0
                task = relay.task_next(pair, max(0.0, min(timeout, 10.0)))
                return self._send(204) if task is None else self._send(200, task)
            qs = parse_qs(parsed.query)
            try:
                timeout = max(0.0, min(float(qs.get("timeout", ["0"])[0]), 10.0))
            except ValueError:
                timeout = 0.0
            if path == "/checkpoints":
                pair = relay.pair_for_muse(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_muse_token"})
                return self._send(200, {"checkpoints":
                                        relay.checkpoint_list(pair, timeout)})
            if path.startswith("/checkpoints/"):
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                cp, err = relay.checkpoint_get_device(
                    pair, path[len("/checkpoints/"):], timeout)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, cp)
            if path.startswith("/tasks/"):
                pair = relay.pair_for_muse(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_muse_token"})
                task, err = relay.task_get(pair, path[len("/tasks/"):], timeout)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, task)
            return self._send(404, {"error": "not_found"})

        def do_POST(self):
            path = urlparse(self.path).path.rstrip("/") or "/"
            body = self._body()
            if body is None:
                return self._send(400, {"error": "bad_json_or_too_large"})
            if path == "/pair/new":
                if not relay.admin_ok(self._token(), self.client_address[0]):
                    return self._send(403, {"error": "admin_only"})
                return self._send(201, relay.pair_new(
                    body.get("relay_url"), body.get("rendezvous_url")))
            if path == "/rendezvous/pointer":
                # Admin-only like /pair/new: never expose via public proxy.
                if not relay.admin_ok(self._token(), self.client_address[0]):
                    return self._send(403, {"error": "admin_only"})
                pointer, err = relay.rendezvous_pointer(
                    body.get("relay_url"), body.get("pair_id"))
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, pointer)
            if path == "/pair/claim":
                result, err = relay.pair_claim(body.get("code"), body.get("device"),
                                               self.client_address[0])
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, result)
            if path == "/checkpoints":
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                return self._send(201, relay.checkpoint_create(pair, body))
            if path.startswith("/checkpoints/") and path.endswith("/decision"):
                pair = relay.pair_for_muse(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_muse_token"})
                cp_id = path[len("/checkpoints/"):-len("/decision")]
                cp, err = relay.checkpoint_decide(pair, cp_id, body)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, cp)
            if path == "/tasks":
                pair = relay.pair_for_muse(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_muse_token"})
                task, err = relay.task_create(pair, body)
                return self._send(err[0], {"error": err[1]}) if err else self._send(201, task)
            if path.startswith("/tasks/") and path.endswith("/result"):
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                task_id = path[len("/tasks/"):-len("/result")]
                task, err = relay.task_result(pair, task_id, body)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, task)
            return self._send(404, {"error": "not_found"})

    return Handler


def main():
    port = int(os.environ.get("RELAY_PORT", "8787"))
    host = os.environ.get("RELAY_HOST", "127.0.0.1")
    data = os.environ.get("RELAY_DATA", "relay_data.json")
    relay = Relay(data,
                  pair_ttl=int(os.environ.get("RELAY_PAIR_TTL", "600")),
                  task_ttl=int(os.environ.get("RELAY_TASK_TTL", "600")),
                  admin_token=os.environ.get("RELAY_ADMIN_TOKEN"),
                  result_ttl=int(os.environ.get("RELAY_RESULT_TTL", "3600")))
    server = ThreadingHTTPServer((host, port), make_handler(relay))
    print(f"jarvis relay {VERSION} listening on {host}:{port} data={data}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
