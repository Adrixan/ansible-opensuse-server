#!/usr/bin/env python3
"""Fail-closed npm audit gate for Ansible-managed MCP server prefixes.

Runs `npm audit --omit=dev --audit-level=low --json` in --prefix and fails
(exit 1) on every direct advisory except those explicitly accepted in
--exceptions for the matching server, package, and non-expired date.
Exit 2 on invocation, JSON, npm error, or malformed exceptions file.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


def parse_date(value: Any, field: str, index: int) -> dt.date:
    if not isinstance(value, str):
        raise ValueError(f"exceptions entry {index}: {field} must be YYYY-MM-DD")
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"exceptions entry {index}: invalid {field} date {value!r}") from exc


def load_exceptions(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read exceptions file {path}: {exc}") from exc

    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict) and isinstance(raw.get("exceptions"), list):
        items = raw["exceptions"]
    else:
        raise ValueError(f"exceptions file {path} must be a list or an object with 'exceptions'")

    entries: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"exceptions entry {idx} must be an object")
        ids: set[str] = set()
        adv = item.get("advisory")
        if isinstance(adv, str) and adv.strip():
            ids.add(adv.strip())
        adv_list = item.get("advisories")
        if isinstance(adv_list, list):
            for val in adv_list:
                if isinstance(val, str) and val.strip():
                    ids.add(val.strip())
        if not ids:
            raise ValueError(f"exceptions entry {idx} names no advisory/advisories")
        pkg = item.get("package")
        if pkg is not None and (not isinstance(pkg, str) or not pkg.strip()):
            raise ValueError(f"exceptions entry {idx}: package must be a non-empty string")
        srv = item.get("server")
        if srv is not None and (not isinstance(srv, str) or not srv.strip()):
            raise ValueError(f"exceptions entry {idx}: server must be a non-empty string")
        expires = parse_date(item["expires"], "expires", idx) if item.get("expires") else None
        review_by = parse_date(item["review_by"], "review_by", idx) if item.get("review_by") else None
        entries.append(
            {
                "ids": ids,
                "package": pkg.strip() if isinstance(pkg, str) else None,
                "server": srv.strip() if isinstance(srv, str) else None,
                "expires": expires,
                "review_by": review_by,
                "reason": str(item.get("reason", "")).strip(),
            }
        )
    return entries


def find_match(
    entries: list[dict[str, Any]],
    advisory_id: str,
    vuln_name: str,
    server: str,
    today: dt.date,
) -> dict[str, Any] | None:
    for entry in entries:
        if advisory_id not in entry["ids"]:
            continue
        if entry["package"] is not None and entry["package"] != vuln_name:
            continue
        if entry["server"] is not None and entry["server"] != server:
            continue
        if entry["expires"] is not None and entry["expires"] < today:
            continue
        return entry
    return None


def evaluate_report(
    report: Any,
    server: str,
    entries: list[dict[str, Any]],
    today: dt.date,
) -> tuple[int, list[str], list[str]]:
    if not isinstance(report, dict) or report.get("error") or not isinstance(report.get("vulnerabilities"), dict):
        err = report.get("error") if isinstance(report, dict) else None
        code = err.get("code", "") if isinstance(err, dict) else "unparsable output"
        summary = err.get("summary", "") if isinstance(err, dict) else ""
        return 2, [], [f"npm audit did not produce a valid report: {code} {summary}".strip()]

    out_lines: list[str] = []
    err_lines: list[str] = []
    open_items: list[str] = []
    seen: set[tuple[str, str]] = set()

    for vuln_key, vuln in report["vulnerabilities"].items():
        if not isinstance(vuln, dict):
            return 2, [], [f"npm audit report has invalid vulnerability entry for {vuln_key!r}"]
        vuln_name = str(vuln.get("name") or vuln_key)
        via_list = vuln.get("via")
        if not isinstance(via_list, list):
            return 2, [], [f"npm audit report has invalid 'via' field for {vuln_name!r}"]
        for via in via_list:
            if not isinstance(via, dict):
                continue
            url = str(via.get("url") or "").rstrip("/")
            advisory_id = url.rsplit("/", 1)[-1] if url else ""
            if not advisory_id:
                return 2, [], [f"npm audit advisory in {vuln_name!r} has no URL identifier"]
            key = (vuln_name, advisory_id)
            if key in seen:
                continue
            seen.add(key)
            match = find_match(entries, advisory_id, vuln_name, server, today)
            if match is not None:
                out_lines.append(f"accepted {advisory_id} in {vuln_name} ({server}): {match['reason']}")
                if match["review_by"] is not None and match["review_by"] < today:
                    out_lines.append(
                        f"warning: exception {advisory_id} in {vuln_name} ({server}) is past review_by {match['review_by'].isoformat()}"
                    )
            else:
                sev = via.get("severity", "unknown")
                rng = via.get("range", "")
                title = via.get("title", "")
                open_items.append(f"{vuln_name} {rng}: {advisory_id} ({sev}) {title}".strip())

    if open_items:
        err_lines.append(f"npm audit ({server}): {len(open_items)} unaccepted advisory(ies):")
        err_lines.extend(f"  {line}" for line in open_items)
        return 1, out_lines, err_lines

    out_lines.append(f"npm audit ({server}): no advisories beyond accepted exceptions")
    return 0, out_lines, err_lines


def run_npm_audit(prefix: Path) -> Any:
    env = dict(os.environ)
    # npm run exports allow-scripts as npm_config_allow_scripts, which breaks nested npm calls (EALLOWSCRIPTS).
    env.pop("npm_config_allow_scripts", None)
    try:
        proc = subprocess.run(
            ["npm", "audit", "--omit=dev", "--audit-level=low", "--json"],
            cwd=prefix,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise RuntimeError(f"failed to execute npm audit in {prefix}: {exc}") from exc
    if not proc.stdout.strip():
        detail = proc.stderr.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"npm audit produced no stdout in {prefix}: {detail}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"npm audit output in {prefix} is not valid JSON: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed npm audit gate with per-server exceptions.")
    parser.add_argument("--prefix", required=True, type=Path, help="npm prefix directory to audit")
    parser.add_argument("--server", required=True, help="MCP server name for server-scoped exceptions")
    parser.add_argument("--exceptions", type=Path, default=None, help="Path to audit-exceptions.json")
    args = parser.parse_args(argv)

    try:
        entries = load_exceptions(args.exceptions)
        report = run_npm_audit(args.prefix)
    except (ValueError, RuntimeError) as exc:
        print(f"npm-audit-gate: {exc}", file=sys.stderr)
        return 2

    rc, out_lines, err_lines = evaluate_report(report, args.server, entries, dt.date.today())
    for line in out_lines:
        print(line)
    for line in err_lines:
        print(line, file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
