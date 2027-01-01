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
import unittest.mock
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import relay as relay_mod

# 테스트가 실제 PC 토큰 파일을 읽거나 실제 PC에 푸시하지 않게 격리한다.
# 주소 회전 푸시(publish_all_board 등)가 등록 토큰을 읽어 테일넷 RPC를
# 보내므로, 기본값은 존재하지 않는 임시 경로다.
relay_mod.PC_TOKEN_FILE = os.path.join(
    tempfile.gettempdir(), "nyangson-test-no-pc-token.json")


def call(base, method, path, body=None, token=None, headers=None):
    req = urllib.request.Request(base + path, method=method)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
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
        self.assertRegex(created["code"], r"^\d{8}$")
        status, claimed = call(self.base, "POST", "/pair/claim",
                               {"code": created["code"], "device": "test-phone"})
        self.assertEqual(status, 200)
        return created, claimed

    def test_pair_new_one_tap_link(self):
        status, created = call(self.base, "POST", "/pair/new",
                               {"relay_url": "https://relay.lhr.life/phone-relay/"})
        self.assertEqual(status, 201)
        self.assertRegex(
            created["pairing_link"],
            r"^nyangson://pair\?relay=https%3A%2F%2Frelay\.lhr\.life"
            r"%2Fphone-relay&code=" + created["code"] + r"&s=[A-Za-z0-9_-]+$")
        self.assertIn(created["pairing_link"], created["pairing_text"])

    def test_personalize_apk_round_trip(self):
        apk_path = os.path.join(os.path.dirname(__file__), "..", "docs",
                                "nyangson-0.11.21.apk")
        if not os.path.exists(apk_path):
            self.skipTest("base apk missing")
        apk = open(apk_path, "rb").read()
        link = "nyangson://pair?relay=https%3A%2F%2Fr.example.org&code=12345678&s=abc"
        out = relay_mod.personalize_apk_bytes(apk, link)
        self.assertEqual(relay_mod.read_embedded_pairing(out), link)
        self.assertEqual(relay_mod.read_embedded_pairing(apk), "")

    def test_apk_personalized_embeds_own_pairing(self):
        apk_path = os.path.join(os.path.dirname(__file__), "..", "docs",
                                "nyangson-0.11.21.apk")
        if not os.path.exists(apk_path):
            self.skipTest("base apk missing")
        apk = open(apk_path, "rb").read()
        manifest = {"apk_url": "nyangson-0.11.21.apk",
                    "apk_version": "0.11.21",
                    "sha256": hashlib.sha256(apk).hexdigest()}
        def fake_fetch(url, max_bytes, timeout=15):
            return json.dumps(manifest).encode() if url.endswith("MANIFEST.json") else apk
        with unittest.mock.patch.object(
                relay_mod, "verify_manifest_signature",
                return_value=manifest):
            result = self.relay.apk_personalized(
                "https://relay.lhr.life/phone-relay", fetch=fake_fetch,
                device_fp_hash="a" * 64,
                bind_password="test-pass-1234", bind_model="SM-TEST",
                manifest_url="https://example.github.io/jarvis-phone/MANIFEST.json")
        self.assertTrue(result["ok"], result)
        self.assertNotIn("code", result)
        self.assertNotIn("muse_token", result)
        self.assertNotIn("pairing_link", result)
        embedded = json.loads(relay_mod.read_embedded_pairing(
            base64.b64decode(result["apk_base64"])))
        self.assertIn("nyangson://pair?relay=", embedded["link"])
        self.assertEqual(embedded["device_fp"], "a" * 64)
        self.assertEqual(embedded["model"], "SM-TEST")
        self.assertTrue(embedded["bind_salt"])
        self.assertNotIn("test-pass-1234", json.dumps(embedded))
        # 기기 바인딩 없이는 발급 거부
        with unittest.mock.patch.object(
                relay_mod, "verify_manifest_signature",
                return_value=manifest):
            denied = self.relay.apk_personalized(
                "https://relay.lhr.life/phone-relay", fetch=fake_fetch,
                manifest_url="https://example.github.io/jarvis-phone/MANIFEST.json")
        self.assertEqual(denied["error"], "bind_password_required")
        self.assertGreater(result["expires_in"], 3000)
        # 다른 폰 지문으로는 claim 거부, 맞는 폰만 통과
        code = embedded["link"].split("code=")[1].split("&")[0]
        claimed, err = self.relay.pair_claim(
            code, "other-phone", device_fp_hash="b" * 64,
            bind_password="test-pass-1234", device_model="SM-TEST")
        self.assertIsNone(claimed)
        self.assertEqual(err[1], "device_mismatch")
        claimed, err = self.relay.pair_claim(
            code, "target-phone", device_fp_hash="a" * 64,
            bind_password="wrong-pass", device_model="SM-TEST")
        self.assertIsNone(claimed)
        self.assertEqual(err[1], "bind_password_mismatch")
        # 모델 바인딩은 릴레이가 최종 검사한다: 다른 모델·모델 누락 거부,
        # 코드는 소모되지 않는다.
        for bad_model in ("SM-OTHER", None, ""):
            claimed, err = self.relay.pair_claim(
                code, "target-phone", device_fp_hash="a" * 64,
                bind_password="test-pass-1234", device_model=bad_model)
            self.assertIsNone(claimed)
            self.assertEqual(err[1], "bind_model_mismatch")
        claimed, err = self.relay.pair_claim(
            code, "target-phone", device_fp_hash="a" * 64,
            bind_password="test-pass-1234", device_model="sm-test")
        self.assertIsNone(err)
        self.assertIn("device_token", claimed)

    def test_control_action_strips_muse_token(self):
        # control_action 경유 include_muse_token=true는 무시/strip.
        # muse_token은 로컬/관리자 직접 호출에서만 반환된다.
        seen = {}

        def fake_personalized(*args, **kwargs):
            seen.update(kwargs)
            return {"ok": True, "muse_token": "secret-token",
                    "pair_id": "pair-x", "apk_base64": "AA=="}

        with unittest.mock.patch.object(
                self.relay, "apk_personalized", fake_personalized):
            for body in (
                    {"action": "apk_personalized",
                     "include_muse_token": True,
                     "bind_password": "test-pass-1234"},
                    {"action": "apk_personalized",
                     "payload": {"include_muse_token": True,
                                 "bind_password": "test-pass-1234"}}):
                result, err = self.relay.control_action(
                    "apk_personalized", body)
                self.assertIsNone(err)
                self.assertNotIn("muse_token", result)
                self.assertNotIn("pair_id", result)
                self.assertFalse(seen["include_muse_token"])


    def test_pc_exe_personalized_no_password_and_network(self):
        # 최초 설치 비밀번호 없음, 기본 네트워크는 테일스케일 전용
        exe = b"MZ" + b"\0" * 1024
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as f:
            f.write(exe); path = f.name
        try:
            with unittest.mock.patch.dict(
                    os.environ,
                    {"NYANGSON_OWNER_TAILNET_IP": "100.88.10.20"}):
                result = self.relay.pc_exe_personalized(
                    exe_path=path)
            self.assertTrue(result["ok"], result)
            # 메뉴 없이 소유자 주소로 자동 고정, 모르면 발급 거부
            self.assertTrue(result["owner_only"])
            self.assertEqual(result["bound_peer_ips"], ["100.88.10.20"])
            with unittest.mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("NYANGSON_OWNER_TAILNET_IP", None)
                with unittest.mock.patch.object(
                        relay_mod, "OWNER_TAILNET_IP_FILE",
                        "/nonexistent/owner-tailnet-ip"), \
                     unittest.mock.patch.object(
                        relay_mod, "PC_TOKEN_FILE",
                        "/nonexistent/pc-token.json"):
                    unknown = self.relay.pc_exe_personalized(
                        exe_path=path)
            self.assertFalse(unknown["ok"])
            self.assertEqual(unknown["error"],
                             "owner_tailnet_ip_unknown")
            self.assertEqual(result["network_mode"], "tailscale")
            self.assertFalse(result["allow_lan"])
            overlay = relay_mod.read_pc_overlay(
                base64.b64decode(result["exe_base64"]))
            self.assertEqual(overlay["network_mode"], "tailscale")
            self.assertFalse(overlay["allow_lan"])
            self.assertNotIn("salt", overlay)
            self.assertNotIn("pw_hash", overlay)
            self.assertNotIn("iterations", overlay)
            # 메뉴 제거: LAN 요청은 API로도 거부(테일스케일 전용 고정)
            lan = self.relay.pc_exe_personalized(
                network_mode="lan",
                exe_path=path)
            self.assertFalse(lan["ok"])
            self.assertEqual(lan["error"], "lan_not_allowed_tailscale_only")
            bad = self.relay.pc_exe_personalized(
                network_mode="public",
                exe_path=path)
            self.assertEqual(bad["error"], "bad_network_mode")
            # 관제 액션 경유도 같은 결과, 비밀번호 칸 없이 발급
            with unittest.mock.patch.object(
                    self.relay, "pc_exe_personalized",
                    lambda **kw: self.relay.__class__.pc_exe_personalized(
                        self.relay, exe_path=path, **kw)):
                with unittest.mock.patch.dict(
                        os.environ,
                        {"NYANGSON_OWNER_TAILNET_IP": "100.88.10.20"}):
                    via, err = self.relay.control_action(
                        "pc_exe_personalized",
                        {"payload": {}})
            self.assertIsNone(err)
            self.assertTrue(via["ok"], via)
            self.assertEqual(via["bound_peer_ips"], ["100.88.10.20"])
        finally:
            os.unlink(path)

    def test_pc_exe_owner_binding(self):
        # 전용 바인딩: 테일넷 IP만, LAN과 양립 불가, 오버레이에 실린다
        exe = b"MZ" + b"\0" * 1024
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as f:
            f.write(exe); path = f.name
        try:
            result = self.relay.pc_exe_personalized(
                exe_path=path,
                bound_peer_ips=["100.88.10.20"], bound_label="owner")
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["owner_only"])
            self.assertEqual(result["bound_peer_ips"], ["100.88.10.20"])
            self.assertFalse(result["allow_lan"])
            overlay = relay_mod.read_pc_overlay(
                base64.b64decode(result["exe_base64"]))
            self.assertTrue(overlay["owner_only"])
            self.assertEqual(overlay["bound_peer_ips"], ["100.88.10.20"])
            self.assertEqual(overlay["bound_label"], "owner")
            # LAN + 바인딩 거부, 테일넷 밖 IP 거부, 형식 오류 거부
            lan = self.relay.pc_exe_personalized(
                network_mode="lan",
                exe_path=path, bound_peer_ips=["100.88.10.20"])
            self.assertEqual(lan["error"], "lan_not_allowed_tailscale_only")
            for bad_ip, err in (("192.168.0.10", "bound_peer_not_tailnet"),
                                ("8.8.8.8", "bound_peer_not_tailnet"),
                                ("junk", "bad_bound_peer_ips")):
                bad = self.relay.pc_exe_personalized(
                    exe_path=path,
                    bound_peer_ips=[bad_ip])
                self.assertEqual(bad["error"], err, bad_ip)
            # 관제 액션 경유 바인딩 전달
            with unittest.mock.patch.object(
                    self.relay, "pc_exe_personalized",
                    lambda **kw: self.relay.__class__.pc_exe_personalized(
                        self.relay, exe_path=path, **kw)):
                with unittest.mock.patch.dict(
                        os.environ,
                        {"NYANGSON_OWNER_TAILNET_IP": "100.99.1.2"}):
                    via, err = self.relay.control_action(
                        "pc_exe_personalized",
                        {"payload": {"bound_peer_ips": ["100.88.10.20"]}})
            self.assertIsNone(err)
            self.assertTrue(via["owner_only"])
            # 호출자가 넣은 주소는 무시되고 소유자 주소로 고정된다
            self.assertEqual(via["bound_peer_ips"], ["100.99.1.2"])
        finally:
            os.unlink(path)

    def test_pc_exe_chat_request_and_local_base(self):
        # 버튼 → 채팅 전달 요청 파일, 중복 pending 방지, 상태 조회
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "pc-exe-request.json")
            with unittest.mock.patch.object(
                    relay_mod, "PC_EXE_REQUEST_FILE", path):
                first, err = self.relay.control_action(
                    "pc_exe_chat_request", {})
                self.assertIsNone(err)
                self.assertTrue(first["ok"], first)
                self.assertEqual(first["status"], "pending")
                second, _ = self.relay.control_action(
                    "pc_exe_chat_request", {})
                self.assertEqual(second["request_id"],
                                 first["request_id"])
                status, _ = self.relay.control_action(
                    "pc_exe_chat_status", {})
                self.assertEqual(status["status"], "pending")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        # 로컬 베이스 해시 다르면 발급 거부(fail-closed)
        with tempfile.NamedTemporaryFile(
                suffix=".exe", delete=False) as f:
            f.write(b"MZ" + b"\0" * 64); bad_path = f.name
        try:
            with unittest.mock.patch.object(
                    relay_mod, "PC_EXE_LOCAL_BASE_FILE", bad_path):
                self.assertIs(relay_mod._pc_exe_local_base(), False)
            with unittest.mock.patch.object(
                    relay_mod, "PC_EXE_LOCAL_BASE_FILE",
                    "/nonexistent/base.exe"):
                self.assertIsNone(relay_mod._pc_exe_local_base())
        finally:
            os.unlink(bad_path)

    def test_pc_token_register_verify_and_no_echo(self):
        # 토큰 전달 경로: 검증 성공 시에만 600 파일 저장, 원문 미노출
        token = "a" * 64
        def ok_rpc_fn(host, port, token, method, params, timeout=10):
            name = params.get("name")
            if name == "relay_config_set":
                info = {"ok": True, "relay_url_set": True,
                        "relay_token_set": True}
            else:
                info = {"name": "pc-nyangson", "version": "0.4.x",
                        "owner_only": True,
                        "bound_peer_ips": ["100.117.7.13"],
                        "allow_write": True, "paused": False,
                        "manual_version": "2026-12-29.1"}
            return (200, {"result": {"isError": False, "content": [
                {"type": "text", "text": json.dumps(info)}]}})
        ok_rpc = ok_rpc_fn
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "pc-token.json")
            host_path = os.path.join(td, "pc-tailnet-ip")
            with open(host_path, "w") as f:
                f.write("100.98.87.43\n")
            with unittest.mock.patch.object(relay_mod, "PC_TOKEN_FILE", path), \
                    unittest.mock.patch.object(
                        relay_mod, "PC_TAILNET_IP_FILE", host_path), \
                    unittest.mock.patch.dict(
                        os.environ, {"NYANGSON_PC_TAILNET_IP": ""}), \
                    unittest.mock.patch.object(
                        relay_mod, "_pc_rpc", side_effect=ok_rpc) as rpc:
                # 토큰만 받는다: 형식 거부, 호출자 pc_host/pc_port는 무시
                result, _ = self.relay.control_action(
                    "pc_token_register", {"pc_token": "short"})
                self.assertEqual(result["error"], "pc_token_format")
                self.assertFalse(os.path.exists(path))
                # 고정 주소 없으면 정직하게 거부
                with unittest.mock.patch.object(
                        relay_mod, "PC_TAILNET_IP_FILE",
                        os.path.join(td, "none")):
                    result, _ = self.relay.control_action(
                        "pc_token_register", {"pc_token": token})
                self.assertEqual(result["error"], "pc_host_unknown")
                self.assertFalse(os.path.exists(path))
                # 401이면 저장하지 않는다. 딴 주소를 넣어도 고정 주소로만 간다
                with unittest.mock.patch.object(
                        relay_mod, "_pc_rpc", return_value=(401, None)) as rpc401:
                    result, _ = self.relay.control_action(
                        "pc_token_register",
                        {"pc_token": token, "pc_host": "100.64.0.9",
                         "pc_port": 22})
                self.assertEqual(result["error"], "pc_unauthorized")
                self.assertEqual(rpc401.call_args[0][:2],
                                 ("100.98.87.43", 18790))
                self.assertFalse(os.path.exists(path))
                # 성공: 토큰만으로 저장 + 600 + 응답/상태에 토큰 없음
                result, err = self.relay.control_action(
                    "pc_token_register", {"pc_token": token})
                self.assertIsNone(err)
                self.assertTrue(result["ok"], result)
                self.assertTrue(result["relay_push"]["ok"], result)
                self.assertTrue(result["relay_push"]["pushed"], result)
                self.assertNotIn(token, json.dumps(result))
                self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
                status = self.relay.pc_token_status()
                self.assertTrue(status["registered"])
                self.assertNotIn(token, json.dumps(status))
                self.assertNotIn(
                    token, json.dumps(self.relay.control_state()))
                verify, _ = self.relay.control_action("pc_token_verify", {})
                self.assertTrue(verify["ok"], verify)
                self.assertNotIn(token, json.dumps(verify))
                cleared, _ = self.relay.control_action("pc_token_clear", {})
                self.assertTrue(cleared["ok"])
                self.assertFalse(os.path.exists(path))

    def test_pc_relay_config_push_dedup_and_failure_value(self):
        # 주소 회전 푸시: 현재 주소+등록 토큰을 relay_config_set으로
        # 보내고, 같은 주소 재푸시는 건너뛰며, 실패는 값으로만 남는다.
        token = "c" * 64
        calls = []

        def fake_rpc(host, port, tok, method, params, timeout=10):
            calls.append((host, port, params.get("name"),
                          params.get("arguments") or {}))
            if params.get("name") == "relay_config_set":
                info = {"ok": True, "relay_url_set": True,
                        "relay_token_set": True}
            else:
                info = {"name": "pc-nyangson", "version": "0.4.x",
                        "manual_version": "2026-12-29.1"}
            return (200, {"result": {"isError": False, "content": [
                {"type": "text", "text": json.dumps(info)}]}})

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "pc-token.json")
            with open(path, "w") as f:
                json.dump({"token": token, "pc_host": "100.98.87.43",
                           "pc_port": 18790}, f)
            with unittest.mock.patch.object(relay_mod, "PC_TOKEN_FILE", path), \
                    unittest.mock.patch.object(
                        relay_mod, "_pc_rpc", side_effect=fake_rpc):
                self.relay.pc_relay_push_state = {
                    "ok": None, "url": None, "at": None,
                    "error": None, "reason": None}
                out = self.relay.pc_relay_config_push(
                    "https://new.lhr.life", reason="test")
                self.assertTrue(out["ok"], out)
                self.assertTrue(out["pushed"], out)
                self.assertNotIn(token, json.dumps(out))
                # get_status(ack 버전 확인) 뒤 relay_config_set 순서
                self.assertEqual([c[2] for c in calls],
                                 ["get_status", "relay_config_set"])
                args = calls[1][3]
                self.assertEqual(args["url"], "https://new.lhr.life")
                self.assertEqual(args["token"], token)
                self.assertEqual(args["ack_manual_version"],
                                 "2026-12-29.1")
                # 같은 주소 재푸시는 RPC 없이 건너뜀
                again = self.relay.pc_relay_config_push(
                    "https://new.lhr.life", reason="test")
                self.assertEqual(again["reason"], "already_pushed")
                self.assertEqual(len(calls), 2)
                # 주소가 바뀌면 다시 푸시
                changed = self.relay.pc_relay_config_push(
                    "https://rotated.lhr.life", reason="test")
                self.assertTrue(changed["pushed"], changed)
                self.assertEqual(len(calls), 4)
                # http 공개 주소는 푸시하지 않는다
                bad = self.relay.pc_relay_config_push(
                    "http://rotated.lhr.life", reason="test")
                self.assertFalse(bad["ok"])
                self.assertEqual(len(calls), 4)
                # PC 도달 실패는 값으로만 기록, 토큰 미노출
                with unittest.mock.patch.object(
                        relay_mod, "_pc_rpc", return_value=(0, None)):
                    failed = self.relay.pc_relay_config_push(
                        "https://rotated.lhr.life", reason="test",
                        force=True)
                self.assertFalse(failed["ok"])
                self.assertEqual(failed["error"], "pc_unreachable")
                self.assertNotIn(token, json.dumps(failed))
                status = self.relay.pc_token_status()
                self.assertFalse(status["relay_push"]["ok"])
                self.assertNotIn(token, json.dumps(status))
            # 등록 토큰이 없으면 푸시하지 않는다
            with unittest.mock.patch.object(
                    relay_mod, "PC_TOKEN_FILE",
                    os.path.join(td, "none.json")):
                out = self.relay.pc_relay_config_push(
                    "https://new.lhr.life", reason="test")
                self.assertEqual(out["error"], "pc_token_not_registered")

    def test_pair_new_fills_current_public_url(self):
        # 관제판이 relay_url 없이 발급해도 현재 공개 주소로 링크가 나와야 한다.
        self.relay.store.data["public_url"] = "https://cur.lhr.life/phone-relay"
        status, created = call(self.base, "POST", "/pair/new", {})
        self.assertEqual(status, 201)
        self.assertIn("pairing_link", created)
        self.assertIn("cur.lhr.life", created["pairing_link"])
        self.assertGreater(created["expires_in"], 0)
        # http 주소로는 링크를 만들지 않는다.
        status, created = call(self.base, "POST", "/pair/new",
                               {"relay_url": "http://cur.lhr.life/phone-relay"})
        self.assertNotIn("pairing_link", created)
        self.assertEqual(created["pairing_link_error"],
                         "public_url_unknown_or_not_https")

    def test_health(self):
        # 무인증 health는 최소 필드만: 상세는 관리자 토큰이 맞을 때만.
        status, public = call(self.base, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(set(public), {"ok", "version", "relay_version",
                                       "protocol_version", "lite"})
        self.assertFalse(public["lite"])
        for key in ("capabilities", "device_summary", "board",
                    "supervisor", "public_url", "online_devices",
                    "pending_pairs", "autoupdate", "safeguards"):
            self.assertNotIn(key, public)
        status, wrong = call(self.base, "GET", "/health",
                             token="wrong-admin-token")
        self.assertEqual(set(wrong), set(public))
        self.relay.admin_token = "test-admin-token"
        try:
            status, body = call(self.base, "GET", "/health",
                                token="test-admin-token")
        finally:
            self.relay.admin_token = None
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["version"], "0.10.96")
        self.assertEqual(body["blueprint_version"], "0.10.80")
        self.assertEqual(body["space_prompt_version"], "0.10.80")
        self.assertTrue(body["update_manifest_url"].endswith("/MANIFEST.json"))
        cap = body["capabilities"]
        self.assertEqual(cap["catalog_version"], "0.10.80")
        for group in ("screen", "system", "routines"):
            self.assertIn(group, cap)
        self.assertIn("search", cap["screen"])
        self.assertIn("tap_best", cap["screen"])
        self.assertIn("youtube_play", cap["system"])
        self.assertIn("routine_create", cap["routines"])
        self.assertTrue(cap["speed_rules_for_muse"])
        self.assertTrue(cap["script_catalog"]["catalog_url"].endswith("/scripts/catalog.json"))
        self.assertIn("임의 셸 명령(화이트리스트 외)", cap["not_supported"])

    def test_health_lite(self):
        # 무인증 lite도 최소 필드만(lite=true).
        status, public = call(self.base, "GET", "/health?lite=1")
        self.assertEqual(status, 200)
        self.assertEqual(set(public), {"ok", "version", "relay_version",
                                       "protocol_version", "lite"})
        self.assertTrue(public["lite"])
        # 관리자 lite: capabilities 없이 버전·온라인·앱·접근성·
        # public_url·board·supervisor만, 전체 health보다 훨씬 작아야 한다.
        self.relay.admin_token = "test-admin-token"
        try:
            status, lite = call(self.base, "GET", "/health?lite=1",
                                token="test-admin-token")
            _, full = call(self.base, "GET", "/health",
                           token="test-admin-token")
            _, full2 = call(self.base, "GET", "/health?lite=0",
                            token="test-admin-token")
        finally:
            self.relay.admin_token = None
        self.assertEqual(status, 200)
        self.assertTrue(lite["ok"])
        self.assertTrue(lite["lite"])
        self.assertNotIn("capabilities", lite)
        self.assertNotIn("safeguards", lite)
        for key in ("relay_version", "space_version", "protocol_version",
                    "online", "online_devices", "device_summary",
                    "public_url", "board", "supervisor", "checked_at"):
            self.assertIn(key, lite)
        self.assertIn("apk_version", lite["device_summary"])
        self.assertIn("accessibility_enabled", lite["device_summary"])
        self.assertLess(len(json.dumps(lite)), len(json.dumps(full)) // 4)
        # lite=0은 관리자 전체 health 호환 유지
        self.assertIn("capabilities", full2)

    def test_address_candidates_mismatch_and_stale(self):
        import time as _time
        now = _time.time()
        self.relay.store.data["public_url"] = "https://old.lhr.life"
        self.relay.store.data["public_url_updated_at"] = now - 3600
        supervisor = {"ok": True,
                      "public_url": "https://new.lhr.life",
                      "updated_at": now}
        with self.relay.store.lock:
            info = self.relay._address_info_locked(supervisor)
        self.assertEqual(info["public_url"], "https://new.lhr.life")
        self.assertEqual(info["public_url_source"], "state_file")
        self.assertTrue(info["public_url_mismatch"])
        self.assertFalse(info["public_url_stale"])
        self.assertTrue(info["tunnel_live"])
        stale_sup = {"ok": False,
                     "public_url": "https://new.lhr.life",
                     "updated_at": now - 3600}
        with self.relay.store.lock:
            info = self.relay._address_info_locked(stale_sup)
        self.assertTrue(info["public_url_stale"])
        self.assertFalse(info["tunnel_live"])

    def test_control_ui_admin_token_only_and_action_strips_secret(self):
        # 얇은 껍데기: UI 본체는 릴레이 내장, 관리자 토큰 없이는
        # 루프백에서도 안 열리고, pair_new 중계는 muse_token을 뺀다.
        for path in ("/control/ui", "/control/state"):
            status, _ = call(self.base, "GET", path)
            self.assertEqual(status, 403, path)
            status, _ = call(self.base, "GET", path, token="wrong")
            self.assertEqual(status, 403, path)
        status, _ = call(self.base, "POST", "/control/action",
                         {"action": "pair_new"})
        self.assertEqual(status, 403)
        self.relay.admin_token = "control-admin"
        try:
            status, ui = call(self.base, "GET", "/control/ui",
                              token="control-admin")
            self.assertEqual(status, 200)
            self.assertEqual(ui["ui_version"], ui["relay_version"])
            self.assertIn("냥손 자비스 관제판", ui["html"])
            self.assertIn("nyangson-control", ui["html"])
            # 직접 렌더링 껍데기 계약: 정적 카드 + 브리지 함수 + 준비 신호.
            # (blob iframe 빈 화면 버그 재발 방지)
            self.assertIn("nyangsonControlRoot", ui["html"])
            self.assertIn("__nyangsonControlBridge", ui["html"])
            self.assertIn("__nyangsonControlReady", ui["html"])
            self.assertIn("페어링 코드 발급", ui["html"])
            # 섹션 구분: mobile(빠른 실행·설치) -> PC(설치) -> 공통.
            for label in ("📱 냥손mobile", "냥손mobile 빠른 실행",
                          "냥손mobile 설치 · 한 번에 연결",
                          "💻 냥손PC", "냥손PC 연결 · 토큰 등록", "🐾 공통"):
                self.assertIn(label, ui["html"])
            self.assertLess(ui["html"].index("📱 냥손mobile"),
                            ui["html"].index("💻 냥손PC"))
            self.assertLess(ui["html"].index("💻 냥손PC"),
                            ui["html"].index("🐾 공통"))
            self.assertIn("ev.source!==parent", ui["html"])
            # 척척이 버튼 전수(2026-12-28) 1·3·4·5: PC 핸들러 최상위,
            # 비콘 force, 대체/바쁨 정직 표시, 중복 ID 템플릿 없음.
            html = ui["html"]
            self.assertLess(html.index("function clearPair"),
                            html.index("function downloadPersonalizedPcExe"))
            self.assertIn('document.getElementById("pcExePersonalized")'
                          '.onclick=downloadPersonalizedPcExe;\nfunction pcTokenMsg', html)
            self.assertIn("{force:true}", html)
            self.assertIn("새 명령에 대체돼 실행 안 됐어요", html)
            self.assertIn("앞 명령 실행 중이라 새 명령은 안 보냈어요", html)
            self.assertIn("셔플 적용됐어요", html)
            for dup in ("pairNew", "apkDevice", "apkPersonalized",
                        "apkDeviceFp", "apkBindPassword", "apkMsg"):
                self.assertEqual(html.count('id="%s"' % dup), 1, dup)
            # 릴레이 사망 시 keepalive 설치 여부 질문 + 바로 복사 가능한
            # 설치 문구·복사 버튼이 확인 실패 화면에 있어야 한다.
            self.assertIn("keepalive 크론", ui["html"])
            self.assertIn("설치했나요?", ui["html"])
            self.assertIn("설치 문구 복사", ui["html"])
            self.assertIn("copyKeepalive", ui["html"])
            # 프레시 라이브: 실패 시 옛 버전·주소 줄 제거, 확인 시각 표시.
            self.assertIn('getElementById("versions").textContent=""',
                          ui["html"])
            self.assertIn('getElementById("addr").textContent=""',
                          ui["html"])
            self.assertIn("checked_at", ui["html"])
            self.assertIn("public_url_mismatch", ui["html"])
            self.assertNotIn("muse_token", ui["html"])
            # 공간 배포라 업데이트 버튼 없음(미사용 UI 제거).
            self.assertNotIn('id="upd"', ui["html"])
            self.assertNotIn("업데이트 확인</button>", ui["html"])
            status, state = call(self.base, "GET", "/control/state",
                                 token="control-admin")
            self.assertEqual(status, 200)
            self.assertEqual(state["control_ui"]["ui_version"],
                             state["relay_version"])
            self.assertIn("pair_new", state["control_ui"]["actions"])
            self.relay.store.data["public_url"] = "https://cur.lhr.life"
            status, issued = call(self.base, "POST", "/control/action",
                                  {"action": "pair_new"},
                                  token="control-admin")
            self.assertEqual(status, 200)
            self.assertIn("pairing_link", issued)
            self.assertIn("created_at", issued)
            self.assertNotIn("muse_token", issued)
            self.assertNotIn("pair_id", issued)
            status, err = call(self.base, "POST", "/control/action",
                               {"action": "tasks"},
                               token="control-admin")
            self.assertEqual(status, 400)
            self.assertEqual(err["error"], "unknown_control_action")
        finally:
            self.relay.admin_token = None

    def test_local_control_port_no_token_main_port_still_admin(self):
        # 공간 전용 로컬 관제 포트(터널 미연결)는 토큰 없이 열리고,
        # 본 포트(터널)는 토큰 없으면 그대로 막힌다. 로컬 포트에서는
        # 관제 경로 밖(/pair/new 등)이 열리지 않는다.
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            relay_mod.make_handler(self.relay, local_control=True))
        base = "http://127.0.0.1:%d" % server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            status, ui = call(base, "GET", "/control/ui")
            self.assertEqual(status, 200)
            self.assertIn("빠른 실행", ui["html"])
            status, state = call(base, "POST", "/control/action",
                                 {"action": "state"})
            self.assertEqual(status, 200)
            self.assertEqual(state["control_ui"]["auth"],
                             "local_control_port_no_token")
            status, _ = call(base, "POST", "/pair/new", {})
            self.assertEqual(status, 404)
            status, _ = call(base, "GET", "/status")
            self.assertEqual(status, 404)
            # 본 포트는 토큰 없이 여전히 403 (터널 너머 보호)
            status, _ = call(self.base, "POST", "/control/action",
                             {"action": "state"})
            self.assertEqual(status, 403)
        finally:
            server.shutdown()

    def test_rendezvous_publish_force_payload_and_fresh_reason(self):
        # 버튼 payload {force:true}가 중첩 payload로 와도 강제 재송출되고,
        # 신선해서 대상 0건이면 실패가 아니라 reason+skipped로 채운다.
        created, claimed = self.pair()
        pair_id = None
        with self.relay.store.lock:
            for pid, pair in self.relay.store.data["pairs"].items():
                if pair.get("device_token_hash"):
                    pair_id = pid
                    pair["board_published_at"] = time.time()
                    pair["board_relay_url"] = "https://cur.lhr.life"
        old_board = self.relay.board
        self.relay.board = object()
        try:
            with unittest.mock.patch.object(
                    self.relay, "publish_board_pointer",
                    return_value={"published": True}) as pub:
                result, err = self.relay.control_action(
                    "rendezvous_publish",
                    {"payload": {"force": False,
                                 "relay_url": "https://cur.lhr.life"}})
                self.assertIsNone(err)
                self.assertEqual(result["published"], 0)
                self.assertGreaterEqual(result["skipped"], 1)
                self.assertTrue(result["ok"])
                self.assertEqual(result["reason"], "already_fresh")
                self.assertNotIn("error", result)
                pub.assert_not_called()
                result, err = self.relay.control_action(
                    "rendezvous_publish",
                    {"payload": {"force": True,
                                 "relay_url": "https://cur.lhr.life"}})
                self.assertIsNone(err)
                self.assertGreaterEqual(result["published"], 1)
                self.assertTrue(result["ok"])
        finally:
            self.relay.board = old_board

    def test_control_media_buttons_queue_and_report_result(self):
        created, claimed = self.pair()
        device = claimed["device_token"]
        self.relay.admin_token = "admin-test"
        try:
            status, ui = call(self.base, "GET", "/control/ui",
                              token="admin-test")
            self.assertEqual(status, 200)
            self.assertIn("빠른 실행", ui["html"])
            self.assertIn("mediaPlayPause", ui["html"])
            # 빠른실행 실패 표시는 10초 안에 끝난다. 중첩 타임아웃은
            # 안쪽일수록 짧게: 릴레이 5초 < 껍데기 6.5초 < UI 8.5초.
            self.assertIn("8500).then", ui["html"])
            self.assertIn("quickScreenOff", ui["html"])
            self.assertIn("quickAudioTts", ui["html"])
            self.assertIn("비콘 재송출 안 됐어요", ui["html"])
            self.assertNotIn('bridge(action).then(function(){el.textContent=msg', ui["html"])
            self.assertIn("media_status", ui["html"])
            self.assertIn("10초 안에 응답이 없어요", ui["html"])
            for action in relay_mod.MEDIA_ACTIONS:
                self.assertIn('data-media="%s"' % action, ui["html"])
            # 쇼케이스 팔레트·볼륨 버튼 디자인 토큰 (2026-12-25)
            for token in ("--bg:#fbf8f3", "blur(95px)", "backdrop-filter:blur(14px)",
                          "button.quick", "var(--accent-glow)", 'class="orb a"',
                          "card t-orange"):
                self.assertIn(token, ui["html"])
            # 모든 미디어 액션이 큐에 들어가고 allowed_actions에 있다.
            for action in relay_mod.MEDIA_ACTIONS:
                status, result = call(
                    self.base, "POST", "/control/action",
                    {"action": action, "payload": {"wait_seconds": 0}},
                    token="admin-test")
                self.assertEqual(status, 200, action)
                self.assertTrue(result["queued"], action)
                self.assertEqual(result["action"], action)
                status, nxt = call(self.base, "GET", "/tasks/next?timeout=2",
                                   token=device)
                self.assertEqual(status, 200)
                # 모든 관제 미디어 버튼은 JSON batch 원큐로 간다
                # (셔플만 되고 나머지 안 먹던 문제, 2026-12-25).
                self.assertEqual(nxt["action"], "batch")
                self.assertEqual(nxt["payload"],
                                 {"steps": [{"action": action}],
                                  "observe": "none"})
                self.assertIn(action, nxt["allowed_actions"])
                # observe/target_package가 null이면 폰으로 보내지 않는다.
                # APK optString이 명시적 null을 "null" 문자열로 읽어
                # bad_observe: null로 죽던 실측 버그 회귀 방지.
                self.assertEqual(nxt["observe"], "none")
                self.assertNotIn("target_package", nxt)
                call(self.base, "POST", "/tasks/%s/result" % nxt["id"],
                     {"ok": True, "result": {"ok": True, "steps": [
                         {"action": action, "ok": True}]}},
                     token=device)
            # 모르는 미디어 액션은 거부한다.
            status, err = call(self.base, "POST", "/control/action",
                               {"action": "media_eject"},
                               token="admin-test")
            self.assertEqual(status, 400)
            self.assertEqual(err["error"], "unknown_control_action")
            # 결과까지 기다려 done과 폰 결과 요약을 돌려준다.
            def phone():
                st, nxt = call(self.base, "GET", "/tasks/next?timeout=5",
                               token=device)
                if st != 200:
                    return
                call(self.base, "POST",
                     "/tasks/%s/result" % nxt["id"],
                     {"ok": True,
                      "result": {"ok": True, "steps": [
                          {"action": nxt["payload"]["steps"][0]["action"],
                           "ok": True,
                           "dispatched": True, "verified": True,
                           "music_active_after": True}]}},
                     token=device)
            t = threading.Thread(target=phone, daemon=True)
            t.start()
            status, result = call(self.base, "POST", "/control/action",
                                  {"action": "media_next"},
                                  token="admin-test")
            t.join(timeout=5)
            self.assertEqual(status, 200)
            self.assertEqual(result["status"], "done")
            self.assertTrue(result["ok"])
            self.assertFalse(result["queued"])
            self.assertTrue(
                result["result"]["steps"][0]["verified"])
            # control-result 이중 조회: 관제가 읽은 뒤 Muse가 같은
            # task를 읽어도 결과가 남아 있어야 한다(첫 조회 삭제 금지).
            status, again = call(
                self.base, "GET", "/tasks/%s" % result["task_id"],
                token=created["muse_token"])
            self.assertEqual(status, 200)
            self.assertEqual(again["status"], "done")
            self.assertTrue(again["result"]["steps"][0]["verified"])
            # media_status: 느린 실행의 늦은 결과를 UI가 폴링으로 받는다.
            status, mstat = call(
                self.base, "POST", "/control/action",
                {"action": "media_status",
                 "payload": {"task_id": result["task_id"],
                             "wait_seconds": 0}},
                token=self.relay.admin_token)
            self.assertEqual(status, 200)
            self.assertEqual(mstat["status"], "done")
            self.assertEqual(mstat["action"], "media_next")
            # 직접 호출 {task_id}도 허용
            status, mstat2 = call(
                self.base, "POST", "/control/action",
                {"action": "media_status", "task_id": result["task_id"],
                 "wait_seconds": 0}, token="admin-test")
            self.assertEqual(status, 200)
            self.assertEqual(mstat2["status"], "done")
            self.assertTrue(mstat["result"]["steps"][0]["verified"])
            # 미디어 batch가 아닌 작업은 관제 포트로 읽지 못한다.
            status, err = call(
                self.base, "POST", "/control/action",
                {"action": "media_status",
                 "payload": {"task_id": "no-such-task"}},
                token=self.relay.admin_token)
            self.assertEqual(status, 404)
            self.assertEqual(err["error"], "media_task_not_found")
        finally:
            self.relay.admin_token = None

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

    def test_origin_binding_muse_and_admin(self):
        created, claimed = self.pair()
        muse, device = created["muse_token"], claimed["device_token"]
        proxied = {"X-Forwarded-For": "203.0.113.9",
                   "Host": "relay.example-tunnel.test"}
        # 토큰이 맞아도 터널·프록시 경유 뮤즈 API는 403
        status, body = call(self.base, "POST", "/tasks",
                            {"action": "snapshot"}, token=muse,
                            headers=proxied)
        self.assertEqual((status, body["error"]), (403, "origin_not_bound"))
        status, body = call(self.base, "GET", "/checkpoints", token=muse,
                            headers={"Cf-Connecting-Ip": "203.0.113.9"})
        self.assertEqual((status, body["error"]), (403, "origin_not_bound"))
        # 관리자 API도 마찬가지 (루프백으로 보여도 프록시 헤더면 거부)
        status, _ = call(self.base, "POST", "/pair/new", {}, headers=proxied)
        self.assertEqual(status, 403)
        status, _ = call(self.base, "GET", "/status", headers=proxied)
        self.assertEqual(status, 403)
        # 직접 로컬 뮤즈 호출은 정상, 폰 기기 API는 터널 경유도 정상
        status, task = call(self.base, "POST", "/tasks",
                            {"action": "snapshot"}, token=muse)
        self.assertEqual(status, 201)
        status, nxt = call(self.base, "GET", "/tasks/next?timeout=2",
                           token=device, headers=proxied)
        self.assertEqual(status, 200)
        self.assertEqual(nxt["id"], task["id"])
        # 판정 함수 단위: 비루프백·공개 Host 거부, 로컬 Host 허용
        self.assertFalse(relay_mod.local_origin_ok("192.168.0.5", {}))
        self.assertFalse(relay_mod.local_origin_ok(
            "127.0.0.1", {"Host": "relay.example-tunnel.test"}))
        self.assertTrue(relay_mod.local_origin_ok(
            "127.0.0.1", {"Host": "127.0.0.1:8787"}))
        self.assertTrue(relay_mod.local_origin_ok("::1", {"Host": "[::1]:8787"}))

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
            {"action": "deep_link", "payload": {"uri": "https://relay.lhr.life/x"}},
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

    def test_result_kept_for_second_reader_until_ttl(self):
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
        self.assertEqual(again["result"], {"screen": "secret-ish"})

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
        # v3 비밀은 relay_data에 없다(별도 비밀 파일에만).
        self.assertNotIn(claimed["rendezvous_secret"], raw)
        self.assertNotIn("rendezvous_secret", raw)
        self.assertNotIn("board_refresh_token", raw)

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

    def test_program_json_xml_compile_and_guards(self):
        created, claimed = self.pair()
        muse = created["muse_token"]
        xml = ('<program id="kakao-out" on_error="checkpoint">'
               '<step action="open_app" package="com.kakao.talk"/>'
               '<step action="tap" label="나와의 채팅"/></program>')
        status, task = call(self.base, "POST", "/tasks",
                            {"action": "program_run",
                             "payload": {"program": xml}}, token=muse)
        self.assertEqual(status, 201)
        steps = task["payload"]["steps"]
        self.assertEqual([st["action"] for st in steps],
                         ["open_app", "tap"])
        self.assertEqual(steps[0]["on_error"], "checkpoint")
        # 위험 라벨·금지 액션·DOCTYPE은 컴파일 단계에서 거부
        for bad in ({"steps": [{"action": "tap",
                                "payload": {"label": "구매하기"}}]},
                    {"steps": [{"action": "adb_shell",
                                "payload": {"command": "id"}}]},
                    {"steps": [{"action": "file_read",
                                "payload": {"path": "a.txt"}}]},
                    '<!DOCTYPE x><program><step action="home"/></program>',
                    {"steps": [{"action": "home", "on_error": "retry"}]}):
            status, _ = call(self.base, "POST", "/tasks",
                             {"action": "program_run",
                              "payload": {"program": bad}}, token=muse)
            self.assertIn(status, (400, 403), bad)
        # routine.program -> steps로 컴파일되어 저장
        routine = {"id": "out-1", "name": "외출", "enabled": True,
                   "trigger": {"type": "time", "time": "09:00", "days": []},
                   "missed_policy": "skip", "program": xml}
        status, task = call(self.base, "POST", "/tasks",
                            {"action": "routine_create",
                             "payload": {"routine": routine}}, token=muse)
        self.assertEqual(status, 201)
        saved = task["payload"]["routine"]
        self.assertNotIn("program", saved)
        self.assertEqual(len(saved["steps"]), 2)

    def test_exception_resolve_allowed_and_guarded(self):
        created, claimed = self.pair()
        muse = created["muse_token"]
        # 단독·batch·program 어디서든 허용(예외 루틴)
        for payload in ({"action": "exception_resolve",
                         "payload": {"max_rounds": 3}},
                        {"action": "batch", "payload": {"steps": [
                            {"action": "exception_resolve",
                             "payload": {"max_rounds": 1}}]}},
                        {"action": "program_run", "payload": {"program": {
                            "format": "nyangson-program/1", "id": "exc",
                            "steps": [{"action": "exception_resolve",
                                       "payload": {}}]}}}):
            status, _ = call(self.base, "POST", "/tasks", payload, token=muse)
            self.assertEqual(status, 201, payload)
        # max_rounds 범위 밖은 거부
        for bad in (0, 4, "x"):
            status, _ = call(self.base, "POST", "/tasks",
                             {"action": "exception_resolve",
                              "payload": {"max_rounds": bad}}, token=muse)
            self.assertIn(status, (400, 403), bad)
        # capabilities에 예외 루틴이 실린다
        note = relay_mod.CAPABILITIES["screen"]["exception_resolve"]["note"]
        self.assertIn("x일간 열지 않기", note)
        self.assertIn("checkpoint", note)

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
            "relay_url": "https://old-tunnel.lhr.life",
            "rendezvous_url": pointer_url})
        self.assertEqual(status, 201)
        self.assertEqual(created["rendezvous_url"], pointer_url)
        self.assertIn("&rendezvous=https%3A%2F%2Fuser.github.io", created["pairing_link"])
        # claim 전에는 포인터 발급 불가 (서명 키가 아직 없음)
        status, _ = call(self.base, "POST", "/rendezvous/pointer",
                         {"relay_url": "https://new.lhr.life",
                          "pair_id": created["pair_id"]})
        self.assertEqual(status, 409)
        status, claimed = call(self.base, "POST", "/pair/claim",
                               {"code": created["code"], "device": "test-phone"})
        self.assertEqual(status, 200)
        self.assertEqual(claimed["rendezvous_url"], pointer_url)
        # http 주소는 포인터에 못 넣는다
        status, _ = call(self.base, "POST", "/rendezvous/pointer",
                         {"relay_url": "http://new.lhr.life",
                          "pair_id": created["pair_id"]})
        self.assertEqual(status, 400)
        status, pointer = call(self.base, "POST", "/rendezvous/pointer",
                               {"relay_url": "https://new-tunnel.lhr.life/",
                                "pair_id": created["pair_id"]})
        self.assertEqual(status, 200)
        self.assertEqual(pointer["relay_url"], "https://new-tunnel.lhr.life")
        # seq 하한은 epoch 초: 상태 리셋 뒤에도 옛 seq보다 크다
        self.assertGreaterEqual(pointer["seq"], pointer["issued_at"])
        # v3: 폰과 같은 방식으로 검증. 서명 키는 claim 때 받은
        # rendezvous_secret에서 도메인 분리해 유도한다.
        self.assertEqual(pointer["v"], 3)
        secret = bytes.fromhex(claimed["rendezvous_secret"])
        sig_key = hashlib.sha256(
            secret + b"nyangson-rendezvous-v3-sig").digest()
        message = "nyangson-rendezvous-v3\n%s\n%s\n%d\n%d" % (
            pointer["pair_id"], pointer["relay_url"],
            pointer["seq"], pointer["issued_at"])
        expected = hmac.new(sig_key, message.encode(),
                            hashlib.sha256).hexdigest()
        self.assertEqual(pointer["sig"], expected)
        # relay_data만으로는 위조 불가: device_token 해시로 만든 서명은
        # v3 검증에서 실패한다.
        token_hash = hashlib.sha256(claimed["device_token"].encode()).digest()
        forged = hmac.new(token_hash, message.encode(),
                          hashlib.sha256).hexdigest()
        self.assertNotEqual(pointer["sig"], forged)
        # 재발급하면 seq가 올라가 옛 포인터 재사용을 막는다
        status, pointer2 = call(self.base, "POST", "/rendezvous/pointer",
                                {"relay_url": "https://newer.lhr.life"})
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
            # 긴 목록 스크롤 찾기: 상한 120·양방향·위치 기억·모드/상태
            {"action": "scroll_find_tap",
             "payload": {"query": "Tailscale", "max_scrolls": 120,
                         "both_ways": True, "memory": True}},
            {"action": "scroll_find",
             "payload": {"query": "Tailscale"}},
            {"action": "scroll_find_toggle",
             "payload": {"query": "Tailscale", "state": "on"}},
            {"action": "batch", "payload": {"steps": [
                {"action": "scroll_find_toggle",
                 "payload": {"query": "냥손", "state": "off"}}]}},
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
        # observe 없음/null은 기본값으로 통과하고, 폰 응답에 null로 실리지 않는다.
        for body in ({"action": "media_play"},
                     {"action": "media_play_pause", "observe": None},
                     {"action": "media_next", "payload": {"observe": None}}):
            status, task = call(self.base, "POST", "/tasks", body, token=muse)
            self.assertEqual(status, 201, body)
            self.assertNotIn("observe", task)
            self.assertNotIn("target_package", task)
        # 권한 창 허용은 묻지 말고 자동: 앱 사용 중일 때만 허용 우선,
        # 없으면 허용. 옛 표시(user_approved_allow)는 호환만 유지한다.
        for body in ({"action": "tap", "payload": {
                        "label": "허용", "exact": True,
                        "user_approved_allow": True}},
                     {"action": "tap", "payload": {
                        "label": "앱 사용 중일 때만 허용"}},
                     {"action": "tap", "payload": {
                        "label": "앱 사용 중에만 허용",
                        "user_approved_allow": True}},
                     {"action": "tap", "payload": {"label": "허용"}}):
            status, task = call(self.base, "POST", "/tasks", body, token=muse)
            self.assertEqual(status, 201, body)
        bad = [
            ({"action": "tap", "payload": {"label": "확인",
                                           "user_approved_allow": True}}, 403),
            ({"action": "tap", "payload": {"label": "허용", "x": 10, "y": 10,
                                           "user_approved_allow": True}}, 403),
            ({"action": "tap", "payload": {"label": "허용 안함",
                                           "user_approved_allow": True}}, 403),
            # 이번만 허용은 표시 유무와 무관하게 금지.
            ({"action": "tap", "payload": {"label": "이번만 허용"}}, 403),
            ({"action": "tap", "payload": {"label": "이번만 허용",
                                           "user_approved_allow": True}}, 403),
            ({"action": "tap", "payload": {"label": "Only this time"}}, 403),
            ({"action": "search", "payload": {"value": "x",
                                              "label": "비밀번호"}}, 403),
            ({"action": "tap_best", "payload": {"query": "구매하기"}}, 403),
            ({"action": "scroll_find_tap",
              "payload": {"query": "x", "max_scrolls": 121}}, 400),
            ({"action": "scroll_find",
              "payload": {"query": "x", "mode": "bogus"}}, 400),
            ({"action": "scroll_find_toggle",
              "payload": {"query": "x", "state": "maybe"}}, 400),
            ({"action": "scroll_find_toggle",
              "payload": {"query": "구매하기", "state": "on"}}, 403),
            ({"action": "snapshot", "payload": {"mode": "raw"}}, 400),
            ({"action": "wait_package", "payload": {"package": "nope"}}, 400),
            ({"action": "media_play", "observe": "null"}, 400),
            ({"action": "media_play_pause", "observe": "bogus"}, 400),
        ]
        for body, want in bad:
            status, _ = call(self.base, "POST", "/tasks", body, token=muse)
            self.assertEqual(status, want, body)

    def test_senses_actions_and_guards(self):
        # 눈귀손: 캡쳐/소리 재생/듣기 허용, 상한·형식·예약 실행 가드.
        import base64 as _b64
        created, _ = self.pair()
        muse = created["muse_token"]
        voice = _b64.b64encode(b"fake-mp3-bytes").decode()
        ok_bodies = [
            {"action": "screenshot", "payload": {"max_width": 720}},
            {"action": "audio_play", "payload": {"text": "헬로 형님"}},
            {"action": "audio_play", "payload": {
                "audio_base64": voice, "format": "mp3", "wait": True}},
            {"action": "audio_listen", "payload": {"duration_ms": 5000}},
            {"action": "audio_stop"},
            {"action": "camera_capture", "payload": {"facing": "back"}},
            {"action": "camera_capture", "payload": {"facing": "front", "max_width": 1280}},
        ]
        for body in ok_bodies:
            status, _ = call(self.base, "POST", "/tasks", body, token=muse)
            self.assertEqual(status, 201, body)
        bad = [
            {"action": "screenshot", "payload": {"max_width": 9999}},
            {"action": "audio_play", "payload": {}},
            {"action": "audio_play", "payload": {
                "text": "x", "audio_base64": voice}},
            {"action": "audio_play", "payload": {
                "audio_base64": "!!!not-base64!!!"}},
            {"action": "audio_play", "payload": {
                "audio_base64": voice, "format": "exe"}},
            {"action": "audio_listen", "payload": {"duration_ms": 60000}},
            {"action": "camera_capture", "payload": {"facing": "side"}},
            {"action": "camera_capture", "payload": {"max_width": 9999}},
            {"action": "batch", "payload": {"steps": [
                {"action": "camera_capture"}, {"action": "camera_capture"}]}},
            {"action": "batch", "payload": {"steps": [
                {"action": "screenshot"}, {"action": "screenshot"}]}},
            # 캡쳐/듣기는 루틴·명령집합 예약 실행 금지.
            {"action": "program_run", "payload": {"program": {
                "format": "nyangson-program/1", "id": "p1", "steps": [
                    {"action": "audio_listen", "payload": {}}]}}},
            {"action": "program_run", "payload": {"program": {
                "format": "nyangson-program/1", "id": "p2", "steps": [
                    {"action": "camera_capture", "payload": {}}]}}},
        ]
        for body in bad:
            status, _ = call(self.base, "POST", "/tasks", body, token=muse)
            self.assertIn(status, (400, 403), body)
        # base64 결과는 마스킹에 깨지지 않는다.
        mask_sensitive = relay_mod.mask_sensitive
        blob = "1234567890123456" * 4
        self.assertEqual(mask_sensitive({"image_base64": blob})["image_base64"],
                         blob)
        self.assertEqual(mask_sensitive({"audio_base64": blob})["audio_base64"],
                         blob)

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
        # capabilities는 관리자 health에만 나온다.
        self.relay.admin_token = "test-admin-token"
        try:
            status, health = call(self.base, "GET", "/health",
                                  token="test-admin-token")
        finally:
            self.relay.admin_token = None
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
            restart=lambda: self.restarted.append(True),
            # 서명된 MANIFEST 시뮬레이션. 기본 검증기 거부 테스트는 따로.
            manifest_verifier=lambda m: m)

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

    def test_supervisor_synced_even_when_relay_up_to_date(self):
        # 감독자 파일이 없으면 릴레이가 최신이어도 동기화한다
        # (터널 복구 스레드가 영영 못 도는 구멍 방지).
        sup_source = b"# supervisor\n"
        files = {"https://example.test/MANIFEST.json": json.dumps(
                     self.manifest(
                         relay_version=relay_mod.VERSION,
                         supervisor_url="tunnel_supervisor.py",
                         supervisor_sha256=hashlib.sha256(
                             sup_source).hexdigest())).encode("utf-8"),
                 "https://example.test/tunnel_supervisor.py": sup_source}
        up = relay_mod.SelfUpdater(
            self.relay, manifest_url="https://example.test/MANIFEST.json",
            target_path=self.target,
            fetch=lambda url, max_bytes: files[url],
            restart=lambda: self.restarted.append(True),
            manifest_verifier=lambda m: m)
        with unittest.mock.patch.dict(os.environ, {"HOME": self.tmp.name}):
            self.assertEqual(up.check_once(), "up_to_date")
            dest = os.path.join(self.tmp.name, ".config", "nyangson",
                                "tunnel_supervisor.py")
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), sup_source)
        self.assertEqual(
            self.relay.autoupdate_state["supervisor_sync"],
            "supervisor_updated")

    def test_restart_failure_rolls_back(self):
        files = {"https://example.test/MANIFEST.json":
                 json.dumps(self.manifest()).encode("utf-8"),
                 "https://example.test/relay.py": self.new_source}
        def boom():
            raise OSError("exec failed")
        up = relay_mod.SelfUpdater(
            self.relay, manifest_url="https://example.test/MANIFEST.json",
            target_path=self.target,
            fetch=lambda url, max_bytes: files[url], restart=boom,
            manifest_verifier=lambda m: m)
        self.assertEqual(up.check_once(), "restart_failed_rolled_back")
        self.assertIn(relay_mod.VERSION, self.target_text())
        state = self.relay.autoupdate_state
        self.assertEqual(state["previous_version"], relay_mod.VERSION)
        self.assertEqual(state["new_version"], "9.9.9")
        self.assertEqual(state["new_sha256"],
                         hashlib.sha256(self.new_source).hexdigest())
        self.assertIsNotNone(state["previous_sha256"])
        self.assertIsNotNone(state["last_update_at"])
        self.assertIsNotNone(state["rolled_back_at"])

    def test_unsigned_manifest_rejected_by_default_verifier(self):
        # 서명 필드가 없는 옛 MANIFEST는 새 릴레이가 거부한다.
        files = {"https://example.test/MANIFEST.json":
                 json.dumps(self.manifest()).encode("utf-8"),
                 "https://example.test/relay.py": self.new_source}
        up = relay_mod.SelfUpdater(
            self.relay, manifest_url="https://example.test/MANIFEST.json",
            target_path=self.target,
            fetch=lambda url, max_bytes: files[url],
            restart=lambda: self.restarted.append(True))
        self.assertEqual(up.check_once(), "manifest_signature_invalid")
        self.assertIn(relay_mod.VERSION, self.target_text())
        self.assertEqual(self.restarted, [])

    def test_forged_manifest_signature_rejected(self):
        forged = self.manifest(
            signature_alg="RS256",
            signing_key_fingerprint=relay_mod.SIGNING_KEY_FINGERPRINT,
            signed_payload_b64=base64.b64encode(b"{}").decode(),
            signature_b64=base64.b64encode(b"\x01" * 384).decode())
        self.assertIsNone(relay_mod.verify_manifest_signature(forged))
        self.assertIsNone(relay_mod.verify_manifest_signature(
            self.manifest()))  # 무서명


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

    def test_public_health_ok_via_proxy_file_and_loopback_direct(self):
        # 광고 루프 주소 판정: 공개 주소는 프록시 파일 경유, 루프백은
        # 직접만. 프록시 필수 VM에서 직접만 하면 새 주소 검증이 영원히
        # 실패해 옛 주소를 광고한다(2026-12-24 척척이 실측).
        attempts = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return b'{"ok": true}'

        class Opener:
            def __init__(self, proxies):
                self.proxies = proxies

            def open(self, req, timeout=None):
                attempts.append((req.full_url, self.proxies,
                                 req.get_header("Authorization")))
                return Resp()

        orig = relay_mod.build_opener

        def fake_build_opener(*handlers):
            proxies = {}
            for h in handlers:
                proxies = getattr(h, "proxies", proxies)
            return Opener(proxies)

        relay_mod.build_opener = fake_build_opener
        try:
            with tempfile.TemporaryDirectory() as tmp:
                proxy_file = os.path.join(tmp, "proxy.env")
                with open(proxy_file, "w", encoding="utf-8") as f:
                    f.write("https_proxy=http://proxy.test:3128\n")
                self.assertTrue(relay_mod._public_health_ok(
                    "https://x.lhr.life", proxy_file=proxy_file,
                    etc_path=os.path.join(tmp, "none")))
                self.assertTrue(relay_mod._public_health_ok(
                    "http://127.0.0.1:8787", proxy_file=proxy_file,
                    etc_path=os.path.join(tmp, "none")))
        finally:
            relay_mod.build_opener = orig
        self.assertEqual(attempts[0][1],
                         {"https": "http://proxy.test:3128"})
        self.assertEqual(attempts[1][1], {})
        self.assertTrue(all(a[2] is None for a in attempts))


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
            health = relay.health(admin=True)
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
            health = relay.health(admin=True)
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
            health = relay.health(admin=True)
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

    def test_busy_device_online_despite_stale_last_seen(self):
        # 긴 작업 실행 중 폰 폴링이 멈춰 last_seen이 낡아도,
        # 전달된 작업이 만료 전이면 온라인+작업 중이어야 한다.
        with tempfile.TemporaryDirectory() as tmp:
            relay = relay_mod.Relay(os.path.join(tmp, "relay_data.json"))
            created = relay.pair_new()
            claimed, err = relay.pair_claim(created["code"], "busy-phone")
            self.assertIsNone(err)
            pair = relay.pair_for_device(claimed["device_token"])
            muse_pair = relay.pair_for_muse(created["muse_token"])
            task, err = relay.task_create(muse_pair, {"action": "snapshot"})
            self.assertIsNone(err)
            got = relay.task_next(pair, 0)
            self.assertEqual(got["status"], "delivered")
            pair["last_seen_at"] = time.time() - 180  # 작업 중 3분 무폴링
            health = relay.health(lite=True, admin=True)
            self.assertEqual(health["online_devices"], 1)
            self.assertTrue(health["device_summary"]["busy"])
            self.assertIsNotNone(health["device_summary"]["busy_since"])
            dev = relay.status()["devices"][0]
            self.assertTrue(dev["online"]); self.assertTrue(dev["busy"])
            # 작업이 만료되면 다시 오프라인
            relay.store.data["tasks"][task["id"]]["expires_at"] = time.time() - 1
            health = relay.health(lite=True, admin=True)
            self.assertEqual(health["online_devices"], 0)
            self.assertFalse(health["device_summary"]["busy"])


