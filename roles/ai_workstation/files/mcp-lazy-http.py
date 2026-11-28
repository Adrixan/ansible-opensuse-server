#!/usr/bin/env python3
"""mcp-lazy-http: a stdio MCP server for mcp-shared that starts an HTTP MCP backend only when it is needed.

Consolidation C9 (Peter, 2026-11-28): docs-mcp-server and Phở used to run as always-on services (about
418 MB) although agent sessions call them a few times a month. Every harness session connects at start
and lists the tools, so plain socket activation would keep them up. This shim answers `initialize` and the
list requests from a cache of the backend's last answers, starts the backend (a loopback HTTP MCP server)
on the first other request, forwards requests over streamable HTTP and stops the backend again after
`--idle-min` minutes without requests. Without a cache, the first list request starts the backend and
fills it. `--busy-tool` names a tool whose result, matched by `--busy-regex`, means the backend is still
working (a docs indexing job), so the idle stop waits.

Usage: mcp-lazy-http.py --name N --url http://127.0.0.1:PORT/mcp --cache FILE [--cwd DIR] [--env K=V ...]
                        [--idle-min 30] [--start-timeout 120] [--busy-tool T --busy-regex R] -- CMD ...
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

LIST_METHODS = ("tools/list", "prompts/list", "resources/list", "resources/templates/list")
CALL_TIMEOUT = 900  # seconds for one forwarded request
log = logging.getLogger("mcp-lazy-http")


class Backend:
    """The HTTP MCP backend process and its session."""

    def __init__(self, args: argparse.Namespace, notify) -> None:
        self.args = args
        self.notify = notify
        self.proc: subprocess.Popen | None = None
        self.session: str | None = None
        self.lock = threading.Lock()
        self.inflight = 0
        self.last_used = time.monotonic()
        self.init_params: dict[str, Any] = {}

    def _post(self, body: dict, timeout: float) -> dict | None:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(self.args.url, data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            self.session = resp.headers.get("Mcp-Session-Id") or self.session
            raw = resp.read().decode()
        if not raw.strip():
            return None
        if raw.lstrip().startswith(("{", "[")):
            return json.loads(raw)
        answer = None
        for line in raw.splitlines():
            if not line.startswith("data:"):
                continue
            msg = json.loads(line[5:])
            if "id" in msg and ("result" in msg or "error" in msg):
                answer = msg
            elif "method" in msg:
                self.notify(msg)  # progress and log notifications reach the client
        return answer

    def _start(self) -> None:
        log.info("starting backend: %s", " ".join(self.args.cmd))
        env = {**os.environ, **dict(kv.split("=", 1) for kv in self.args.env)}
        self.proc = subprocess.Popen(self.args.cmd, cwd=self.args.cwd, env=env, stdin=subprocess.DEVNULL,
                                     stdout=sys.stderr, stderr=sys.stderr, start_new_session=True)
        self.session = None
        deadline = time.monotonic() + self.args.start_timeout
        params = self.init_params or {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "mcp-lazy-http", "version": "1"}}
        while True:
            if self.proc.poll() is not None:
                raise RuntimeError(f"backend exited with {self.proc.returncode} during start")
            try:
                res = self._post({"jsonrpc": "2.0", "id": "lazy-init", "method": "initialize", "params": params}, 10)
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError, json.JSONDecodeError):
                if time.monotonic() > deadline:
                    self.stop()
                    raise RuntimeError(f"backend not ready after {self.args.start_timeout} s")
                time.sleep(0.5)
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, 10)
        cache = load_cache(self.args.cache)
        cache["initialize"] = (res or {}).get("result", cache.get("initialize"))
        for method in LIST_METHODS:
            if method.split("/")[0] in (cache["initialize"] or {}).get("capabilities", {}):
                try:
                    ans = self._post({"jsonrpc": "2.0", "id": "lazy-" + method, "method": method}, 60)
                    if ans and "result" in ans:
                        cache[method] = ans["result"]
                except Exception as exc:  # noqa: BLE001  a list failing must not stop the start
                    log.warning("refreshing %s failed: %s", method, exc)
        save_cache(self.args.cache, cache)
        log.info("backend ready (pid %s)", self.proc.pid)

    def ensure(self) -> None:
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()

    def request(self, msg: dict) -> dict | None:
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            self.inflight += 1
        try:
            return self._post(msg, CALL_TIMEOUT)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and "id" in msg:  # session lost (backend restarted itself): start over once
                with self.lock:
                    self.stop()
                    self._start()
                return self._post(msg, CALL_TIMEOUT)
            raise
        finally:
            with self.lock:
                self.inflight -= 1
                self.last_used = time.monotonic()

    def busy(self) -> bool:
        if not self.args.busy_tool:
            return False
        try:
            ans = self._post({"jsonrpc": "2.0", "id": "lazy-busy", "method": "tools/call",
                              "params": {"name": self.args.busy_tool, "arguments": {}}}, 30)
        except Exception:  # noqa: BLE001  an unreadable state is treated as busy: never cut a job blind
            return True
        return bool(re.search(self.args.busy_regex, json.dumps(ans or {})))

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            log.info("stopping backend (pid %s)", self.proc.pid)
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
        self.proc = None
        self.session = None

    def idle_watch(self) -> None:
        while True:
            time.sleep(30)
            with self.lock:
                running = self.proc is not None and self.proc.poll() is None
                idle = time.monotonic() - self.last_used > self.args.idle_min * 60 and self.inflight == 0
            if running and idle:
                if self.busy():
                    with self.lock:
                        self.last_used = time.monotonic()
                    continue
                with self.lock:
                    if self.inflight == 0:
                        self.stop()


def load_cache(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save_cache(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--cache", required=True, type=Path)
    ap.add_argument("--cwd")
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--idle-min", type=float, default=30)
    ap.add_argument("--start-timeout", type=float, default=120)
    ap.add_argument("--busy-tool")
    ap.add_argument("--busy-regex", default=r"$^")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    if args.cmd[:1] == ["--"]:
        args.cmd = args.cmd[1:]
    if not args.cmd or not args.url.startswith("http://127.0.0.1:"):
        sys.exit("a backend command and a loopback URL are required")
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format=f"{args.name}: %(message)s")

    out_lock = threading.Lock()

    def send(msg: dict) -> None:
        with out_lock:
            sys.stdout.write(json.dumps(msg) + "\n")
            sys.stdout.flush()

    backend = Backend(args, send)
    threading.Thread(target=backend.idle_watch, daemon=True).start()

    def reply(msg: dict, result: Any = None, error: str | None = None) -> None:
        if error is not None:
            send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": error}})
        else:
            send({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def handle(msg: dict) -> None:
        method = msg.get("method")
        try:
            cache = load_cache(args.cache)
            if method == "initialize":
                backend.init_params = msg.get("params") or {}
                if not cache.get("initialize"):
                    backend.ensure()  # first start ever: the backend's own answer fills the cache
                    cache = load_cache(args.cache)
                if not cache.get("initialize"):
                    return reply(msg, error="backend gave no initialize result")
                result = dict(cache["initialize"])
                result["protocolVersion"] = backend.init_params.get("protocolVersion", result.get("protocolVersion"))
                return reply(msg, result)
            elif method == "ping":
                return reply(msg, {})
            elif method in LIST_METHODS and method in cache:
                return reply(msg, cache[method])
            ans = backend.request(msg)
            if "id" in msg:
                if ans is None:
                    return reply(msg, error="backend sent no answer")
                send({**ans, "id": msg["id"]})
        except Exception as exc:  # noqa: BLE001  every request gets an answer
            log.warning("%s failed: %s", method, exc)
            if "id" in msg:
                reply(msg, error=f"{args.name}: {exc}")

    signal.signal(signal.SIGTERM, lambda *_: (backend.stop(), os._exit(0)))
    try:
        for line in sys.stdin:
            if not line.strip():
                continue
            msg = json.loads(line)
            if "method" not in msg:
                continue  # answers to server-side requests are not used
            # notifications go only to a running backend (`initialized` is the shim's own business)
            if "id" not in msg and (msg["method"] == "notifications/initialized" or backend.proc is None):
                continue
            threading.Thread(target=handle, args=(msg,), daemon=True).start()
    finally:
        backend.stop()


if __name__ == "__main__":
    main()
