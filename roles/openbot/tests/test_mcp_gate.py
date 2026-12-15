"""Tests for openbot-mcp-gate: python3 -I roles/openbot/tests/test_mcp_gate.py"""

from __future__ import annotations

import http.client
import importlib.util
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

GATE = Path(__file__).resolve().parent.parent / "files" / "openbot-mcp-gate.py"
spec = importlib.util.spec_from_file_location("gate", GATE)
assert spec and spec.loader
gate = importlib.util.module_from_spec(spec)
sys.modules["gate"] = gate
spec.loader.exec_module(gate)


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: ClassVar[list[tuple[str, str, bytes, str]]] = []

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Upstream.seen.append(
            ("POST", self.path, body, self.headers.get("Mcp-Session-Id", ""))
        )
        out = b'{"jsonrpc":"2.0","id":1,"result":{}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", "abc")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self) -> None:
        Upstream.seen.append(("GET", self.path, b"", ""))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for i in range(3):
            self.wfile.write(f"data: {i}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.05)
        self.close_connection = True

    def do_DELETE(self) -> None:
        Upstream.seen.append(("DELETE", self.path, b"", ""))
        self.send_response(204)
        self.end_headers()


def serve(server: ThreadingHTTPServer) -> None:
    threading.Thread(target=server.serve_forever, daemon=True).start()


class GateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        serve(cls.up)
        cls.gw = gate.make_server(
            ("127.0.0.1", 0), cls.up.server_address[:2], frozenset({"fetch", "memory"})
        )
        serve(cls.gw)
        cls.port = cls.gw.server_address[1]

    @classmethod
    def tearDownClass(cls) -> None:
        for srv in (cls.gw, cls.up):
            srv.shutdown()
            srv.server_close()

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def test_allowed_post_is_forwarded_with_headers(self) -> None:
        resp, data = self.request(
            "POST", "/servers/fetch/mcp", b'{"a":1}', {"Mcp-Session-Id": "s1"}
        )
        self.assertEqual(resp.status, 200)
        self.assertEqual(data, b'{"jsonrpc":"2.0","id":1,"result":{}}')
        self.assertEqual(resp.getheader("Mcp-Session-Id"), "abc")
        self.assertIn(("POST", "/servers/fetch/mcp", b'{"a":1}', "s1"), Upstream.seen)

    def test_event_stream_passes(self) -> None:
        resp, data = self.request("GET", "/servers/memory/mcp/")
        self.assertEqual(resp.status, 200)
        self.assertEqual(data, b"data: 0\n\ndata: 1\n\ndata: 2\n\n")

    def test_delete_without_body(self) -> None:
        resp, data = self.request("DELETE", "/servers/fetch/mcp")
        self.assertEqual(resp.status, 204)
        self.assertEqual(data, b"")

    def test_refused_paths(self) -> None:
        for path in (
            "/servers/ptsd/mcp",
            "/servers/file-accountant/mcp",
            "/servers/fetch/other",
            "/servers/fetch/mcp/../../ptsd/mcp",
            "/servers/fetch",
            "/",
            "/servers/memory%2F..%2Fptsd/mcp",
        ):
            with self.subTest(path=path):
                resp, _ = self.request("POST", path, b"{}")
                self.assertEqual(resp.status, 403)

    def test_refused_methods(self) -> None:
        for method in ("PUT", "PATCH", "HEAD"):
            with self.subTest(method=method):
                resp, _ = self.request(method, "/servers/fetch/mcp")
                self.assertEqual(resp.status, 405)

    def test_oversized_body(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest("POST", "/servers/fetch/mcp")
        conn.putheader("Content-Length", str(gate.MAX_BODY + 1))
        conn.endheaders()
        resp = conn.getresponse()
        self.assertEqual(resp.status, 413)
        conn.close()

    def test_query_string_kept(self) -> None:
        resp, _ = self.request("POST", "/servers/fetch/mcp?x=1", b"{}")
        self.assertEqual(resp.status, 200)
        self.assertIn(("POST", "/servers/fetch/mcp?x=1", b"{}", ""), Upstream.seen)

    def test_bad_allow_names(self) -> None:
        with self.assertRaises(gate.argparse.ArgumentTypeError):
            gate.parse_allow("fetch,../x")

    def test_upstream_down(self) -> None:
        down = gate.make_server(
            ("127.0.0.1", 0), ("127.0.0.1", 1), frozenset({"fetch"})
        )
        serve(down)
        conn = http.client.HTTPConnection(
            "127.0.0.1", down.server_address[1], timeout=5
        )
        conn.request("POST", "/servers/fetch/mcp", body=b"{}")
        self.assertEqual(conn.getresponse().status, 502)
        conn.close()
        down.shutdown()
        down.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