class FakeBoard:
    """비콘 저장소 가짜: 익명 계정 발급과 자기 칸 송출만 흉내낸다."""

    def __init__(self, fail=False):
        self.base_url = "https://board.lhr.life"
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

    def read(self, uid):
        return self.cells.get(uid)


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


def decrypt_board_pointer_v3(rendezvous_secret, pointer):
    """폰 v3 방식: secret에서 enc 키를 도메인 분리해 유도·복호화."""
    secret = bytes.fromhex(rendezvous_secret)
    enc_key = hashlib.sha256(
        secret + b"nyangson-rendezvous-v3-enc").digest()
    nonce = base64.b64decode(pointer["nonce"])
    ct_tag = base64.b64decode(pointer["ct"])
    ct, tag = ct_tag[:-16], ct_tag[-16:]
    words = relay_mod._aes256_round_keys(enc_key)
    h_int = int.from_bytes(
        relay_mod._aes256_encrypt_block(words, b"\0" * 16), "big")
    aad = ("nyangson-rendezvous-v3\n%s\n%d\n%d" % (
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
        # 광고 전 health 게이트 기본값은 통과로 두고, 죽은 주소
        # 케이스만 health_fn을 명시해 검증한다.
        orig = relay_mod._public_health_ok
        relay_mod._public_health_ok = lambda url, **kw: True
        self.addCleanup(setattr, relay_mod, "_public_health_ok", orig)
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
        created = relay.pair_new(relay_url="https://tunnel.lhr.life")
        self.assertTrue(created["rendezvous_url"].startswith(
            "https://board.lhr.life/pointers/uid"))
        self.assertIn("&rendezvous=", created["pairing_link"])
        claimed, err = relay.pair_claim(created["code"], "phone")
        self.assertIsNone(err)
        self.assertEqual(claimed["rendezvous_url"],
                         created["rendezvous_url"])
        outcome = relay.publish_board_pointer(
            created["pair_id"], "https://new-tunnel.lhr.life")
        self.assertTrue(outcome["published"])
        cell = board.cells["uid1"]
        self.assertNotIn("new-tunnel", cell)  # 주소는 암호문으로만
        pointer = json.loads(cell)
        self.assertEqual(pointer["v"], 3)
        # 서명 검증 (폰 v3 방식: secret에서 sig 키 도메인 분리 유도)
        secret = bytes.fromhex(claimed["rendezvous_secret"])
        sig_key = hashlib.sha256(
            secret + b"nyangson-rendezvous-v3-sig").digest()
        message = "nyangson-rendezvous-v3\n%s\n%d\n%d\n%s\n%s" % (
            pointer["pair_id"], pointer["seq"], pointer["issued_at"],
            pointer["nonce"], pointer["ct"])
        self.assertEqual(
            pointer["sig"],
            hmac.new(sig_key, message.encode(), hashlib.sha256).hexdigest())
        # relay_data만으로는 위조 불가: device_token 해시 서명은 실패
        token_hash = hashlib.sha256(claimed["device_token"].encode()).digest()
        self.assertNotEqual(
            pointer["sig"],
            hmac.new(token_hash, message.encode(),
                     hashlib.sha256).hexdigest())
        self.assertEqual(
            decrypt_board_pointer_v3(claimed["rendezvous_secret"], pointer),
            "https://new-tunnel.lhr.life")
        health = relay.health(admin=True)
        self.assertTrue(health["board"]["enabled"])
        self.assertEqual(health["board"]["pairs_with_board"], 1)
        self.assertIsNotNone(health["board"]["last_published_at"])
        # 상태 파일·비밀 파일 권한 600
        self.assertEqual(os.stat(relay.store.path).st_mode & 0o777, 0o600)
        self.assertEqual(
            os.stat(relay.secrets_path).st_mode & 0o777, 0o600)
        # secret/refresh는 relay_data에 없고 비밀 파일에만 있다
        with open(relay.store.path, encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn(claimed["rendezvous_secret"], raw)
        self.assertNotIn("refresh-1", raw)
        self.assertNotIn("board_refresh_token", raw)
        with open(relay.secrets_path, encoding="utf-8") as f:
            secrets_data = json.load(f)
        entry = secrets_data[created["pair_id"]]
        self.assertEqual(entry["rendezvous_secret"],
                         claimed["rendezvous_secret"])
        self.assertEqual(entry["board_refresh_token"], "refresh-1")

    def test_board_down_pairing_still_works(self):
        relay = self.make_relay(FakeBoard(fail=True))
        created = relay.pair_new(relay_url="https://tunnel.lhr.life")
        self.assertNotIn("rendezvous_url", created)
        claimed, err = relay.pair_claim(created["code"], "phone")
        self.assertIsNone(err)
        self.assertIsNone(claimed["rendezvous_url"])

    def test_explicit_rendezvous_respected(self):
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new(
            relay_url="https://tunnel.lhr.life",
            rendezvous_url="https://me.github.io/rendezvous.json")
        self.assertEqual(created["rendezvous_url"],
                         "https://me.github.io/rendezvous.json")
        claimed, err = relay.pair_claim(created["code"], "phone")
        self.assertIsNone(err)
        pointer, err = relay.rendezvous_pointer(
            "https://new.lhr.life", created["pair_id"])
        self.assertIsNone(err)
        self.assertEqual(pointer["v"], 3)  # secret 있으면 v3 평문 포인터
        self.assertTrue(pointer["board"]["published"])  # 비콘 저장소에도 함께
        pair = relay.store.data["pairs"][created["pair_id"]]
        self.assertEqual(pair["rendezvous_url"],
                         "https://me.github.io/rendezvous.json")

    def test_publish_all_only_stale_or_changed(self):
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new()
        relay.pair_claim(created["code"], "phone")
        first = relay.publish_all_board("https://a.lhr.life")
        self.assertEqual(first["published"], 1)
        again = relay.publish_all_board("https://a.lhr.life")
        self.assertEqual(again["published"], 0)  # 낡지 않았고 주소 같음
        self.assertTrue(again["ok"])  # 정상 스킵은 실패가 아니다
        self.assertEqual(again["skipped"], 1)
        self.assertEqual(again["reason"], "already_fresh")
        changed = relay.publish_all_board("https://b.lhr.life")
        self.assertEqual(changed["published"], 1)  # 주소 변경
        forced = relay.publish_all_board("https://b.lhr.life", force=True)
        self.assertEqual(forced["published"], 1)
        seq = json.loads(board.cells["uid1"])["seq"]
        self.assertGreaterEqual(seq, int(time.time()) - 5)  # epoch 하한·단조

    def test_advertise_periodic_and_readback_verified(self):
        # 미아 찾기 게시판: 광고는 주기적으로 확실히 재송출되고,
        # 송출 뒤 게시판을 다시 읽어 확인한다. 주기 안이면 건너뛴다.
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new()
        relay.pair_claim(created["code"], "phone")
        relay.publish_all_board("https://a.lhr.life")
        first = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        self.assertEqual(first["advertised"], 1)  # 첫 광고는 즉시
        skipped = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        self.assertTrue(skipped["skipped"])  # 같은 주소·주기 안
        pair = relay.store.data["pairs"][created["pair_id"]]
        pair["board_published_at"] -= relay_mod.BOARD_ADVERTISE_INTERVAL + 1
        out = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        self.assertEqual(out["advertised"], 1)
        self.assertEqual(out["verified"], 1)
        self.assertEqual(out["address"], "https://a.lhr.life")

    def test_advertise_adopts_state_candidate_when_supervisor_pending(self):
        # 감독자가 pending에 멈춰도 상태 파일의 새 주소가 닿으면
        # 광고 루프가 그 주소를 게시판에 올린다.
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new()
        relay.pair_claim(created["code"], "phone")
        relay.publish_all_board("https://old.lhr.life")
        with tempfile.TemporaryDirectory() as td:
            state_file = os.path.join(td, "relay-state.json")
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"public_url": "https://new.lhr.life",
                           "ok": False,
                           "trouble": {"reason": "new_tunnel_health_pending"}}, f)
            out = relay.advertise_board_once(
                state_file=state_file,
                health_fn=lambda url: url == "https://new.lhr.life")
        self.assertTrue(out["adopted_state_url"])
        self.assertEqual(out["address"], "https://new.lhr.life")
        self.assertEqual(out["verified"], 1)
        self.assertEqual(relay.store.data["public_url"],
                         "https://new.lhr.life")
        # 닿지 않는 후보는 광고하지 않는다.
        with tempfile.TemporaryDirectory() as td:
            state_file = os.path.join(td, "relay-state.json")
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"public_url": "https://dead.lhr.life"}, f)
            out = relay.advertise_board_once(
                state_file=state_file, health_fn=lambda url: False,
                force=True)
        self.assertEqual(out["address"], "https://new.lhr.life")

    def test_advertise_address_change_immediate_not_periodic(self):
        # 주소 회전 후 보드 송출·관제 기록은 새 주소인데 광고 상태만
        # 옛 주소로 10분 남던 실측(2026-12-24): 현재 주소가 마지막
        # 광고 주소와 다르면 주기를 기다리지 않고 즉시 재송출한다.
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new()
        relay.pair_claim(created["code"], "phone")
        relay.publish_all_board("https://old.lhr.life")
        first = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        self.assertEqual(first["address"], "https://old.lhr.life")
        # 감독자가 새 주소로 송출·기록 갱신(최근 송출이라 주기 안)
        relay.publish_all_board("https://new.lhr.life")
        out = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        self.assertTrue(out["address_changed"])
        self.assertEqual(out["advertised"], 1)
        self.assertEqual(out["verified"], 1)
        self.assertEqual(out["address"], "https://new.lhr.life")
        self.assertEqual(relay.board_advertise_state["address"],
                         "https://new.lhr.life")
        # 같은 주소면 다시 주기 안 건너뜀
        skipped = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        self.assertTrue(skipped["skipped"])

    def test_advertise_failure_backoff_keeps_old_address(self):
        # 송출 실패 시 광고 주소는 옛 값으로 남고 백오프 동안 재시도
        # 하지 않는다. 백오프가 지나면 주소 변경을 다시 감지해 송출.
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new()
        relay.pair_claim(created["code"], "phone")
        relay.publish_all_board("https://old.lhr.life")
        relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        relay.store.data["public_url"] = "https://new.lhr.life"
        board.fail = True
        out = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        self.assertEqual(out["failed"], 1)
        self.assertEqual(out["backoff_seconds"], 60)
        self.assertEqual(relay.board_advertise_state["address"],
                         "https://old.lhr.life")
        board.fail = False
        skipped = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        self.assertTrue(skipped["skipped"])  # 백오프 중
        self.assertTrue(skipped["address_changed"])
        relay.board_advertise_state["next_retry_at"] = time.time() - 1
        out = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json")
        self.assertEqual(out["advertised"], 1)
        self.assertEqual(relay.board_advertise_state["address"],
                         "https://new.lhr.life")
        self.assertEqual(relay.board_advertise_state["failures"], 0)

    def test_advertise_dead_address_not_readvertised(self):
        # 2026-12-26 척척이 장애 회귀: 터널이 죽었는데 광고 루프가
        # 옛 주소를 verified로 계속 재송출했다. health가 죽으면
        # 광고를 중단하고, 새 주소가 살아나면 즉시 재송출한다.
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new()
        relay.pair_claim(created["code"], "phone")
        relay.publish_all_board("https://old.lhr.life")
        first = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json",
            health_fn=lambda url: True)
        self.assertEqual(first["verified"], 1)
        cells_before = dict(board.cells)
        # 터널 사망: 주기 도래+강제여도 죽은 주소는 광고하지 않는다.
        pair = relay.store.data["pairs"][created["pair_id"]]
        pair["board_published_at"] -= relay_mod.BOARD_ADVERTISE_INTERVAL + 1
        out = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json",
            health_fn=lambda url: False, force=True)
        self.assertTrue(out["skipped"])
        self.assertEqual(out["error"], "address_unhealthy")
        self.assertEqual(out["advertised"], 0)
        self.assertEqual(board.cells, cells_before)  # 게시판 재송출 없음
        self.assertEqual(relay.board_advertise_state["verified"], 0)
        self.assertEqual(
            relay.board_advertise_state["unhealthy_address"],
            "https://old.lhr.life")
        # 감독자 복구로 새 주소가 생기면 주소 변경 감지로 즉시 송출.
        relay.store.data["public_url"] = "https://new.lhr.life"
        out = relay.advertise_board_once(
            state_file="/nonexistent/relay-state.json",
            health_fn=lambda url: url == "https://new.lhr.life")
        self.assertEqual(out["advertised"], 1)
        self.assertEqual(out["verified"], 1)
        self.assertEqual(relay.board_advertise_state["address"],
                         "https://new.lhr.life")
    def test_advertise_default_never_fetches_public_url(self):
        # 로컬 체크 원칙(2026-12-26): 기본 광고 경로는 공개 주소에
        # 접속하지 않는다(회전마다 승인 카드). 판정은 감독자 상태
        # 파일 증거로만 한다.
        board = FakeBoard()
        relay = self.make_relay(board)
        created = relay.pair_new()
        relay.pair_claim(created["code"], "phone")
        relay.publish_all_board("https://old.lhr.life")
        calls = {"n": 0}

        def counting(url, **kw):
            calls["n"] += 1
            return True

        orig = relay_mod._public_health_ok
        relay_mod._public_health_ok = counting
        self.addCleanup(setattr, relay_mod, "_public_health_ok", orig)
        # 신선한 감독자 기록의 새 주소 채택도 fetch 없이
        with tempfile.TemporaryDirectory() as td:
            state_file = os.path.join(td, "relay-state.json")
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"public_url": "https://new.lhr.life",
                           "ok": True, "updated_at": time.time()}, f)
            out = relay.advertise_board_once(state_file=state_file)
        self.assertTrue(out["adopted_state_url"], out)
        self.assertEqual(out["address"], "https://new.lhr.life")
        self.assertEqual(out["advertised"], 1)
        self.assertEqual(calls["n"], 0)
        # 낡은 기록의 주소는 채택하지 않는다(감독자 사망 가능)
        with tempfile.TemporaryDirectory() as td:
            state_file = os.path.join(td, "relay-state.json")
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"public_url": "https://stale.lhr.life",
                           "ok": True,
                           "updated_at": time.time() - 3600}, f)
            out = relay.advertise_board_once(
                state_file=state_file, force=True)
        self.assertEqual(out["address"], "https://new.lhr.life")
        self.assertEqual(calls["n"], 0)
        # 신선한 기록이 고정 경로 사망을 보고하면 재송출 중단
        with tempfile.TemporaryDirectory() as td:
            state_file = os.path.join(td, "relay-state.json")
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"public_url": "https://new.lhr.life",
                           "ok": False, "updated_at": time.time(),
                           "trouble": {"reason":
                                       "fixed_address_unhealthy"}}, f)
            out = relay.advertise_board_once(
                state_file=state_file, force=True)
        self.assertEqual(out["error"], "address_unhealthy")
        self.assertEqual(calls["n"], 0)



