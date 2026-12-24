"""Tests for roles/ai_workstation/files/npm-audit-gate.py (run: python3 -I tests/test_npm_audit_gate.py)."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "roles/ai_workstation/files/npm-audit-gate.py"
spec = importlib.util.spec_from_file_location("npm_audit_gate", SRC)
assert spec is not None and spec.loader is not None
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

TODAY = dt.date(2026, 12, 24)

EXPECTED_DOCS_ADVISORIES = {
    ("domutils", "GHSA-42h4-gpjh-8xhf"),
    ("domutils", "GHSA-qx47-vpjg-465w"),
    ("domutils", "GHSA-f3vc-4w2g-4762"),
    ("domutils", "GHSA-5pwf-qwq7-cwxj"),
    ("domutils", "GHSA-pvqx-4ghw-x6gp"),
    ("domutils", "GHSA-67qx-9g9r-35qr"),
    ("parse5", "GHSA-wp8c-jm64-5g84"),
}


def make_report(items: list[tuple[str, str, str, str]]) -> dict[str, Any]:
    vulns: dict[str, Any] = {}
    for pkg, adv_id, sev, title in items:
        entry = vulns.setdefault(pkg, {"name": pkg, "via": []})
        entry["via"].append(
            {
                "name": pkg,
                "severity": sev,
                "title": title,
                "range": "*",
                "url": f"https://github.com/advisories/{adv_id}",
            }
        )
    return {"vulnerabilities": vulns}


fails = 0


def check(cond: bool, msg: str) -> None:
    global fails
    if not cond:
        fails += 1
        print(f"FAIL: {msg}", file=sys.stderr)


def main() -> int:
    # 1. Clean audit -> 0
    rc, out, err = gate.evaluate_report({"vulnerabilities": {}}, "eur-lex", [], TODAY)
    check(rc == 0 and not err and any("no advisories" in x for x in out), "clean audit should return 0")

    # Load real repo audit-exceptions.json
    exc_path = ROOT / "audit-exceptions.json"
    entries = gate.load_exceptions(exc_path)
    seen_pairs = {(e["package"], adv) for e in entries for adv in e["ids"]}
    check(seen_pairs == EXPECTED_DOCS_ADVISORIES, f"real exceptions mismatch: {seen_pairs}")
    check(all(e["server"] == "docs" for e in entries), "all repo exceptions must be scoped to docs")

    # 2. Accepted advisory matching server + package -> 0
    docs_report = make_report(
        [(pkg, adv, "high", "test advisory") for pkg, adv in sorted(EXPECTED_DOCS_ADVISORIES)]
    )
    rc, out, err = gate.evaluate_report(docs_report, "docs", entries, TODAY)
    check(rc == 0 and not err, f"docs accepted advisories should pass, got rc={rc} err={err}")
    check(sum(line.startswith("accepted ") for line in out) == 7, f"expected 7 accepted lines, got {out}")

    # 3. Server-scoping negative test: docs exception must NOT exempt eur-lex
    eurlex_report = make_report([("domutils", "GHSA-42h4-gpjh-8xhf", "high", "domutils dos")])
    rc, _, err = gate.evaluate_report(eurlex_report, "eur-lex", entries, TODAY)
    check(rc == 1 and any("GHSA-42h4-gpjh-8xhf" in line for line in err), "docs exception must not exempt eur-lex")

    # 4. Package mismatch -> 1
    mismatch_report = make_report([("other-pkg", "GHSA-42h4-gpjh-8xhf", "high", "wrong package")])
    rc, _, err = gate.evaluate_report(mismatch_report, "docs", entries, TODAY)
    check(rc == 1 and any("other-pkg" in line for line in err), "package mismatch must fail")

    # 5. Expired exception -> 1; review_by past -> 0 with warning
    with tempfile.TemporaryDirectory() as td:
        tmp_exc = Path(td) / "exc.json"
        tmp_exc.write_text(
            json.dumps(
                [
                    {
                        "advisory": "GHSA-1111-2222-3333",
                        "package": "foo",
                        "server": "docs",
                        "expires": "2026-12-23",
                        "reason": "expired",
                    },
                    {
                        "advisory": "GHSA-4444-5555-6666",
                        "package": "bar",
                        "server": "docs",
                        "review_by": "2026-12-20",
                        "reason": "needs review",
                    },
                ]
            ),
            encoding="utf-8",
        )
        loaded = gate.load_exceptions(tmp_exc)
        rc, _, err = gate.evaluate_report(
            make_report([("foo", "GHSA-1111-2222-3333", "high", "exp")]), "docs", loaded, TODAY
        )
        check(rc == 1 and any("GHSA-1111-2222-3333" in line for line in err), "expired exception must fail")

        rc, out, err = gate.evaluate_report(
            make_report([("bar", "GHSA-4444-5555-6666", "low", "rev")]), "docs", loaded, TODAY
        )
        check(rc == 0 and any("review_by" in line for line in out) and not err, "past review_by should warn and pass")

        # Invalid exceptions file (missing advisory) -> ValueError
        bad_exc = Path(td) / "bad.json"
        bad_exc.write_text(json.dumps({"exceptions": [{"package": "foo"}]}), encoding="utf-8")
        raised = False
        try:
            gate.load_exceptions(bad_exc)
        except ValueError:
            raised = True
        check(raised, "entry without advisory must raise ValueError")

    # 6. Unaccepted advisory -> 1
    rc, _, err = gate.evaluate_report(
        make_report([("cheerio", "GHSA-9999-8888-7777", "moderate", "new vuln")]), "docs", entries, TODAY
    )
    check(rc == 1 and any("GHSA-9999-8888-7777" in line for line in err), "unaccepted advisory must fail")

    # 7. Malformed / error npm JSON -> 2
    for label, payload in [
        ("none", None),
        ("error obj", {"error": {"code": "ENOTFOUND", "summary": "offline"}}),
        ("missing vulns", {"metadata": {}}),
        ("bad via", {"vulnerabilities": {"pkg": {"name": "pkg", "via": "bad"}}}),
    ]:
        rc, _, err = gate.evaluate_report(payload, "docs", entries, TODAY)
        check(rc == 2 and err, f"malformed payload {label!r} should exit 2, got {rc}")

    # 8. String-only propagated via entries are ignored when root advisory is accepted
    prop_report = {
        "vulnerabilities": {
            "cheerio": {"name": "cheerio", "via": ["domutils"]},
            "domutils": {
                "name": "domutils",
                "via": [{"name": "domutils", "severity": "high", "title": "dos", "range": "*", "url": "https://github.com/advisories/GHSA-42h4-gpjh-8xhf"}],
            },
        }
    }
    rc, _, err = gate.evaluate_report(prop_report, "docs", entries, TODAY)
    check(rc == 0 and not err, "propagated string via entry should pass when root advisory is accepted")

    if fails:
        print(f"{fails} test(s) failed", file=sys.stderr)
        return 1
    print("OK: all 8 test groups passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
