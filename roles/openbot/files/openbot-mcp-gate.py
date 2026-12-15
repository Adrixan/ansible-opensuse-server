#!/usr/bin/python3 -I
"""Path-filtering gate between the OpenBot container and mcp-shared.

mcp-shared serves every shared MCP server on 127.0.0.1:8790 at /servers/<name>/mcp, including
servers that hold personal or credential-backed data. The container must only reach the servers in
the allow list, so this gate listens on the OpenBot bridge gateway and forwards only
/servers/<allowed>/mcp (streamable HTTP: POST, GET for the event stream, DELETE, OPTIONS) to the
upstream. Everything else gets 403. Response bodies are streamed chunk by chunk, so server-sent
events pass through unbuffered.

Usage: openbot-mcp-gate.py --listen 172.31.250.1:8790 --upstream 127.0.0.1:8790 --allow a,b,c
"""

from __future__ import annotations

import argparse
import http.client
import re
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

IP_FREEBIND = 15  # Linux: bind before the Docker bridge has its address
MAX_BODY = 8 * 1024 * 1024
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def parse_hostport(value: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise argparse.ArgumentTypeError(f"expected HOST:PORT, got {value!r}")
    return host, int(port)


def parse_allow(value: str) -> frozenset[str]:
    names = frozenset(n.strip() for n in value.split(",") if n.strip())
    bad = sorted(n for n in names if not NAME.match(n))
    if bad:
        raise argparse.ArgumentTypeError(f"invalid server names: {', '.join(bad)}")
    return names


class Gate(BaseHTTPRequestHandler):
    allow: ClassVar[frozenset[str]] = frozenset()
    upstream: ClassVar[tuple[str, int]] = ("127.0.0.1", 8790)
    protocol_version = "HTTP/1.1"
    server_version = "openbot-mcp-gate"
    sys_version = ""

    def log_message(self, format: str, *args: object) -> None:
        sys.stderr.write(f"{self.address_string()} {format % args}\n")

    def allowed(self) -> bool:
        path = self.path.split("?", 1)[0]
        match = re.fullmatch(r"/servers/([^/]+)/mcp/?", path)
        return bool(match and match.group(1) in self.allow)

    def refuse(self, code: int, text: str) -> None:
        body = (text + "\n").encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def forward(self) -> None:
        if not self.allowed():
            self.refuse(403, "not allowed by openbot-mcp-gate")
            return
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            self.refuse(411, "chunked request bodies are not supported")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.refuse(400, "bad Content-Length")
            return
        if length < 0 or length > MAX_BODY:
            self.refuse(413, "request body too large")
            return
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        headers["Host"] = f"{self.upstream[0]}:{self.upstream[1]}"
        conn = http.client.HTTPConnection(*self.upstream, timeout=600)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
        except OSError as exc:
            conn.close()
            self.refuse(502, f"upstream unavailable: {exc.__class__.__name__}")
            return
        try:
            self.send_response(resp.status, resp.reason)
            for key, value in resp.getheaders():
                if key.lower() not in HOP_BY_HOP:
                    self.send_header(key, value)
            no_body = (
                self.command == "HEAD"
                or resp.status in (204, 304)
                or 100 <= resp.status < 200
            )
            if no_body:
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        finally:
            conn.close()

    do_GET = do_POST = do_DELETE = do_OPTIONS = forward

    def do_HEAD(self) -> None:
        self.refuse(405, "method not allowed")

    do_PUT = do_PATCH = do_HEAD


class FreebindServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.SOL_IP, IP_FREEBIND, 1)
        super().server_bind()


def make_server(
    listen: tuple[str, int], upstream: tuple[str, int], allow: frozenset[str]
) -> FreebindServer:
    handler = type("ConfiguredGate", (Gate,), {"allow": allow, "upstream": upstream})
    return FreebindServer(listen, handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--listen", type=parse_hostport, required=True)
    parser.add_argument("--upstream", type=parse_hostport, default=("127.0.0.1", 8790))
    parser.add_argument("--allow", type=parse_allow, required=True)
    args = parser.parse_args(argv)
    server = make_server(args.listen, args.upstream, args.allow)
    sys.stderr.write(
        f"openbot-mcp-gate on {args.listen[0]}:{args.listen[1]}: {', '.join(sorted(args.allow))}\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