class SecurityTest(unittest.TestCase):
    """랑데부 탈취 수정: identity 증명, v3 비밀 분리, 리다이렉트 금지."""

    def make_relay(self, board=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = os.path.join(tmp.name, "relay_data.json")
        return relay_mod.Relay(data, board_client=board), data

    def claimed_pair(self, relay):
        created = relay.pair_new()
        claimed, err = relay.pair_claim(created["code"], "phone")
        self.assertIsNone(err)
        return created, claimed

    def test_identity_proof_and_errors(self):
        relay, _ = self.make_relay()
        created, claimed = self.claimed_pair(relay)
        nonce = "abcDEF123_-xyz09"  # 16자
        result, err = relay.identity(created["pair_id"], nonce)
        self.assertIsNone(err)
        self.assertTrue(result["ok"])
        self.assertEqual(result["pair_id"], created["pair_id"])
        # 폰 검증 방식: 키 = SHA-256(device_token) 원본
        key = hashlib.sha256(claimed["device_token"].encode()).digest()
        message = "nyangson-identity-v1\n%s\n%s" % (
            created["pair_id"], nonce)
        self.assertEqual(
            result["proof"],
            hmac.new(key, message.encode(), hashlib.sha256).hexdigest())
        # 없는 pair / 미claim pair는 404로 구분 없이
        _, err = relay.identity("0" * 32, nonce)
        self.assertEqual(err[0], 404)
        pending = relay.pair_new()
        _, err = relay.identity(pending["pair_id"], nonce)
        self.assertEqual(err[0], 404)
        # 나쁜 nonce: 짧음/김/허용 밖 문자/None
        for bad in ("short", "a" * 129, "bad nonce with spaces!",
                    "한글nonce12345678", None, ""):
            _, err = relay.identity(created["pair_id"], bad)
            self.assertEqual(err[0], 400, bad)
        # 경계값 128자는 통과
        result, err = relay.identity(created["pair_id"], "a" * 128)
        self.assertIsNone(err)

    def test_identity_http_endpoint(self):
        relay, _ = self.make_relay()
        created, claimed = self.claimed_pair(relay)
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     relay_mod.make_handler(relay))
        base = "http://127.0.0.1:%d" % server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            nonce = "nonce-1234567890"
            status, body = call(
                base, "GET", "/identity?pair_id=%s&nonce=%s"
                % (created["pair_id"], nonce))
            self.assertEqual(status, 200)
            key = hashlib.sha256(claimed["device_token"].encode()).digest()
            message = "nyangson-identity-v1\n%s\n%s" % (
                created["pair_id"], nonce)
            self.assertEqual(
                body["proof"],
                hmac.new(key, message.encode(), hashlib.sha256).hexdigest())
            status, _ = call(base, "GET",
                             "/identity?pair_id=nope&nonce=" + nonce)
            self.assertEqual(status, 404)
            status, _ = call(base, "GET", "/identity?pair_id=%s&nonce=x"
                             % created["pair_id"])
            self.assertEqual(status, 400)
            status, _ = call(base, "GET", "/identity")
            self.assertEqual(status, 400)
        finally:
            server.shutdown()

    def test_claim_hello_secret_delivery_rules(self):
        relay, _ = self.make_relay()
        created, claimed = self.claimed_pair(relay)
        # claim 응답에 32바이트 hex secret 포함, pair_new 응답에는 없음
        self.assertRegex(claimed["rendezvous_secret"], r"^[0-9a-f]{64}$")
        self.assertNotIn("rendezvous_secret", created)
        pair = relay.pair_for_device(claimed["device_token"])
        # want 없으면 hello 응답에 secret 금지
        out = relay.device_hello(pair, {"apk_version": "0.10.16"})
        self.assertNotIn("rendezvous_secret", out)
        out = relay.device_hello(pair, {"want_rendezvous_secret": "yes"})
        self.assertNotIn("rendezvous_secret", out)
        # want=true면 같은 secret 전달
        out = relay.device_hello(pair, {"want_rendezvous_secret": True})
        self.assertEqual(out["rendezvous_secret"],
                         claimed["rendezvous_secret"])

    def test_legacy_pair_hello_migration_then_v3(self):
        # secret 없는 옛 페어링: 비콘 v2/포인터 v1 호환 → hello로 secret
        # 받아 가면 이후 v3.
        board = FakeBoard()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = os.path.join(tmp.name, "relay_data.json")
        device_token = "legacy-device-token"
        pair_id = "a" * 32
        with open(data, "w", encoding="utf-8") as f:
            json.dump({"pairs": {pair_id: {
                "pair_id": pair_id, "code_hash": "x", "code_used": True,
                "code_expires_at": 0, "muse_token_hash": "y",
                "device_token_hash": hashlib.sha256(
                    device_token.encode()).hexdigest(),
                "device": "old-phone", "claimed_at": 1,
                "board_uid": "uid1",
                "rendezvous_url": board.pointer_url("uid1"),
                "rendezvous_seq": 0}}, "tasks": {}, "checkpoints": {}}, f)
        with open(data + ".secrets.json", "w", encoding="utf-8") as f:
            json.dump({pair_id: {"board_refresh_token": "refresh-1"}}, f)
        relay = relay_mod.Relay(data, board_client=board)
        # secret 없으면 v2 비콘 (폰 옛 방식 검증/복호화)
        outcome = relay.publish_board_pointer(
            pair_id, "https://old.lhr.life")
        self.assertTrue(outcome["published"])
        pointer = json.loads(board.cells["uid1"])
        self.assertEqual(pointer["v"], 2)
        self.assertEqual(decrypt_board_pointer(device_token, pointer),
                         "https://old.lhr.life")
        # secret 없으면 v1 평문 포인터
        plain, err = relay.rendezvous_pointer(
            "https://old.lhr.life", pair_id)
        self.assertIsNone(err)
        self.assertEqual(plain["v"], 1)
        key = hashlib.sha256(device_token.encode()).digest()
        message = "nyangson-rendezvous-v1\n%s\n%s\n%d\n%d" % (
            pair_id, plain["relay_url"], plain["seq"], plain["issued_at"])
        self.assertEqual(
            plain["sig"],
            hmac.new(key, message.encode(), hashlib.sha256).hexdigest())
        # hello want=true: secret 생성+전달, 이후 비콘/포인터 v3
        pair = relay.pair_for_device(device_token)
        out = relay.device_hello(pair, {"want_rendezvous_secret": True})
        secret = out["rendezvous_secret"]
        self.assertRegex(secret, r"^[0-9a-f]{64}$")
        outcome = relay.publish_board_pointer(
            pair_id, "https://new.lhr.life")
        self.assertTrue(outcome["published"])
        pointer = json.loads(board.cells["uid1"])
        self.assertEqual(pointer["v"], 3)
        self.assertEqual(decrypt_board_pointer_v3(secret, pointer),
                         "https://new.lhr.life")
        plain, err = relay.rendezvous_pointer(
            "https://new.lhr.life", pair_id)
        self.assertIsNone(err)
        self.assertEqual(plain["v"], 3)

    def test_board_refresh_migrated_out_of_relay_data(self):
        board = FakeBoard()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = os.path.join(tmp.name, "relay_data.json")
        pair_id = "b" * 32
        with open(data, "w", encoding="utf-8") as f:
            json.dump({"pairs": {pair_id: {
                "pair_id": pair_id, "code_hash": "x", "code_used": True,
                "code_expires_at": 0, "muse_token_hash": "y",
                "device_token_hash": hashlib.sha256(b"tok").hexdigest(),
                "device": "old-phone", "claimed_at": 1,
                "board_uid": "uid1", "board_refresh_token": "refresh-1",
                "rendezvous_url": board.pointer_url("uid1"),
                "rendezvous_seq": 0}}, "tasks": {}, "checkpoints": {}}, f)
        relay = relay_mod.Relay(data, board_client=board)
        with open(data, encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn("refresh-1", raw)
        self.assertNotIn("board_refresh_token", raw)
        with open(data + ".bak", encoding="utf-8") as f:
            self.assertNotIn("refresh-1", f.read())  # 백업 사본도 청소
        with open(relay.secrets_path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)[pair_id]["board_refresh_token"],
                             "refresh-1")
        self.assertEqual(
            os.stat(relay.secrets_path).st_mode & 0o777, 0o600)
        # 마이그레이션된 refresh로 실제 송출이 된다
        outcome = relay.publish_board_pointer(
            pair_id, "https://new.lhr.life")
        self.assertTrue(outcome["published"])

    def test_secrets_survive_reload_and_custom_path(self):
        board = FakeBoard()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = os.path.join(tmp.name, "relay_data.json")
        secrets_path = os.path.join(tmp.name, "my-secrets.json")
        relay = relay_mod.Relay(data, board_client=board,
                                secrets_path=secrets_path)
        created, claimed = self.claimed_pair(relay)
        relay.publish_board_pointer(created["pair_id"],
                                    "https://a.lhr.life")
        relay2 = relay_mod.Relay(data, board_client=board,
                                 secrets_path=secrets_path)
        pair = relay2.pair_for_device(claimed["device_token"])
        out = relay2.device_hello(pair, {"want_rendezvous_secret": True})
        self.assertEqual(out["rendezvous_secret"],
                         claimed["rendezvous_secret"])

    def test_health_trouble_hides_hint(self):
        relay, _ = self.make_relay()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = os.path.join(tmp.name, "relay-state.json")
        with open(state, "w", encoding="utf-8") as f:
            json.dump({"ok": False, "public_url": "https://x.lhr.life",
                       "updated_at": 123,
                       "trouble": {"reason": "tunnel_down", "failures": 3,
                                   "since": 100,
                                   "hint_for_muse": "내부 힌트",
                                   "extra": "x"}}, f)
        old = relay_mod.STATE_FILE
        relay_mod.STATE_FILE = state
        try:
            health = relay.health(admin=True)
        finally:
            relay_mod.STATE_FILE = old
        self.assertEqual(health["supervisor"]["trouble"],
                         {"reason": "tunnel_down", "failures": 3,
                          "since": 100})
        self.assertNotIn("hint_for_muse", json.dumps(health))

    def test_no_redirect_board_and_fetch(self):
        hits = []

        class Redirector(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                hits.append(self.path)
                if self.path.startswith("/redir"):
                    self.send_response(302)
                    self.send_header("Location", "/target?auth=leaked")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            do_PUT = do_GET
            do_POST = do_GET

        server = ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
        base = "http://127.0.0.1:%d" % server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        old_candidates = relay_mod._proxy_candidates
        relay_mod._proxy_candidates = lambda *a, **k: [{}]
        old_no_proxy = os.environ.get("no_proxy")
        os.environ["no_proxy"] = "127.0.0.1"
        try:
            client = relay_mod.BoardClient(base_url=base, api_key="k")
            status, _ = client._default_http(
                "PUT", base + "/redir?auth=secret-token", "value")
            self.assertEqual(status, 302)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                relay_mod._fetch_bytes(base + "/redir", 1024, timeout=5)
            self.assertEqual(ctx.exception.code, 302)
        finally:
            relay_mod._proxy_candidates = old_candidates
            if old_no_proxy is None:
                os.environ.pop("no_proxy", None)
            else:
                os.environ["no_proxy"] = old_no_proxy
            server.shutdown()
        # 리다이렉트 대상은 한 번도 맞지 않았다(auth 쿼리 유출 없음)
        self.assertTrue(hits)
        self.assertTrue(all(h.startswith("/redir") for h in hits), hits)


class FileActionTest(unittest.TestCase):
    """파일 탐색기 액션 검증: 경로 탈출/확장자/크기/민감명 (APK와 같은 규칙)."""

    def check(self, action, payload):
        return relay_mod.Relay._danger_check(action, payload)

    def test_allowed(self):
        self.assertIsNone(self.check("file_list", {}))
        self.assertIsNone(self.check("file_list", {"path": "sub/dir"}))
        self.assertIsNone(self.check("file_read", {"path": "kakao_notify.py"}))
        self.assertIsNone(self.check("file_write",
                                     {"path": "a/b.txt", "text": "안녕"}))
        self.assertIsNone(self.check("file_mkdir", {"path": "새폴더"}))
        self.assertIsNone(self.check("file_rename",
                                     {"path": "a.txt", "new_name": "b.md"}))
        self.assertIsNone(self.check("file_delete", {"path": "a.txt"}))
        self.assertIsNone(self.check("file_stat", {"path": "a.txt", "sha256": True}))

    def test_escape_blocked(self):
        for path in ("../secret.txt", "a/../../b.txt", "/etc/passwd",
                     "C:/windows/a.txt", "a\\b.txt", "https://x/a.txt"):
            self.assertEqual(self.check("file_read", {"path": path}),
                             "file_path_escape_blocked", path)
            self.assertEqual(self.check("file_write",
                                        {"path": path, "text": "x"}),
                             "file_path_escape_blocked", path)

    def test_extension_and_sensitive(self):
        self.assertEqual(self.check("file_read", {"path": "photo.jpg"}),
                         "file_extension_not_allowed")
        self.assertEqual(self.check("file_write",
                                    {"path": "run.apk", "text": "x"}),
                         "file_extension_not_allowed")
        for name in ("my_password.txt", "api_token.py", ".env",
                     "공인인증서.txt", "wallet_seed.md"):
            self.assertEqual(self.check("file_read", {"path": name}),
                             "file_sensitive_name_blocked", name)
        self.assertEqual(self.check("file_rename",
                                    {"path": "a.txt", "new_name": "b.exe"}),
                         "file_extension_not_allowed")
        self.assertEqual(self.check("file_rename",
                                    {"path": "a.txt", "new_name": "../b.txt"}),
                         "bad_file_new_name")

    def test_size_and_range(self):
        self.assertEqual(self.check("file_write",
                                    {"path": "a.txt", "text": "x" * 200000}),
                         "file_write_too_large")
        self.assertEqual(self.check("file_read",
                                    {"path": "a.txt", "max_bytes": 999999}),
                         "bad_file_range")
        self.assertEqual(self.check("file_read", {"path": "a/b/c/d/e/f.txt"}),
                         "file_path_too_deep")

    def test_not_in_routines(self):
        for a in ("file_list", "file_read", "file_write", "file_mkdir",
                  "file_rename", "file_delete"):
            self.assertIn(a, relay_mod.ALLOWED_ACTIONS)
            self.assertNotIn(a, relay_mod.ROUTINE_STEP_ACTIONS)


class SettingsActionTest(unittest.TestCase):
    def check(self, action, payload):
        return relay_mod.Relay._danger_check(action, payload)

    def test_allowed(self):
        for a in ("wifi_on", "screen_timeout_set", "auto_rotate_on",
                  "airplane_off", "location_on", "mobile_data_on",
                  "hotspot_on", "settings_status", "screen_off"):
            payload = {"seconds": 120} if a == "screen_timeout_set" else {}
            self.assertIsNone(self.check(a, payload), a)
        self.assertIsNone(self.check("settings_open", {"screen": "wifi"}))

    def test_guards(self):
        self.assertEqual(self.check("screen_timeout_set", {"seconds": 5}),
                         "bad_screen_timeout_seconds")
        for screen in ("security", "lock", "developer", "device_admin"):
            self.assertEqual(self.check("settings_open", {"screen": screen}),
                             "settings_screen_not_allowed", screen)

    def test_routine_exclusions(self):
        for a in ("airplane_on", "mobile_data_off", "hotspot_on",
                  "location_off", "settings_open"):
            self.assertIn(a, relay_mod.ALLOWED_ACTIONS)
            self.assertNotIn(a, relay_mod.ROUTINE_STEP_ACTIONS)
        self.assertIn("screen_timeout_set", relay_mod.ROUTINE_STEP_ACTIONS)
        # screen_off는 취침 루틴용으로 예약 실행 허용, 카탈로그에 실린다
        self.assertIn("screen_off", relay_mod.ROUTINE_STEP_ACTIONS)
        note = relay_mod.CAPABILITIES["system"]["screen_off"]["note"]
        self.assertIn("GLOBAL_ACTION_LOCK_SCREEN", note)
        self.assertIn("마지막 단계", note)


class UnknownActionForwardingTest(unittest.TestCase):
    """새 폰 액션은 릴레이 업데이트 없이 통과한다(screen_off 403 재발 방지)."""

    def check(self, action, payload):
        return relay_mod.Relay._danger_check(action, payload)

    def test_unknown_plain_action_passes(self):
        # 릴레이가 모르는 미래 액션: 이름만 멀쩡하면 폰 검증으로 넘긴다.
        self.assertIsNone(self.check("screen_dim_toggle", {}))
        self.assertIsNone(self.check("future_sensor_read", {"mode": "once"}))
        self.assertTrue(relay_mod.forwardable_action("brand_new_action"))

    def test_unknown_in_batch_and_program_passes(self):
        self.assertIsNone(self.check("batch", {"steps": [
            {"action": "brand_new_action", "payload": {}}]}))
        compiled, err = relay_mod.compile_program(
            {"steps": [{"action": "brand_new_action", "payload": {}}]})
        self.assertIsNone(err)
        self.assertEqual(compiled["steps"][0]["action"], "brand_new_action")

    def test_reserved_and_dangerous_unknown_blocked(self):
        for a in ("shell", "run_shell", "exec_code", "file_shred",
                  "adb_wipe", "routine_evil", "booster_evil",
                  "payment_now", "delete_all", "Bad-Name", ""):
            self.assertIsNotNone(self.check(a, {}), a)
        self.assertIsNotNone(self.check(
            "brand_new_action", {"command": "id"}))
        self.assertIsNotNone(self.check(
            "brand_new_action", {"is_password": True}))
        self.assertIsNotNone(self.check(
            "brand_new_action", {"label": "결제하기"}))
        self.assertIsNotNone(self.check(
            "brand_new_action", {"uri": "file:///etc/passwd"}))

    def test_known_excluded_stays_excluded_in_program(self):
        for a in ("screenshot", "camera_capture", "file_read",
                  "settings_open", "airplane_on"):
            _compiled, err = relay_mod.compile_program(
                {"steps": [{"action": a, "payload": {}}]})
            self.assertIsNotNone(err, a)

    def test_expect_texts_and_branches_compile(self):
        # 눈감고 귀열고(Unix expect): 패턴 목록 + 먼저 감지된 것 분기.
        compiled, err = relay_mod.compile_program({"steps": [
            {"action": "open_app", "payload": {
                "package": "kr.co.azsmart.apartner",
                "expect_texts": ["방문차량"],
                "expect_branches": [
                    {"text": "오늘 그만 보기", "steps": [
                        {"action": "tap", "payload": {
                            "label": "오늘 그만 보기",
                            "expect_texts": ["방문차량"]}}]},
                ]}}]})
        self.assertIsNone(err)
        payload = compiled["steps"][0]["payload"]
        self.assertEqual(payload["expect_mode"], "any")
        self.assertIn("오늘 그만 보기", payload["expect_texts"])
        self.assertEqual(
            payload["expect_branches"][0]["steps"][0]["action"], "tap")
        # XML 문자열 형태도 정규화된다.
        compiled, err = relay_mod.compile_program(
            {"steps": [{"action": "tap", "payload": {
                "label": "예약하기",
                "expect_texts": "완료되었습니다|방문예약내역",
                "expect_mode": "any"}}]})
        self.assertIsNone(err)
        self.assertEqual(compiled["steps"][0]["payload"]["expect_texts"],
                         ["완료되었습니다", "방문예약내역"])
        # 잘못된 모드/분기 거부.
        _c, err = relay_mod.compile_program(
            {"steps": [{"action": "tap", "payload": {
                "label": "x", "expect_mode": "sometimes"}}]})
        self.assertEqual(err, "bad_expect_mode")
        _c, err = relay_mod.compile_program(
            {"steps": [{"action": "tap", "payload": {
                "label": "x", "expect_branches": [
                    {"text": "y", "steps": [
                        {"action": "screenshot", "payload": {}}]}]}}]})
        self.assertIsNotNone(err)
        # 분기 안 위험 라벨도 가드에 걸린다.
        self.assertIsNotNone(self.check("tap", {
            "label": "확인",
            "expect_branches": [{"text": "결제", "steps": [
                {"action": "tap", "payload": {"label": "결제하기"}}]}]}))

    def test_expect_branches_nested_forbidden(self):
        _c, err = relay_mod.compile_program({"steps": [
            {"action": "tap", "payload": {
                "label": "x", "expect_branches": [
                    {"text": "y", "steps": [
                        {"action": "tap", "payload": {
                            "label": "z", "expect_branches": [
                                {"text": "w", "steps": [
                                    {"action": "tap", "payload": {
                                        "label": "w"}}]}]}}]}]}}]})
        self.assertEqual(err, "expect_branches_nested_forbidden")

    def test_resume_fields_position_unified(self):
        # 스크립트 정식 위치: when_*는 단계 최상위(sec()),
        # resume_auto/start_at_step은 program 루트(emit_program).
        # 릴레이가 payload만 봐서 버리던 버그 회귀 방지.
        prog = {"format": "nyangson-program/1", "id": "p1",
                "resume_auto": True, "start_at_step": "form",
                "steps": [
                    {"action": "open_app", "step_id": "open_app",
                     "payload": {"package": "kr.co.azsmart.apartner"}},
                    {"action": "tap", "step_id": "form",
                     "when_package": "kr.co.azsmart.apartner",
                     "when_text": ["입차예정일", "출차예정일"],
                     "payload": {"label": "예약하기"}},
                    {"action": "tap", "step_id": "old",
                     "payload": {"label": "확인",
                                 "when_package": "kr.co.azsmart.apartner",
                                 "when_text": "완료되었습니다"}},
                ]}
        compiled, err = relay_mod.compile_program(prog)
        self.assertIsNone(err)
        self.assertIs(compiled["resume_auto"], True)
        self.assertEqual(compiled["start_at_step"], "form")
        st = compiled["steps"][1]
        self.assertEqual(st["when_package"], "kr.co.azsmart.apartner")
        self.assertEqual(st["when_text"], ["입차예정일", "출차예정일"])
        self.assertEqual(st["payload"]["when_text"],
                         ["입차예정일", "출차예정일"])
        # payload 옛 형태도 fallback으로 정규화된다.
        self.assertEqual(compiled["steps"][2]["payload"]["when_text"],
                         ["완료되었습니다"])
        self.assertEqual(compiled["steps"][2]["when_text"],
                         ["완료되었습니다"])
        # program 루트 값만으로 program_run 검증 통과.
        self.assertIsNone(self.check("program_run", {"program": prog}))
        # 잘못된 루트 값은 거부.
        bad = dict(prog, resume_auto="yes")
        _c, err = relay_mod.compile_program(bad)
        self.assertEqual(err, "bad_resume_auto")
        bad = dict(prog, start_at_step="nope")
        _c, err = relay_mod.compile_program(bad)
        self.assertEqual(err, "bad_start_at_step")
        # XML 속성 형태도 같은 위치로 정규화된다.
        compiled, err = relay_mod.compile_program(
            '<program id="p1" resume_auto="true" start_at_step="form">'
            '<step action="tap" step_id="form" label="예약하기" '
            'when_package="kr.co.azsmart.apartner" '
            'when_text="입차예정일|출차예정일"/></program>')
        self.assertIsNone(err)
        self.assertIs(compiled["resume_auto"], True)
        self.assertEqual(compiled["steps"][0]["payload"]["when_text"],
                         ["입차예정일", "출차예정일"])

    def test_batch_resume_normalize(self):
        # 평평한 원큐 batch 단계 + resume_auto/start_at_step 정규화.
        payload, err = relay_mod.normalize_batch_payload({
            "resume_auto": True, "start_at_step": "search_submit",
            "steps": [
                {"action": "open_app", "package": "com.example.app",
                 "step_id": "open_app"},
                {"action": "tap_text", "text": "검색",
                 "step_id": "search_open",
                 "when_package": "com.example.app",
                 "when_text": ["검색"]},
                {"action": "search", "value": "소면", "target": "검색",
                 "step_id": "search_submit",
                 "when_package": "com.example.app",
                 "when_text": ["검색어 입력"]},
                {"action": "snapshot", "observe": "diff",
                 "step_id": "verify"}]})
        self.assertIsNone(err)
        self.assertIs(payload["resume_auto"], True)
        self.assertEqual(payload["start_at_step"], "search_submit")
        self.assertEqual(payload["steps"][1]["action"], "tap")
        self.assertEqual(payload["steps"][1]["payload"]["label"], "검색")
        self.assertEqual(payload["steps"][2]["payload"]["when_text"],
                         ["검색어 입력"])
        self.assertEqual(payload["steps"][3]["payload"]["mode"], "diff")
        _p, err = relay_mod.normalize_batch_payload(
            {"resume_auto": "yes", "steps": [{"action": "home"}]})
        self.assertEqual(err, "bad_resume_auto")
        _p, err = relay_mod.normalize_batch_payload(
            {"start_at_step": "nope", "steps": [{"action": "home"}]})
        self.assertEqual(err, "bad_start_at_step")

    def test_routine_storage_stays_known_only(self):
        routine = {"id": "r1", "name": "x",
                   "trigger": {"type": "time", "time": "07:00"},
                   "steps": [{"action": "brand_new_action", "payload": {}}]}
        self.assertIsNotNone(self.check("routine_create",
                                        {"routine": routine}))


class PlaceholderUrlTest(unittest.TestCase):
    def test_example_rejected(self):
        self.assertTrue(relay_mod._is_placeholder_url("https://relay.example.com"))
        self.assertFalse(relay_mod.Relay._valid_https_url("https://relay.example.com"))
        self.assertFalse(relay_mod._public_health_ok("https://relay.example.com"))
        self.assertIsNone(relay_mod._clean_public_url("https://relay.example.com"))


class SecurityP0Test(unittest.TestCase):
    """P0: E2E 봉투, revoke/rotate/pairs, 마스킹/보관, 비콘 seq."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = os.path.join(self.tmp.name, "relay_data.json")
        self.relay = relay_mod.Relay(self.data)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), relay_mod.make_handler(self.relay))
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.tmp.cleanup()

    def pair_e2e(self):
        status, created = call(self.base, "POST", "/pair/new",
                               {"relay_url": "https://relay.lhr.life"})
        self.assertEqual(status, 201)
        from urllib.parse import parse_qs, urlparse
        query = parse_qs(urlparse(created["pairing_link"]).query)
        pairing_secret = query["s"][0]
        status, envelope = call(
            self.base, "POST", "/pair/claim",
            {"code": created["code"], "device": "e2e-phone",
             "e2e_claim": 1})
        self.assertEqual(status, 200, envelope)
        self.assertEqual(envelope["e2e"], 1)
        self.assertNotIn("device_token", json.dumps(envelope))
        secret_bytes = hashlib.sha256(
            pairing_secret.encode("utf-8")).digest()
        claimed = relay_mod.e2e_decrypt_envelope(
            envelope["pair_id"], secret_bytes, envelope, "claim")
        self.assertTrue(claimed["device_token"])
        self.assertTrue(claimed["rendezvous_secret"])
        return created, claimed

    def test_chacha20_poly1305_rfc8439_vector(self):
        key = bytes.fromhex(
            "808182838485868788898a8b8c8d8e8f"
            "909192939495969798999a9b9c9d9e9f")
        nonce = bytes.fromhex("070000004041424344454647")
        aad = bytes.fromhex("50515253c0c1c2c3c4c5c6c7")
        plaintext = (b"Ladies and Gentlemen of the class of '99: If I "
                     b"could offer you only one tip for the future, "
                     b"sunscreen would be it.")
        ct = relay_mod.chacha20_poly1305_encrypt(key, nonce, plaintext, aad)
        self.assertTrue(ct.hex().endswith(
            "1ae10b594f09e26a7e902ecbd0600691"))
        self.assertEqual(
            relay_mod.chacha20_poly1305_decrypt(key, nonce, ct, aad),
            plaintext)
        forged = ct[:-1] + bytes([ct[-1] ^ 1])
        with self.assertRaises(ValueError):
            relay_mod.chacha20_poly1305_decrypt(key, nonce, forged, aad)

    def test_e2e_task_result_hello_round_trip_and_forgery(self):
        created, claimed = self.pair_e2e()
        muse, device = created["muse_token"], claimed["device_token"]
        secret = bytes.fromhex(claimed["rendezvous_secret"])
        pair_id = claimed["pair_id"]
        status, task = call(self.base, "POST", "/tasks",
                            {"action": "snapshot"}, token=muse)
        self.assertEqual(status, 201)
        status, envelope = call(self.base, "GET", "/tasks/next?timeout=2",
                                token=device,
                                headers={"X-Nyangson-E2E": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(envelope["e2e"], 1)
        got = relay_mod.e2e_decrypt_envelope(pair_id, secret, envelope,
                                             "task")
        self.assertEqual(got["id"], task["id"])
        card = "1234-5678-9012-3456"
        result_body = {"ok": True,
                       "result": {"snapshot": "card " + card}}
        envelope = relay_mod.e2e_encrypt_envelope(
            pair_id, secret, result_body, "result")
        status, resp = call(
            self.base, "POST", "/tasks/%s/result" % task["id"],
            envelope, token=device, headers={"X-Nyangson-E2E": "1"})
        self.assertEqual(status, 200, resp)
        resp_obj = relay_mod.e2e_decrypt_envelope(pair_id, secret, resp,
                                                  "result")
        self.assertEqual(resp_obj["status"], "done")
        # 저장 전 마스킹: Muse가 읽는 결과에 카드 원본이 없다.
        status, done = call(self.base, "GET", "/tasks/" + task["id"],
                            token=muse)
        self.assertNotIn(card, json.dumps(done))
        self.assertIn("************3456", json.dumps(done))
        # hello 봉투 왕복
        hello_env = relay_mod.e2e_encrypt_envelope(
            pair_id, secret, {"apk_version": "0.10.24"}, "hello")
        status, resp = call(self.base, "POST", "/hello", hello_env,
                            token=device, headers={"X-Nyangson-E2E": "1"})
        self.assertEqual(status, 200, resp)
        hello = relay_mod.e2e_decrypt_envelope(pair_id, secret, resp,
                                               "hello")
        self.assertTrue(hello["ok"])
        # 위조 봉투는 400, 평문 폴백 없음
        status, task2 = call(self.base, "POST", "/tasks",
                             {"action": "snapshot"}, token=muse)
        call(self.base, "GET", "/tasks/next?timeout=2", token=device)
        forged = relay_mod.e2e_encrypt_envelope(
            pair_id, secret, {"ok": True, "result": {}}, "result")
        raw = bytearray(base64.b64decode(forged["ct"]))
        raw[0] ^= 1
        forged["ct"] = base64.b64encode(bytes(raw)).decode()
        status, body = call(
            self.base, "POST", "/tasks/%s/result" % task2["id"],
            forged, token=device, headers={"X-Nyangson-E2E": "1"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "e2e_decrypt_failed")
        # E2E 헤더인데 평문 결과도 거부
        status, body = call(
            self.base, "POST", "/tasks/%s/result" % task2["id"],
            {"ok": True, "result": {}}, token=device,
            headers={"X-Nyangson-E2E": "1"})
        self.assertEqual(status, 400)

    def test_rotate_and_revoke_and_pairs(self):
        created, claimed = self.pair_e2e()
        device = claimed["device_token"]
        secret = bytes.fromhex(claimed["rendezvous_secret"])
        status, envelope = call(self.base, "POST", "/pair/rotate", {},
                                token=device,
                                headers={"X-Nyangson-E2E": "1"})
        self.assertEqual(status, 200, envelope)
        rotated = relay_mod.e2e_decrypt_envelope(
            claimed["pair_id"], secret, envelope, "hello")
        self.assertNotEqual(rotated["device_token"], device)
        self.assertNotEqual(rotated["rendezvous_secret"],
                            claimed["rendezvous_secret"])
        # 옛 토큰 즉시 무효, 새 토큰 유효
        status, _ = call(self.base, "POST", "/hello", {}, token=device)
        self.assertEqual(status, 401)
        status, _ = call(self.base, "POST", "/hello", {},
                         token=rotated["device_token"])
        self.assertEqual(status, 200)
        # 관리자 목록 (루프백, 관리자 토큰 미설정 릴레이)
        status, listing = call(self.base, "GET", "/pairs")
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["pairs"]), 1)
        entry = listing["pairs"][0]
        self.assertEqual(entry["pair_id"], claimed["pair_id"])
        self.assertTrue(entry["online"])
        self.assertIsNotNone(listing["last_pair_created_at"])
        self.assertIsNotNone(listing["last_pair_claimed_at"])
        # 기기 토큰으로 자기 페어링 폐기
        status, body = call(self.base, "POST", "/pair/revoke", {},
                            token=rotated["device_token"])
        self.assertEqual(status, 200, body)
        status, _ = call(self.base, "POST", "/hello", {},
                         token=rotated["device_token"])
        self.assertEqual(status, 401)
        status, listing = call(self.base, "GET", "/pairs")
        self.assertEqual(listing["pairs"], [])

    def test_pairs_cleanup_and_admin_revoke(self):
        created, claimed = self.pair_e2e()
        with self.relay.store.lock:
            pair = self.relay.store.data["pairs"][claimed["pair_id"]]
            pair["last_seen_at"] = time.time() - 91 * 86400
            self.relay.store.save_locked()
        # 만료 미claim도 함께 정리
        self.relay.pair_new()
        with self.relay.store.lock:
            for pair in self.relay.store.data["pairs"].values():
                if not pair.get("device_token_hash"):
                    pair["code_expires_at"] = time.time() - 1
            self.relay.store.save_locked()
        status, body = call(self.base, "POST", "/pairs/cleanup", {})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["deleted"], 2)
        # 관리자 revoke by pair_id
        created2, claimed2 = self.pair_e2e()
        status, body = call(self.base, "POST", "/pair/revoke",
                            {"pair_id": claimed2["pair_id"]})
        self.assertEqual(status, 200, body)
        self.assertIsNone(self.relay.pair_for_device(
            claimed2["device_token"]))

    def test_masking_and_retention_cleanup(self):
        rrn = "900101-" + "1" + "234567"
        masked = relay_mod.mask_sensitive(
            {"text": "rrn " + rrn + " card 1234567890123456 "
                     "phone 010-1234-5678",
             "nested": ["1234 5678 9012 345"]})
        self.assertNotIn(rrn, json.dumps(masked))
        self.assertIn("900101-*******", masked["text"])
        self.assertIn("************3456", masked["text"])
        self.assertIn("010-1234-5678", masked["text"])  # 11자리는 유지
        self.assertEqual(masked["nested"], ["***********2345"])
        created, claimed = self.pair_e2e()
        pair = self.relay.pair_for_muse(created["muse_token"])
        task, err = self.relay.task_create(pair, {"action": "snapshot"})
        self.assertIsNone(err)
        device_pair = self.relay.pair_for_device(claimed["device_token"])
        self.relay.task_next(device_pair, 0)
        self.relay.task_result(device_pair, task["id"],
                               {"ok": True, "result": {"x": "y"}})
        cp = self.relay.checkpoint_create(
            device_pair, {"question": "q", "snapshot": {"t": "screen"}})
        now = time.time()
        with self.relay.store.lock:
            old = self.relay.store.data["tasks"][task["id"]]
            old["completed_at"] = now - 8 * 86400
            self.relay.store.data["checkpoints"][cp["id"]][
                "created_at"] = now - 2 * 86400
            self.relay.store.save_locked()
        out = self.relay.cleanup_once(now=now)
        self.assertEqual(out["deleted_tasks"], 1)
        self.assertEqual(out["deleted_checkpoints"], 1)
        self.assertNotIn(task["id"], self.relay.store.data["tasks"])

    def test_beacon_seq_monotonic_across_reload(self):
        created, claimed = self.pair_e2e()
        pointer, err = self.relay.rendezvous_pointer(
            "https://relay.lhr.life", claimed["pair_id"])
        self.assertIsNone(err)
        first = pointer["seq"]
        self.assertGreaterEqual(first, int(time.time() * 1000) - 5000)
        # 릴레이 재시작(같은 데이터 파일) 후에도 seq 단조 증가
        relay2 = relay_mod.Relay(self.data)
        pointer2, err = relay2.rendezvous_pointer(
            "https://relay2.lhr.life", claimed["pair_id"])
        self.assertIsNone(err)
        self.assertGreater(pointer2["seq"], first)
        # 상태 파일이 초기화돼도 시간 하한으로 옛 seq보다 크다
        pair = {"rendezvous_seq": 0}
        self.assertGreater(relay_mod.Relay._next_seq(pair), first - 5000)

    def test_manifest_fetch_gzip_and_retry(self):
        # 척척이 실측: 업데이트 확인 JSONDecodeError / manifest_fetch_failed.
        # gzip 본문과 HTML 오류 페이지가 섞여도 재시도로 읽어야 한다.
        import gzip as gzip_mod
        good = gzip_mod.compress(json.dumps({"relay_version": "9.9.9"}).encode())
        calls = []

        def flaky(url, max_bytes):
            calls.append(url)
            return b"<html>proxy error</html>" if len(calls) == 1 else good

        out = relay_mod._fetch_manifest_json(
            flaky, "https://example.invalid/MANIFEST.json")
        self.assertEqual(out["relay_version"], "9.9.9")
        self.assertEqual(len(calls), 2)
        self.assertIn("nyangson_retry=1", calls[1])

    def test_manifest_truncated_falls_back_to_raw_mirror(self):
        # 척척이 재실측: char 7322(signed_payload_b64 시작)에서 잘린
        # 본문이 반복되면 raw 미러로 폴백해야 한다.
        good = json.dumps({"relay_version": "9.9.9"}).encode()
        truncated = b'{"signed_payload_b64": "eyJ' + b"A" * 8000
        calls = []

        def truncating(url, max_bytes):
            calls.append(url)
            return good if "raw.githubusercontent.com" in url else truncated

        out = relay_mod._fetch_manifest_json(
            truncating,
            "https://forsys02.github.io/jarvis-phone/MANIFEST.json")
        self.assertEqual(out["relay_version"], "9.9.9")
        self.assertIn("raw.githubusercontent.com", calls[-1])

    def test_shell_allowlist_matches_relay(self):
        # 껍데기 하단 버튼(quick_*)이 껍데기 허용목록에 없어 죽던 문제.
        shell = os.path.join(os.path.dirname(__file__), "..", "docs",
                             "control-shell-backend-reference.ts")
        with open(shell, encoding="utf-8") as f:
            text = f.read()
        for action in relay_mod.CONTROL_ACTIONS:
            self.assertIn('"%s"' % action, text, action)


if __name__ == "__main__":
    unittest.main(verbosity=2)
