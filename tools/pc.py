#!/usr/bin/env python3
"""냥손PC 도우미 (척척이 전용, VM 로컬).

관제판 [PC 토큰 등록]으로 저장된 ~/.config/nyangson/pc-token.json(600)의
토큰을 파일에서만 읽어 테일넷 프록시(egress 프록시 호스트:3130)로
PC JSON-RPC를 호출한다. 토큰 원문은 출력·로그에 남기지 않는다.

사용법:
  pc.py status
  pc.py list
  pc.py call <tool> [json-arguments]
  pc.py screenshot <저장경로.png>
"""
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request

TOKEN_FILE = os.path.expanduser("~/.config/nyangson/pc-token.json")
PROXY_FILE = os.path.expanduser("~/.config/nyangson/proxy.env")


def load_cfg():
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    if not cfg.get("token"):
        print(json.dumps({"ok": False,
                          "error": "pc_token_not_registered",
                          "message": "관제판 냥손PC 카드에서 토큰을 먼저 등록해주세요."},
                         ensure_ascii=False))
        sys.exit(2)
    return cfg


def tailnet_proxy():
    proxies = {}
    try:
        for line in open(PROXY_FILE, encoding="utf-8"):
            if "=" in line:
                k, v = line.strip().split("=", 1)
                if k.strip().lower() in ("https_proxy", "http_proxy",
                                         "all_proxy"):
                    proxies[k.strip().lower()] = v.strip().strip("\"'")
    except OSError:
        pass
    for key in ("https_proxy", "http_proxy", "all_proxy"):
        url = proxies.get(key) or os.environ.get(key.upper())
        if url:
            return re.sub(r":\d+$", ":3130", url.rstrip("/"))
    return None


def rpc(cfg, method, params, timeout=30):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params}).encode("utf-8")
    req = urllib.request.Request(
        "http://%s:%d/" % (cfg["pc_host"], int(cfg["pc_port"])),
        data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + cfg["token"]})
    proxy = tailnet_proxy()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy} if proxy else {}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read(16_000_000)
                                            .decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, OSError, ValueError):
        return 0, None


def tool_result(rpc_result):
    try:
        result = rpc_result["result"]
        text = result["content"][0]["text"]
        if result.get("isError"):
            return {"ok": False, "error": text}
        value = json.loads(text)
        return {"ok": True, "result": value}
    except (KeyError, IndexError, TypeError, ValueError):
        return {"ok": False, "error": "pc_bad_response"}


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cfg = load_cfg()
    cmd = argv[1]
    if cmd == "status":
        status, result = rpc(cfg, "tools/call",
                             {"name": "get_status", "arguments": {}})
        out = tool_result(result) if status == 200 else {
            "ok": False, "error": {401: "pc_unauthorized",
                                   403: "pc_origin_forbidden"}.get(
                                       status, "pc_unreachable"),
            "pc_status": status}
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out.get("ok") else 1
    if cmd == "list":
        status, result = rpc(cfg, "tools/list", {})
        if status != 200:
            print(json.dumps({"ok": False, "pc_status": status}))
            return 1
        names = [t["name"] for t in result["result"]["tools"]]
        print(json.dumps({"ok": True, "tools": names},
                         ensure_ascii=False))
        return 0
    if cmd == "call" and len(argv) >= 3:
        args = json.loads(argv[3]) if len(argv) > 3 else {}
        status, result = rpc(cfg, "tools/call",
                             {"name": argv[2], "arguments": args},
                             timeout=60)
        out = tool_result(result) if status == 200 else {
            "ok": False, "error": {401: "pc_unauthorized",
                                   403: "pc_origin_forbidden"}.get(
                                       status, "pc_unreachable"),
            "pc_status": status}
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out.get("ok") else 1
    if cmd == "screenshot" and len(argv) >= 3:
        status, result = rpc(cfg, "tools/call",
                             {"name": "screenshot", "arguments": {}},
                             timeout=60)
        out = tool_result(result) if status == 200 else {
            "ok": False, "pc_status": status}
        if not out.get("ok"):
            print(json.dumps(out, ensure_ascii=False))
            return 1
        data = base64.b64decode(out["result"]["png_base64"])
        with open(argv[2], "wb") as f:
            f.write(data)
        print(json.dumps({"ok": True, "path": argv[2],
                          "bytes": len(data)}, ensure_ascii=False))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
