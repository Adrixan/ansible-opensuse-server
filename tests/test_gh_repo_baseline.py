"""Tests for roles/github_cli/files/gh-repo-baseline against a fake `gh` that serves the GitHub REST calls the
helper makes from a JSON state file (no network). Run: python3 -I tests/test_gh_repo_baseline.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any

HELPER = Path(__file__).resolve().parent.parent / "roles/github_cli/files/gh-repo-baseline"

FAKE_GH = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    state_path = os.environ["FAKE_GH_STATE"]
    st = json.load(open(state_path))
    args = sys.argv[1:]
    with open(os.environ["FAKE_GH_LOG"], "a") as log:
        log.write(" ".join(a for a in args if not a.startswith(("Accept", "User-Agent"))) + "\n")
    if args == ["api", "user"]:
        print(json.dumps({"login": "me"})); sys.exit(0)
    if args[:3] == ["api", "--paginate", "--slurp"]:
        print(json.dumps([[{
            "name": r["name"], "full_name": f"{r.get('owner', 'me')}/{r['name']}", "private": r["private"],
            "archived": r.get("archived", False), "fork": r.get("fork", False),
            "owner": {"login": r.get("owner", "me")}} for r in st["repos"].values()]]))
        sys.exit(0)
    method, path, body = "GET", None, None
    i = 1
    while i < len(args):
        a = args[i]
        if a in ("-H", "--method"):
            if a == "--method": method = args[i + 1]
            i += 2; continue
        if a == "-i": i += 1; continue
        if a == "--input": body = json.load(sys.stdin); i += 2; continue
        path = a; i += 1
    path = path.split("?")[0]
    parts = path.split("/")  # repos/me/NAME/...
    def out(code, data=None):
        json.dump(st, open(state_path, "w"))
        print(f"HTTP/2.0 {code} X\nContent-Type: application/json\n")
        if data is not None: print(json.dumps(data))
        sys.exit(0 if code < 400 else 1)
    r = st["repos"].get(parts[2])
    if r is None: out(404, {"message": "Not Found"})
    sub = "/".join(parts[3:])
    if sub == "":
        if method == "PATCH":
            for k, v in body["security_and_analysis"].items(): r["sa"][k] = v["status"]
            out(200, {})
        sa = None if r["private"] else {k: {"status": v} for k, v in r["sa"].items()}
        out(200, {"name": r["name"], "full_name": f"me/{r['name']}", "private": r["private"],
                  "owner": {"login": "me"}, "security_and_analysis": sa})
    if sub == "rulesets":
        if method == "POST":
            if r.get("ruleset_forbidden"):
                out(403, {"message": "Upgrade to GitHub Pro or make this repository public to enable this feature."})
            body["id"] = 100 + len(r["rulesets"]); r["rulesets"].append(body); out(201, body)
        out(200, [{"id": x["id"], "name": x["name"]} for x in r["rulesets"]])
    if parts[3] == "rulesets":
        rid = int(parts[4]); rs = next(x for x in r["rulesets"] if x["id"] == rid)
        if method == "PUT": body["id"] = rid; r["rulesets"][r["rulesets"].index(rs)] = body; out(200, body)
        out(200, rs)
    if sub == "private-vulnerability-reporting":
        if method == "PUT": r["pvr"] = True; out(204)
        out(200, {"enabled": r["pvr"]})
    if sub == "vulnerability-alerts":
        if method == "PUT": r["alerts"] = True; out(204)
        out(204) if r["alerts"] else out(404, {"message": "Vulnerability alerts are disabled."})
    if sub == "automated-security-fixes":
        if method == "PUT":
            if not r["alerts"]: out(422, {"message": "alerts off"})
            r["fixes"] = True; out(204)
        out(200, {"enabled": r["fixes"], "paused": False})
    if sub == "code-scanning/default-setup":
        if method == "PATCH":
            if not r["codeql"]["languages"]: out(422, {"message": "no languages"})
            r["codeql"]["state"] = "configured"; out(202, {"run_id": 1})
        out(200, r["codeql"])
    out(404, {"message": "unhandled " + path})
''').lstrip()


def repo(name: str, private: bool, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": name, "private": private, "pvr": False, "alerts": False, "fixes": False, "rulesets": [],
        "sa": {"secret_scanning": "disabled", "secret_scanning_push_protection": "disabled"},
        "codeql": {"state": "not-configured", "languages": ["python"]},
    }
    base.update(kw)
    return base


class BaselineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        (t / "bin").mkdir()
        gh = t / "bin/gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.state = t / "state.json"
        self.log = t / "calls.log"
        self.config = t / "config.json"
        self.code = t / "code"
        self.code.mkdir()
        repos = [
            repo("pub", False),
            repo("pub-nolang", False, codeql={"state": "not-configured", "languages": []}),
            repo("priv", True),
            repo("priv-free", True, ruleset_forbidden=True),
            repo("lease", True),
            repo("old", False, archived=True),
            repo("forked", False, fork=True),
            repo("client-x", True),
            repo("cloned-client", True),
            repo("other", False, owner="someone"),
        ]
        self.state.write_text(json.dumps({"repos": {r["name"]: r for r in repos}}))
        self.config.write_text(json.dumps({"exclude": {"client-x": "client work"},
                                           "no_ruleset": {"lease": "force pushes"}}))
        # A clone with claude-client-init denials is a client repository
        cl = self.code / "cloned-client"
        (cl / ".claude").mkdir(parents=True)
        (cl / ".claude/settings.json").write_text('{"deniedMcpServers": [{"serverName": "memory"}]}')
        subprocess.run(["git", "init", "-q", str(cl)], check=True)
        subprocess.run(["git", "-C", str(cl), "remote", "add", "origin", "git@github.com:me/cloned-client.git"],
                       check=True)
        self.env = {**os.environ, "PATH": f"{t / 'bin'}:{os.environ['PATH']}", "FAKE_GH_STATE": str(self.state),
                    "FAKE_GH_LOG": str(self.log), "GH_REPO_BASELINE_CONFIG": str(self.config),
                    "CODE_DIR": str(self.code)}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_helper(self, *args: str) -> tuple[int, list[dict[str, Any]]]:
        p = subprocess.run([sys.executable, "-I", str(HELPER), *args, "--json"], env=self.env, capture_output=True,
                           text=True, check=False)
        self.assertIn(p.returncode, (0, 1), p.stderr)
        return p.returncode, json.loads(p.stdout)

    def by_name(self, results: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return {r["name"]: r for r in results}

    def writes(self) -> list[str]:
        return [ln for ln in self.log.read_text().splitlines() if any(f"--method {m}" in ln for m in
                                                                     ("PUT", "POST", "PATCH"))]

    def test_skips(self) -> None:
        _, res = self.run_helper("status", "--all")
        r = self.by_name(res)
        self.assertEqual(r["old"]["skipped"], "archived (read-only)")
        self.assertEqual(r["forked"]["skipped"], "fork")
        self.assertEqual(r["client-x"]["skipped"], "excluded: client work")
        self.assertEqual(r["cloned-client"]["skipped"], "client repository (claude-client-init)")
        self.assertEqual(r["other"]["skipped"], "not owned by the account")

    def test_status_and_dry_run_write_nothing(self) -> None:
        rc, res = self.run_helper("status", "--all")
        self.assertEqual(rc, 1)  # drift
        self.assertEqual(self.by_name(res)["pub"]["after"]["pvr"], "off")
        rc, res = self.run_helper("apply", "--all", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertEqual(self.by_name(res)["pub"]["after"]["ruleset"], "would enable")
        self.assertEqual(self.writes(), [])

    def test_apply_then_compliant(self) -> None:
        rc, res = self.run_helper("apply", "--all")
        self.assertEqual(rc, 0, res)
        r = self.by_name(res)
        self.assertEqual(r["pub"]["after"], {f: "enabled" for f in
                                             ("ruleset", "pvr", "secret_scanning", "dependabot", "codeql")})
        self.assertEqual(r["pub-nolang"]["after"]["codeql"], "n/a")
        self.assertEqual(r["priv"]["after"], {"ruleset": "enabled", "pvr": "n/a", "secret_scanning": "n/a",
                                              "dependabot": "enabled", "codeql": "n/a"})
        self.assertEqual(r["priv-free"]["after"]["ruleset"], "n/a (plan)")
        self.assertEqual(r["lease"]["after"]["ruleset"], "excluded")
        st = json.loads(self.state.read_text())["repos"]
        self.assertEqual(st["lease"]["rulesets"], [])
        rs = st["pub"]["rulesets"][0]
        self.assertEqual(sorted(x["type"] for x in rs["rules"]), ["deletion", "non_fast_forward"])
        self.assertEqual(rs["bypass_actors"], [])
        self.assertEqual(rs["conditions"]["ref_name"]["include"], ["~DEFAULT_BRANCH"])
        for name in ("old", "forked", "client-x", "cloned-client", "other"):
            self.assertFalse(any(f"/{name}" in w for w in self.writes()), name)
        # Second run: nothing left to write (idempotent), private Free repo stays n/a without failing
        before = len(self.writes())
        rc, res = self.run_helper("apply", "--all")
        self.assertEqual(rc, 0)
        self.assertEqual(self.by_name(res)["pub"]["after"]["ruleset"], "on")
        self.assertEqual(len(self.writes()) - before, 1)  # only the retried ruleset POST on priv-free

    def test_drifted_ruleset_is_repaired(self) -> None:
        st = json.loads(self.state.read_text())
        st["repos"]["pub"]["rulesets"] = [{"id": 7, "name": "baseline: default branch", "enforcement": "evaluate",
                                           "bypass_actors": [], "rules": [{"type": "deletion"}],
                                           "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"]}}}]
        self.state.write_text(json.dumps(st))
        rc, res = self.run_helper("apply", "pub")
        self.assertEqual(rc, 0)
        self.assertEqual(self.by_name(res)["pub"]["after"]["ruleset"], "enabled")
        rs = json.loads(self.state.read_text())["repos"]["pub"]["rulesets"]
        self.assertEqual(len(rs), 1)
        self.assertEqual(rs[0]["enforcement"], "active")


if __name__ == "__main__":
    unittest.main(verbosity=1)
