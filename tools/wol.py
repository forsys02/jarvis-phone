#!/usr/bin/env python3
"""냥손 WOL 도우미 (척척이 전용, VM 로컬).

목표: 절전 해제는 PC에 직접 닿을 수 없어 한 다리 거친다.
  척척이(VM) -> 릴레이 -> PC와 같은 LAN의 폰(wol_wake)
  -> UDP 브로드캐스트 매직 패킷 -> PC health 복귀로 부팅 확인.
패킷 송신만으로 성공이라 하지 않는다. wake는 기본으로 PC가 다시
응답하는지 확인(--verify 초)하고, 이미 깨어 있었으면 그 사실을
그대로 보고한다. MAC은 wol-targets.json(600)에만 두고 출력하지 않는다.

사용: wol.py set <이름> <MAC> [브로드캐스트]
      wol.py wake <이름> [--verify 초]   (기본 90, 0이면 송신만)
      wol.py list
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import uuid

CFG = os.path.expanduser("~/.config/nyangson/wol-targets.json")
PAIR = os.path.expanduser("~/jarvis-phone-relay/pair.json")
PC_PY = os.path.expanduser("~/.config/nyangson/pc.py")
MAC_RE = re.compile(r"(?i)^(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}$|^[0-9a-f]{12}$")
BCAST_RE = re.compile(r"^(?:\d{1,3}\.){3}255$")


def load():
    try:
        with open(CFG) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save(d):
    fd = os.open(CFG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.chmod(CFG, 0o600)


def norm_mac(m):
    if not MAC_RE.match((m or "").strip()):
        raise SystemExit("bad_mac")
    h = re.sub(r"[^0-9A-Fa-f]", "", m)
    if int(h[:2], 16) & 1:
        raise SystemExit("bad_mac_not_unicast")
    return ":".join(h[i:i + 2] for i in range(0, 12, 2)).upper()


def norm_broadcast(b):
    b = (b or "").strip()
    if b and not BCAST_RE.match(b):
        raise SystemExit("bad_broadcast")
    return b


def pc_awake():
    """PC가 지금 응답하면 (True, version), 아니면 (False, error)."""
    try:
        out = subprocess.run([sys.executable, PC_PY, "status"],
                             capture_output=True, text=True, timeout=20)
        r = json.loads(out.stdout or "{}")
    except Exception as e:  # noqa: BLE001 - 값으로 보고한다
        return False, type(e).__name__
    if r.get("ok"):
        return True, (r.get("result") or {}).get("version")
    return False, r.get("error") or "pc_unreachable"


def send_packet(t):
    pair = json.load(open(PAIR))
    body = {"action": "batch", "target_package": "com.binu.nyangson",
            "payload": {"steps": [{"action": "wol_wake", "payload": {
                "mac": t["mac"], "broadcast": t.get("broadcast", ""),
                "port": t.get("port", 9), "count": 3}}],
                "observe": "none"},
            "idempotency_key": uuid.uuid4().hex, "ttl_seconds": 120}
    hdr = {"Authorization": "Bearer " + pair["muse_token"],
           "Content-Type": "application/json"}
    req = urllib.request.Request("http://127.0.0.1:8787/tasks",
                                 data=json.dumps(body).encode(),
                                 method="POST", headers=hdr)
    tid = json.load(urllib.request.urlopen(req, timeout=10))["id"]
    for _ in range(15):
        req = urllib.request.Request(
            f"http://127.0.0.1:8787/tasks/{tid}?timeout=10", headers=hdr)
        r = json.load(urllib.request.urlopen(req, timeout=15))
        if r.get("status") in ("done", "completed", "failed", "expired"):
            res = r.get("result") or {}
            steps = res.get("steps") or []
            err = r.get("error") or res.get("error")
            if not err and steps:
                err = steps[-1].get("error")
            return r["status"], steps[-1] if steps else None, err
    return "timeout", None, None


def wake(name, verify_s=90):
    t = load().get(name)
    if not t:
        raise SystemExit("unknown_target:" + name)
    started = time.time()
    was_awake, pre = pc_awake()
    status, step, error = send_packet(t)
    sent_ok = status in ("done", "completed") and bool(
        step and step.get("ok") is not False and not step.get("error"))
    result = {"target": name, "status": status, "step": step,
              "error": error, "packet_sent": sent_ok,
              "pc_was_awake": was_awake, "boot_verified": False}
    if not sent_ok:
        print(json.dumps(result, ensure_ascii=False))
        return 1
    if verify_s <= 0:
        result["note"] = "packet_sent_only_pc_boot_not_verified"
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if was_awake:
        result["note"] = "pc_already_awake_boot_not_proven"
        result["pc_version"] = pre
        print(json.dumps(result, ensure_ascii=False))
        return 0
    deadline = started + verify_s
    while time.time() < deadline:
        awake, version = pc_awake()
        if awake:
            result["boot_verified"] = True
            result["pc_version"] = version
            result["wake_ms"] = int((time.time() - started) * 1000)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        time.sleep(3)
    result["error"] = "pc_not_back_within_verify"
    result["verify_s"] = verify_s
    print(json.dumps(result, ensure_ascii=False))
    return 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "set":
        d = load()
        d[sys.argv[2]] = {"mac": norm_mac(sys.argv[3]),
                          "broadcast": norm_broadcast(
                              sys.argv[4] if len(sys.argv) > 4 else ""),
                          "port": 9}
        save(d)
        print("saved:" + sys.argv[2])
    elif cmd == "wake":
        verify = 90
        if "--verify" in sys.argv:
            verify = int(sys.argv[sys.argv.index("--verify") + 1])
        sys.exit(wake(sys.argv[2], verify))
    else:
        print(json.dumps(sorted(load().keys())))
