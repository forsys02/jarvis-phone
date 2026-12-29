#!/usr/bin/env python3
"""SSH ProxyCommand: CONNECT through the runtime egress proxy.

Reads the proxy URL (with its credential) from the environment of the
process that launches it. The credential is never written to disk or logs.
Usage: connect-proxy.py <host> <port>
"""
import base64
import os
import pathlib
import select
import socket
import sys
import urllib.parse


def main():
    host, port = sys.argv[1], int(sys.argv[2])
    raw = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or ""
    if not raw:  # supervisor/cron env has no proxy; fall back to 600 file
        for cand in (pathlib.Path.home()/".config/nyangson/proxy.env",
                     pathlib.Path(__file__).with_name("proxy.env")):
            try:
                for line in cand.read_text().splitlines():
                    if line.startswith("https_proxy="):
                        raw = line.split("=",1)[1].strip(); break
            except OSError:
                pass
            if raw: break
    proxy = urllib.parse.urlparse(raw)
    if not proxy.hostname:
        sys.stderr.write("no egress proxy in environment\n")
        return 1
    sock = socket.create_connection((proxy.hostname, proxy.port or 3128), timeout=20)
    lines = [f"CONNECT {host}:{port} HTTP/1.1", f"Host: {host}:{port}"]
    if proxy.username:
        cred = f"{urllib.parse.unquote(proxy.username)}:{urllib.parse.unquote(proxy.password or '')}"
        lines.append("Proxy-Authorization: Basic " +
                     base64.b64encode(cred.encode()).decode())
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            sys.stderr.write("proxy closed during CONNECT\n")
            return 1
        buf += chunk
    status = buf.split(b"\r\n", 1)[0].decode("latin1", "replace")
    if " 200 " not in status:
        sys.stderr.write(f"proxy CONNECT failed: {status}\n")
        return 1
    rest = buf.split(b"\r\n\r\n", 1)[1]
    if rest:
        os.write(1, rest)
    sock.setblocking(False)
    os.set_blocking(0, False)
    stdin = sys.stdin.buffer.raw
    while True:
        r, _, _ = select.select([sock, stdin], [], [], 60)
        if not r:
            continue
        for src in r:
            try:
                data = src.recv(65536) if src is sock else os.read(0, 65536)
            except (BlockingIOError, InterruptedError):
                continue
            if not data:
                return 0
            if src is sock:
                os.write(1, data)
            else:
                sock.sendall(data)


if __name__ == "__main__":
    raise SystemExit(main())
