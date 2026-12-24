#!/usr/bin/env python3
"""Round-trip test: real HTTP server, pairing -> task -> result."""
import base64
import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import relay as relay_mod


def call(base, method, path, body=None, token=None):
    req = urllib.request.Request(base + path, method=method)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, data=data, timeout=10) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, json.loads(raw) if raw else None


class RelayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = os.path.join(cls.tmp.name, "relay_data.json")
        cls.relay = relay_mod.Relay(cls.data, pair_ttl=600, task_ttl=600)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                         relay_mod.make_handler(cls.relay))
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def pair(self):
        status, created = call(self.base, "POST", "/pair/new", {})
        self.assertEqual(status, 201)
        self.assertRegex(created["code"], r"^\d{6}$")
        status, claimed = call(self.base, "POST", "/pair/claim",
                               {"code": created["code"], "device": "test-phone"})
        self.assertEqual(status, 200)
        return created, claimed

    def test_pair_new_one_tap_link(self):
        status, created = call(self.base, "POST", "/pair/new",
                               {"relay_url": "https://relay.example.com/phone-relay/"})
        self.assertEqual(status, 201)
        self.assertEqual(
            created["pairing_link"],
            "nyangson://pair?relay=https%3A%2F%2Frelay.example.com%2Fphone-relay&code="
            + created["code"])
        self.assertIn(created["pairing_link"], created["pairing_text"])

    def test_health(self):
        status, body = call(self.base, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["version"], "0.10.16")
        self.assertEqual(body["blueprint_version"], "0.10.23")
        self.assertEqual(body["space_prompt_version"], "0.10.23")
        self.assertTrue(body["update_manifest_url"].endswith("/MANIFEST.json"))
        cap = body["capabilities"]
        self.assertEqual(cap["catalog_version"], "0.10.23")
        for group in ("screen", "system", "routines"):
            self.assertIn(group, cap)
        self.assertIn("search", cap["screen"])
        self.assertIn("tap_best", cap["screen"])
        self.assertIn("youtube_play", cap["system"])
        self.assertIn("routine_create", cap["routines"])
        self.assertTrue(cap["speed_rules_for_muse"])
        self.assertIn("임의 셸 명령(화이트리스트 외)", cap["not_supported"])

    def test_pair_task_result_round_trip(self):
        created, claimed = self.pair()
        muse, device = created["muse_token"], claimed["device_token"]

        status, task = call(self.base, "POST", "/tasks",
                            {"action": "snapshot", "target_package": "com.example",
                             "idempotency_key": "k1"}, token=muse)
        self.assertEqual(status, 201)
        self.assertEqual(task["status"], "queued")

        # idempotent replay returns the same task, no duplicate
        status, again = call(self.base, "POST", "/tasks",
                             {"action": "snapshot", "idempotency_key": "k1"},
                             token=muse)
        self.assertEqual(again["id"], task["id"])

        status, nxt = call(self.base, "GET", "/tasks/next?timeout=2", token=device)
        self.assertEqual(status, 200)
        self.assertEqual(nxt["id"], task["id"])
        self.assertEqual(nxt["status"], "delivered")

        status, done = call(self.base, "POST", "/tasks/%s/result" % task["id"],
                            {"ok": True, "result": {"nodes": 3}}, token=device)
        self.assertEqual(status, 200)
        self.assertEqual(done["status"], "done")

        status, fetched = call(self.base, "GET", "/tasks/" + task["id"], token=muse)
        self.assertEqual(status, 200)
        self.assertEqual(fetched["result"], {"nodes": 3})

        # queue now empty -> 204 after short poll
        status, empty = call(self.base, "GET", "/tasks/next?timeout=0", token=device)
        self.assertEqual(status, 204)

    def test_code_single_use_and_bad_tokens(self):
        created, _ = self.pair()
        status, _ = call(self.base, "POST", "/pair/claim",
                         {"code": created["code"], "device": "second"})
        self.assertEqual(status, 409)
        status, _ = call(self.base, "POST", "/tasks",
                         {"action": "snapshot"}, token="wrong")
        self.assertEqual(status, 401)
        status, _ = call(self.base, "GET", "/tasks/next?timeout=0", token="wrong")
        self.assertEqual(status, 401)

    def test_danger_guard(self):
        created, _ = self.pair()
        muse = created["muse_token"]
        for payload in ({"label": "구매하기"}, {"label": "결제"}, {"is_password": True}):
            status, body = call(self.base, "POST", "/tasks",
                                {"action": "tap", "payload": payload}, token=muse)
            self.assertEqual(status, 403, payload)
        status, _ = call(self.base, "POST", "/tasks",
                         {"action": "shell", "payload": {}}, token=muse)
        self.assertEqual(status, 403)
        status, task = call(self.base, "POST", "/tasks",
                            {"action": "tap", "payload": {"label": "검색"}},
                            token=muse)
        self.assertEqual(status, 201)

    def test_type_action(self):
        created, _ = self.pair()
        muse = created["muse_token"]
        status, task = call(self.base, "POST", "/tasks",
                            {"action": "type", "payload": {"value": "안녕"}},
                            token=muse)
        self.assertEqual(status, 201)
        self.assertIn("type", task["allowed_actions"])
        # 비밀번호 칸/위험 라벨 칸 입력은 차단, 값 누락은 400
        for payload, want in (
                ({"value": "x", "is_password": True}, 403),
                ({"value": "x", "label": "비밀번호"}, 403),
                ({"value": "x", "hint": "인증번호"}, 403),
                ({}, 400),
                ({"value": "x" * 2001}, 400)):
            status, _ = call(self.base, "POST", "/tasks",
                             {"action": "type", "payload": payload}, token=muse)
            self.assertEqual(status, want, payload)

    def test_practical_actions_and_batch(self):
        created, _ = self.pair()
        muse = created["muse_token"]
        ok_bodies = [
            {"action": "scroll", "payload": {"direction": "down"}},
            {"action": "wait", "payload": {"ms": 500}},
            {"action": "wait_text", "payload": {"text": "안녕"}},
            {"action": "back"}, {"action": "home"},
            {"action": "open_app", "payload": {"package": "com.example.memo"}},
            {"action": "deep_link", "payload": {"uri": "https://example.com/x"}},
            {"action": "batch", "payload": {"steps": [
                {"action": "open_app", "payload": {"package": "com.example.memo"}},
                {"action": "wait_text", "payload": {"text": "메모"}},
                {"action": "type", "payload": {"value": "안녕"}},
                {"action": "snapshot"}]}},
        ]
        for body in ok_bodies:
            status, _ = call(self.base, "POST", "/tasks", body, token=muse)
            self.assertEqual(status, 201, body)
        bad = [
            ({"action": "deep_link", "payload": {"uri": "file:///etc/passwd"}}, 403),
            ({"action": "deep_link", "payload": {"uri": "javascript:alert(1)"}}, 403),
            ({"action": "open_app", "payload": {"package": "not a pkg"}}, 400),
            ({"action": "scroll", "payload": {"direction": "diagonal"}}, 400),
            ({"action": "batch", "payload": {"steps": [
                {"action": "batch", "payload": {"steps": []}}]}}, 403),
            ({"action": "batch", "payload": {"steps": [
                {"action": "tap", "payload": {"label": "구매하기"}}]}}, 403),
            ({"action": "batch", "payload": {"steps": [
                {"action": "type", "payload": {"value": "x", "label": "비밀번호"}}]}}, 403),
            ({"action": "batch", "payload": {"steps": [
                {"action": "snapshot"}] * 3}}, 400),
        ]
        for body, want in bad:
            status, _ = call(self.base, "POST", "/tasks", body, token=muse)
            self.assertEqual(status, want, body)

    def test_result_purged_after_muse_reads_it(self):
        created, claimed = self.pair()
        muse, device = created["muse_token"], claimed["device_token"]
        _, task = call(self.base, "POST", "/tasks",
                       {"action": "snapshot"}, token=muse)
        call(self.base, "GET", "/tasks/next?timeout=2", token=device)
        call(self.base, "POST", "/tasks/%s/result" % task["id"],
             {"ok": True, "result": {"screen": "secret-ish"}}, token=device)
        _, fetched = call(self.base, "GET", "/tasks/" + task["id"], token=muse)
        self.assertEqual(fetched["result"], {"screen": "secret-ish"})
        _, again = call(self.base, "GET", "/tasks/" + task["id"], token=muse)
        self.assertIsNone(again["result"])
        self.assertTrue(again["result_purged"])

    def test_admin_token_and_claim_rate_limit(self):
        tmp = tempfile.TemporaryDirectory()
        relay = relay_mod.Relay(os.path.join(tmp.name, "d.json"),
                                admin_token="adm", claim_max_failures=3)
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     relay_mod.make_handler(relay))
        base = "http://127.0.0.1:%d" % server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            status, _ = call(base, "POST", "/pair/new", {})
            self.assertEqual(status, 403)
            status, created = call(base, "POST", "/pair/new", {}, token="adm")
            self.assertEqual(status, 201)
            for _ in range(3):
                status, _ = call(base, "POST", "/pair/claim",
                                 {"code": "000000", "device": "x"})
                self.assertIn(status, (404, 409, 410))
            status, _ = call(base, "POST", "/pair/claim",
                             {"code": created["code"], "device": "x"})
            self.assertEqual(status, 429)
        finally:
            server.shutdown()
            tmp.cleanup()

    def test_tokens_hashed_on_disk(self):
        created, claimed = self.pair()
        with open(self.data, encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn(created["muse_token"], raw)
        self.assertNotIn(claimed["device_token"], raw)
        self.assertNotIn('"%s"' % created["code"], raw)

    def test_routine_create_and_danger_step_blocked(self):
        created, claimed = self.pair()
        muse = created["muse_token"]
        routine = {"id": "news-0900", "name": "아침 9시 뉴스공장", "enabled": True,
                   "trigger": {"type": "time", "time": "09:00", "days": []},
                   "missed_policy": "skip",
                   "steps": [{"action": "volume_set", "payload": {"percent": 40}},
                             {"action": "youtube_play", "payload": {"query": "오늘자 뉴스공장"}},
                             {"action": "checkpoint", "payload": {
                                 "question": "재생 시작됐는지 판단",
                                 "timeout_seconds": 120,
                                 "on_timeout": "stop_and_report"}}]}
        status, _ = call(self.base, "POST", "/tasks",
                         {"action": "routine_create", "payload": {"routine": routine}},
                         token=muse)
        self.assertEqual(status, 201)
        bad = dict(routine, id="bad-1", steps=[
            {"action": "tap", "payload": {"label": "구매하기"}}])
        status, _ = call(self.base, "POST", "/tasks",
                         {"action": "routine_create", "payload": {"routine": bad}},
                         token=muse)
        self.assertEqual(status, 403)
        bad_time = dict(routine, id="bad-2",
                        trigger={"type": "time", "time": "25:00", "days": []})
        status, _ = call(self.base, "POST", "/tasks",
                         {"action": "routine_create", "payload": {"routine": bad_time}},
                         token=muse)
        self.assertEqual(status, 400)

    def test_checkpoint_round_trip(self):
        created, claimed = self.pair()
        muse, device = created["muse_token"], claimed["device_token"]
        status, cp = call(self.base, "POST", "/checkpoints",
                          {"routine_id": "news-0900", "question": "재생?",
                           "snapshot": {"nodes": []}}, token=device)
        self.assertEqual(status, 201)
        _, listed = call(self.base, "GET", "/checkpoints", token=muse)
        self.assertEqual(len(listed["checkpoints"]), 1)
        status, _ = call(self.base, "POST",
                         "/checkpoints/%s/decision" % cp["id"],
                         {"decision": "branch", "branch_steps": [
                             {"action": "tap", "payload": {"label": "구매하기"}}]},
                         token=muse)
        self.assertEqual(status, 403)
        status, _ = call(self.base, "POST",
                         "/checkpoints/%s/decision" % cp["id"],
                         {"decision": "continue"}, token=muse)
        self.assertEqual(status, 200)
        _, got = call(self.base, "GET", "/checkpoints/" + cp["id"], token=device)
        self.assertEqual(got["decision"], "continue")

    def test_rendezvous_pointer_signed_and_seq_monotonic(self):
        pointer_url = "https://user.github.io/jarvis/rendezvous.json"
        status, created = call(self.base, "POST", "/pair/new", {
            "relay_url": "https://old-tunnel.example.com",
            "rendezvous_url": pointer_url})
        self.assertEqual(status, 201)
        self.assertEqual(created["rendezvous_url"], pointer_url)
        self.assertIn("&rendezvous=https%3A%2F%2Fuser.github.io", created["pairing_link"])
        # claim 전에는 포인터 발급 불가 (서명 키가 아직 없음)
        status, _ = call(self.base, "POST", "/rendezvous/pointer",
                         {"relay_url": "https://new.example.com",
                          "pair_id": created["pair_id"]})
        self.assertEqual(status, 409)
        status, claimed = call(self.base, "POST", "/pair/claim",
                               {"code": created["code"], "device": "test-phone"})
        self.assertEqual(status, 200)
        self.assertEqual(claimed["rendezvous_url"], pointer_url)
        # http 주소는 포인터에 못 넣는다
        status, _ = call(self.base, "POST", "/rendezvous/pointer",
                         {"relay_url": "http://new.example.com",
                          "pair_id": created["pair_id"]})
        self.assertEqual(status, 400)
        status, pointer = call(self.base, "POST", "/rendezvous/pointer",
                               {"relay_url": "https://new-tunnel.example.com/",
                                "pair_id": created["pair_id"]})
        self.assertEqual(status, 200)
        self.assertEqual(pointer["relay_url"], "https://new-tunnel.example.com")
        # seq 하한은 epoch 초: 상태 리셋 뒤에도 옛 seq보다 크다
        self.assertGreaterEqual(pointer["seq"], pointer["issued_at"])
        # 폰과 같은 방식으로 검증: 키 = SHA-256(device_token) 원본 바이트
        key = hashlib.sha256(claimed["device_token"].encode()).digest()
        message = "nyangson-rendezvous-v1\n%s\n%s\n%d\n%d" % (
            pointer["pair_id"], pointer["relay_url"],
            pointer["seq"], pointer["issued_at"])
        expected = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(pointer["sig"], expected)
        # 재발급하면 seq가 올라가 옛 포인터 재사용을 막는다
        status, pointer2 = call(self.base, "POST", "/rendezvous/pointer",
                                {"relay_url": "https://newer.example.com"})
        self.assertEqual(status, 200)
        self.assertGreater(pointer2["seq"], pointer["seq"])
        self.assertEqual(pointer2["pair_id"], created["pair_id"])

    def test_speed_actions_and_guards(self):
        created, _ = self.pair()
        muse = created["muse_token"]
        ok_bodies = [
            {"action": "search", "payload": {"value": "뉴스공장"}},
            {"action": "tap_best", "payload": {"query": "소불고기 700g"}},
            {"action": "scroll_find_tap",
             "payload": {"query": "소불고기", "max_scrolls": 8}},
            {"action": "wait_package", "payload": {"package": "com.example.app"}},
            {"action": "snapshot", "payload": {"mode": "diff"}},
            {"action": "snapshot", "payload": {"mode": "touchable"}},
            {"action": "batch", "observe": "compact", "payload": {"steps": [
                {"action": "search", "payload": {"value": "안녕",
                                                 "expect_text": "결과"}},
                {"action": "tap_best", "payload": {"query": "안녕",
                                                   "if_package": "com.example"}}]}},
        ]
        for body in ok_bodies:
            status, task = call(self.base, "POST", "/tasks", body, token=muse)
            self.assertEqual(status, 201, body)
        self.assertEqual(task["observe"], "compact")
        bad = [
            ({"action": "search", "payload": {"value": "x",
                                              "label": "비밀번호"}}, 403),
            ({"action": "tap_best", "payload": {"query": "구매하기"}}, 403),
            ({"action": "scroll_find_tap",
              "payload": {"query": "x", "max_scrolls": 99}}, 400),
            ({"action": "snapshot", "payload": {"mode": "raw"}}, 400),
            ({"action": "wait_package", "payload": {"package": "nope"}}, 400),
        ]
        for body, want in bad:
            status, _ = call(self.base, "POST", "/tasks", body, token=muse)
            self.assertEqual(status, want, body)

    def test_condition_long_poll_wakes_immediately(self):
        created, claimed = self.pair()
        muse, device = created["muse_token"], claimed["device_token"]
        # 폰 롱폴링이 걸린 상태에서 작업을 넣으면 sleep 없이 바로 깬다.
        result = {}

        def poll():
            result["r"] = call(self.base, "GET", "/tasks/next?timeout=10",
                               token=device)

        t = threading.Thread(target=poll)
        started = time.time()
        t.start()
        time.sleep(0.3)
        _, task = call(self.base, "POST", "/tasks",
                       {"action": "snapshot"}, token=muse)
        t.join(timeout=5)
        self.assertLess(time.time() - started, 3)
        self.assertEqual(result["r"][1]["id"], task["id"])
        # Muse 결과 롱폴링도 완료 순간 깬다.
        result2 = {}

        def get_task():
            result2["r"] = call(
                self.base, "GET", "/tasks/%s?timeout=10" % task["id"],
                token=muse)

        t2 = threading.Thread(target=get_task)
        started = time.time()
        t2.start()
        time.sleep(0.3)
        call(self.base, "POST", "/tasks/%s/result" % task["id"],
             {"ok": True, "result": {"nodes": 1}}, token=device)
        t2.join(timeout=5)
        self.assertLess(time.time() - started, 3)
        self.assertEqual(result2["r"][1]["status"], "done")

    def test_page2_booster_actions_and_guards(self):
        created, claimed = self.pair()
        muse = created["muse_token"]
        # 상태/화면/페어링/접속/Tailscale 액션은 큐에 들어간다.
        for action, payload in [
                ("booster_status", {}),
                ("booster_open", {"screen": "developer"}),
                ("adb_pair", {"code": "123456"}),
                ("adb_connect", {}),
                ("adb_grant_self", {}),
                ("wireless_debug_on", {}),
                ("tailscale_on", {}),
                ("adb_shell", {"command": "input tap 100 200"})]:
            status, task = call(self.base, "POST", "/tasks",
                                {"action": action, "payload": payload}, token=muse)
            self.assertEqual(status, 201, (action, task))
        # 화이트리스트 밖 셸/메타문자/잘못된 코드/화면은 거부된다.
        for action, payload in [
                ("adb_shell", {"command": "cat /etc/passwd"}),
                ("adb_shell", {"command": "id; rm -rf /"}),
                ("adb_shell", {"command": "input text hello"}),
                ("adb_pair", {"code": "12345"}),
                ("booster_open", {"screen": "evil"})]:
            status, body = call(self.base, "POST", "/tasks",
                                {"action": action, "payload": payload}, token=muse)
            self.assertIn(status, (400, 403), (action, payload, body))
        # 루틴에는 페어링/셸을 예약할 수 없다.
        status, body = call(self.base, "POST", "/tasks", {
            "action": "routine_create",
            "payload": {"routine": {
                "id": "bad", "name": "bad",
                "trigger": {"type": "time", "time": "08:00"},
                "steps": [{"action": "adb_shell",
                           "payload": {"command": "id"}}]}}}, token=muse)
        self.assertIn(status, (400, 403), body)
        # 카탈로그에 page2가 있고 내부 ADB가 미지원에서 빠졌다.
        status, health = call(self.base, "GET", "/health")
        cap = health["capabilities"]
        self.assertIn("page2_booster", cap)
        self.assertNotIn("내부 ADB", cap["not_supported"])
        self.assertTrue(health["safeguards"]["page2_booster"])



class AutoUpdateTest(unittest.TestCase):
    """릴레이 자체 업데이트: Muse 없이 최신으로 붙되, 안전 규칙을 지킨다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = os.path.join(self.tmp.name, "relay_data.json")
        self.relay = relay_mod.Relay(self.data)
        self.target = os.path.join(self.tmp.name, "relay.py")
        with open(self.target, "w", encoding="utf-8") as f:
            f.write('VERSION = "%s"\n' % relay_mod.VERSION)
        self.new_source = (
            'VERSION = "9.9.9"\n'
            'import json, sys\n'
            'if "--check" in sys.argv:\n'
            '    print(json.dumps({"ok": True, "relay_version": VERSION}))\n'
        ).encode("utf-8")
        self.restarted = []

    def tearDown(self):
        self.tmp.cleanup()

    def updater(self, manifest, payload=None):
        files = {"https://example.test/MANIFEST.json":
                 json.dumps(manifest).encode("utf-8"),
                 "https://example.test/relay.py":
                 self.new_source if payload is None else payload}
        return relay_mod.SelfUpdater(
            self.relay, manifest_url="https://example.test/MANIFEST.json",
            target_path=self.target,
            fetch=lambda url, max_bytes: files[url],
            restart=lambda: self.restarted.append(True))

    def manifest(self, **over):
        m = {"relay_version": "9.9.9",
             "protocol_version": relay_mod.PROTOCOL_VERSION,
             "relay_url": "relay.py",
             "relay_sha256": hashlib.sha256(self.new_source).hexdigest()}
        m.update(over)
        return m

    def target_text(self):
        with open(self.target, encoding="utf-8") as f:
            return f.read()

    def test_up_to_date_and_downgrade_do_nothing(self):
        for v in (relay_mod.VERSION, "0.0.1"):
            up = self.updater(self.manifest(relay_version=v))
            self.assertEqual(up.check_once(), "up_to_date")
        self.assertEqual(self.restarted, [])
        self.assertIn(relay_mod.VERSION, self.target_text())

    def test_protocol_major_mismatch_not_applied(self):
        up = self.updater(self.manifest(protocol_version="2.0"))
        self.assertEqual(up.check_once(), "protocol_major_mismatch")
        self.assertIn(relay_mod.VERSION, self.target_text())

    def test_hash_mismatch_not_applied(self):
        up = self.updater(self.manifest(relay_sha256="0" * 64))
        self.assertEqual(up.check_once(), "hash_mismatch")
        self.assertIn(relay_mod.VERSION, self.target_text())

    def test_other_host_relay_url_rejected(self):
        up = self.updater(self.manifest(
            relay_url="https://evil.test/relay.py"))
        self.assertEqual(up.check_once(), "bad_manifest_relay_url_or_hash")

    def test_busy_defers_until_idle(self):
        created = self.relay.pair_new()
        claimed, err = self.relay.pair_claim(created["code"], "phone")
        self.assertIsNone(err)
        pair = self.relay.pair_for_muse(created["muse_token"])
        task, err = self.relay.task_create(pair, {"action": "snapshot"})
        self.assertIsNone(err)
        self.assertFalse(self.relay.is_idle())
        up = self.updater(self.manifest())
        self.assertEqual(up.check_once(), "deferred_busy")
        self.assertIn(relay_mod.VERSION, self.target_text())
        # 작업이 끝나면 다음 확인에서 적용된다.
        device_pair = self.relay.pair_for_device(claimed["device_token"])
        self.relay.task_result(device_pair, task["id"],
                               {"ok": True, "result": {}})
        self.assertTrue(self.relay.is_idle())
        self.assertEqual(up.check_once(), "updated_to_9.9.9")

    def test_apply_backs_up_and_restarts(self):
        up = self.updater(self.manifest())
        self.assertEqual(up.check_once(), "updated_to_9.9.9")
        self.assertIn('VERSION = "9.9.9"', self.target_text())
        backup = "%s.bak-%s" % (self.target, relay_mod.VERSION)
        with open(backup, encoding="utf-8") as f:
            self.assertIn(relay_mod.VERSION, f.read())
        self.assertEqual(self.restarted, [True])
        self.assertEqual(self.relay.autoupdate_state["last_result"],
                         "updated_to_9.9.9")

    def test_restart_failure_rolls_back(self):
        files = {"https://example.test/MANIFEST.json":
                 json.dumps(self.manifest()).encode("utf-8"),
                 "https://example.test/relay.py": self.new_source}
        def boom():
            raise OSError("exec failed")
        up = relay_mod.SelfUpdater(
            self.relay, manifest_url="https://example.test/MANIFEST.json",
            target_path=self.target,
            fetch=lambda url, max_bytes: files[url], restart=boom)
        self.assertEqual(up.check_once(), "restart_failed_rolled_back")
        self.assertIn(relay_mod.VERSION, self.target_text())


class FetchProxyTest(unittest.TestCase):
    def test_etc_environment_proxies_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "environment")
            with open(path, "w", encoding="utf-8") as f:
                f.write('# comment\nhttps_proxy="http://proxy.test:3128"\n'
                        "HTTP_PROXY=http://proxy.test:3128\nOTHER=x\n")
            proxies = relay_mod._proxies_from_etc_environment(path)
            self.assertEqual(proxies, {"https": "http://proxy.test:3128",
                                       "http": "http://proxy.test:3128"})
            self.assertEqual(
                relay_mod._proxies_from_etc_environment(path + ".none"), {})

    def test_proxy_candidates_file_first_then_etc_then_direct(self):
        with tempfile.TemporaryDirectory() as tmp:
            proxy_file = os.path.join(tmp, "proxy.env")
            with open(proxy_file, "w", encoding="utf-8") as f:
                f.write("https_proxy=http://file.test:3128\n")
            etc = os.path.join(tmp, "environment")
            with open(etc, "w", encoding="utf-8") as f:
                f.write("https_proxy=http://etc.test:3128\n")
            self.assertEqual(
                relay_mod._proxy_candidates(proxy_file, etc),
                [{"https": "http://file.test:3128"},
                 {"https": "http://etc.test:3128"}, {}])
            # 파일 없음 + etc 없음이면 직접 시도만
            self.assertEqual(
                relay_mod._proxy_candidates(proxy_file + ".none",
                                            etc + ".none"), [{}])
            # 같은 값이면 중복 재시도 없음
            with open(etc, "w", encoding="utf-8") as f:
                f.write("https_proxy=http://file.test:3128\n")
            self.assertEqual(
                relay_mod._proxy_candidates(proxy_file, etc),
                [{"https": "http://file.test:3128"}, {}])


class LiveStatusTest(unittest.TestCase):
    def test_touch_device_online_and_health_aggregate(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = relay_mod.Relay(os.path.join(tmp, "relay_data.json"))
            created = relay.pair_new()
            claimed, err = relay.pair_claim(created["code"], "test-phone")
            self.assertIsNone(err)
            pair = relay.pair_for_device(claimed["device_token"])
            relay.touch_device(pair, "0.10.5")
            status = relay.status()
            self.assertEqual(status["online"], 1)
            self.assertEqual(status["devices"][0]["device"], "test-phone")
            self.assertEqual(status["devices"][0]["apk_version"], "0.10.5")
            self.assertTrue(status["devices"][0]["online"])
            health = relay.health()
            self.assertEqual(health["online"], 1)
            self.assertIn("autoupdate", health)
            self.assertNotIn("devices", health)  # 상세는 관리자 전용
            # 오래 안 닿은 폰은 온라인이 아니다.
            pair["last_seen_at"] = time.time() - 3600
            self.assertEqual(relay.status()["online"], 0)

    def test_hello_advertise_updates_health_summary(self):
        # 업데이트 후 실행/활성화 터치: 폴링 전에도 광고 패킷 하나로
        # 관제가 새 버전·접근성 상태를 바로 읽어야 한다.
        with tempfile.TemporaryDirectory() as tmp:
            relay = relay_mod.Relay(os.path.join(tmp, "relay_data.json"))
            created = relay.pair_new()
            claimed, err = relay.pair_claim(created["code"], "old-name", apk_version="0.10.7")
            self.assertIsNone(err)
            pair = relay.pair_for_device(claimed["device_token"])
            out = relay.device_hello(pair, {
                "apk_version": "0.10.8", "version_code": 21,
                "accessibility_enabled": False, "desired_on": True,
                "service_running": True, "device": "Xiaomi 22101316UG",
                "protocol_version": "1.0",
                "evil": "ignored",
            })
            self.assertTrue(out["ok"])
            self.assertEqual(out["device"]["apk_version"], "0.10.8")
            self.assertFalse(out["device"]["accessibility_enabled"])
            health = relay.health()
            summary = health["device_summary"]
            self.assertEqual(summary["online"], 1)
            self.assertEqual(summary["apk_version"], "0.10.8")
            self.assertEqual(summary["version_code"], 21)
            self.assertFalse(summary["accessibility_enabled"])
            self.assertIsNotNone(summary["hello_at"])
            self.assertNotIn("device", summary)  # 공개 health에 기기명 없음
            status = relay.status()
            self.assertEqual(status["devices"][0]["device"], "Xiaomi 22101316UG")
            self.assertTrue(status["devices"][0]["service_running"])

    def test_phone_counts_exact_not_accumulated_pairs(self):
        # "연결된 폰 13대" 병: 누적 페어링 기록을 연결 수로 세면 안 된다.
        with tempfile.TemporaryDirectory() as tmp:
            relay = relay_mod.Relay(os.path.join(tmp, "relay_data.json"))
            # 온라인 1대
            c1 = relay.pair_new()
            claimed, err = relay.pair_claim(c1["code"], "online-phone")
            self.assertIsNone(err)
            # 오프라인 페어링 1대 (마지막 접속 1시간 전)
            c2 = relay.pair_new()
            claimed2, err = relay.pair_claim(c2["code"], "offline-phone")
            self.assertIsNone(err)
            relay.pair_for_device(claimed2["device_token"])["last_seen_at"] = time.time() - 3600
            # 유효한 미claim 코드 1개 + 만료된 미claim 코드 1개
            relay.pair_new()
            c4 = relay.pair_new()
            relay.store.data["pairs"][c4["pair_id"]]["code_expires_at"] = time.time() - 1
            health = relay.health()
            self.assertEqual(health["online_devices"], 1)
            self.assertEqual(health["online"], 1)
            self.assertEqual(health["paired_devices"], 2)
            self.assertEqual(health["offline_devices"], 1)
            self.assertEqual(health["pending_pairs"], 1)
            self.assertEqual(health["pairs"], 3)  # 만료 미claim은 정리됨
            summary = health["device_summary"]
            self.assertEqual(summary["online_devices"], 1)
            self.assertEqual(summary["paired_devices"], 2)
            status = relay.status()
            self.assertEqual(status["online_devices"], 1)
            self.assertEqual(len(status["devices"]), 2)


class FakeBoard:
    """비콘 저장소 가짜: 익명 계정 발급과 자기 칸 송출만 흉내낸다."""

    def __init__(self, fail=False):
        self.base_url = "https://board.example.com"
        self.fail = fail
        self.accounts = 0
        self.cells = {}

    def pointer_url(self, uid):
        return "%s/pointers/%s.json" % (self.base_url, uid)

    def create_account(self):
        if self.fail:
            raise RuntimeError("board_down")
        self.accounts += 1
        return {"uid": "uid%d" % self.accounts,
                "refresh_token": "refresh-%d" % self.accounts}

    def publish(self, uid, refresh_token, value):
        if self.fail:
            raise RuntimeError("board_down")
        assert refresh_token == "refresh-" + uid[3:]
        assert isinstance(value, str) and len(value) <= 4096
        self.cells[uid] = value
        return True


def decrypt_board_pointer(device_token, pointer):
    """폰과 같은 유도/복호화 (Java AES/GCM과 같은 규격인지 교차 확인용)."""
    token_hash = hashlib.sha256(device_token.encode()).digest()
    enc_key = hashlib.sha256(token_hash + b"nyangson-board-v2").digest()
    nonce = base64.b64decode(pointer["nonce"])
    ct_tag = base64.b64decode(pointer["ct"])
    ct, tag = ct_tag[:-16], ct_tag[-16:]
    words = relay_mod._aes256_round_keys(enc_key)
    h_int = int.from_bytes(
        relay_mod._aes256_encrypt_block(words, b"\0" * 16), "big")
    aad = ("nyangson-rendezvous-v2\n%s\n%d\n%d" % (
        pointer["pair_id"], pointer["seq"], pointer["issued_at"])).encode()
    s = relay_mod._ghash(h_int, aad, ct)
    mask = int.from_bytes(relay_mod._aes256_encrypt_block(
        words, nonce + b"\0\0\0\x01"), "big")
    assert (s ^ mask).to_bytes(16, "big") == tag, "gcm tag mismatch"
    plain = bytearray()
    counter = 2
    for i in range(0, len(ct), 16):
        stream = relay_mod._aes256_encrypt_block(
            words, nonce + counter.to_bytes(4, "big"))
        plain.extend(b ^ k for b, k in zip(ct[i:i + 16], stream))
        counter += 1
    return bytes(plain).decode()


class BoardTest(unittest.TestCase):
    def make_relay(self, board):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return relay_mod.Relay(os.path.join(tmp.name, "data.json"),
                               board_client=board)

    def test_aes_gcm_known_vector(self):
        out = relay_mod.aes_gcm_encrypt(bytes(32), bytes(12), bytes(16), b"")
        self.assertEqual(
            out.hex(),
            "cea7403d4d606b6e074ec5d3baf39d18"
            "d0d1c8a799996bf0265b98b5d48ab919")

    def test_pair_new_defaults_to_board_and_publishes_encrypted(self):
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new(relay_url="https://tunnel.example.com")
        self.assertTrue(created["rendezvous_url"].startswith(
            "https://board.example.com/pointers/uid"))
        self.assertIn("&rendezvous=", created["pairing_link"])
        claimed, err = relay.pair_claim(created["code"], "phone")
        self.assertIsNone(err)
        self.assertEqual(claimed["rendezvous_url"],
                         created["rendezvous_url"])
        outcome = relay.publish_board_pointer(
            created["pair_id"], "https://new-tunnel.example.com")
        self.assertTrue(outcome["published"])
        cell = board.cells["uid1"]
        self.assertNotIn("new-tunnel", cell)  # 주소는 암호문으로만
        pointer = json.loads(cell)
        self.assertEqual(pointer["v"], 2)
        # 서명 검증 (폰 방식)
        key = hashlib.sha256(claimed["device_token"].encode()).digest()
        message = "nyangson-rendezvous-v2\n%s\n%d\n%d\n%s\n%s" % (
            pointer["pair_id"], pointer["seq"], pointer["issued_at"],
            pointer["nonce"], pointer["ct"])
        self.assertEqual(
            pointer["sig"],
            hmac.new(key, message.encode(), hashlib.sha256).hexdigest())
        self.assertEqual(
            decrypt_board_pointer(claimed["device_token"], pointer),
            "https://new-tunnel.example.com")
        health = relay.health()
        self.assertTrue(health["board"]["enabled"])
        self.assertEqual(health["board"]["pairs_with_board"], 1)
        self.assertIsNotNone(health["board"]["last_published_at"])
        # 상태 파일 권한 600 (refresh token 보호)
        mode = os.stat(relay.store.path).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_board_down_pairing_still_works(self):
        relay = self.make_relay(FakeBoard(fail=True))
        created = relay.pair_new(relay_url="https://tunnel.example.com")
        self.assertNotIn("rendezvous_url", created)
        claimed, err = relay.pair_claim(created["code"], "phone")
        self.assertIsNone(err)
        self.assertIsNone(claimed["rendezvous_url"])

    def test_explicit_rendezvous_respected(self):
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new(
            relay_url="https://tunnel.example.com",
            rendezvous_url="https://me.github.io/rendezvous.json")
        self.assertEqual(created["rendezvous_url"],
                         "https://me.github.io/rendezvous.json")
        claimed, err = relay.pair_claim(created["code"], "phone")
        self.assertIsNone(err)
        pointer, err = relay.rendezvous_pointer(
            "https://new.example.com", created["pair_id"])
        self.assertIsNone(err)
        self.assertEqual(pointer["v"], 1)  # v1 파일 송출 호환 유지
        self.assertTrue(pointer["board"]["published"])  # 비콘 저장소에도 함께
        pair = relay.store.data["pairs"][created["pair_id"]]
        self.assertEqual(pair["rendezvous_url"],
                         "https://me.github.io/rendezvous.json")

    def test_publish_all_only_stale_or_changed(self):
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new()
        relay.pair_claim(created["code"], "phone")
        first = relay.publish_all_board("https://a.example.com")
        self.assertEqual(first["published"], 1)
        again = relay.publish_all_board("https://a.example.com")
        self.assertEqual(again["published"], 0)  # 낡지 않았고 주소 같음
        changed = relay.publish_all_board("https://b.example.com")
        self.assertEqual(changed["published"], 1)  # 주소 변경
        forced = relay.publish_all_board("https://b.example.com", force=True)
        self.assertEqual(forced["published"], 1)
        seq = json.loads(board.cells["uid1"])["seq"]
        self.assertGreaterEqual(seq, int(time.time()) - 5)  # epoch 하한·단조


if __name__ == "__main__":
    unittest.main(verbosity=2)
