#!/usr/bin/python3 -I
"""Build OpenBot agent import archives (Server settings > Import) from the Claude Code rc roles.

One agent per rc role (~/.config/claude-rc/<role>.conf) whose folder exists and lies under --mounts (default: home).
Claude Code conversations cannot be imported: each agent gets short instructions that send it to the
project's own AGENTS.md and .agents/ handoff files, plus a few memories (folder, last handoff entry).

The private classification file (JSON) names roles to skip and the roles whose work is commercial or client
work, because OpenBot's licence (PolyForm Noncommercial 1.0.0) does not cover commercial use:
  {"skip": {"greeter": "reason"}, "client": {"project-vopex": "reason"}, "commercial": {"code-x": "reason"},
   "commercial_patterns": {"-android$": "reason"}}
Output: openbot-agents-<class>.zip per class (noncommercial, commercial, client) and agents.md (overview).

Usage: openbot-agent-bundle.py --rc-dir ~/.config/claude-rc --classes agents.json [--mounts M1,M2] --out DIR
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

KEY = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
CLASSES = ("noncommercial", "commercial", "client")


@dataclass
class Agent:
    role: str
    name: str
    title: str
    folder: Path
    cls: str = "noncommercial"
    note: str = ""
    memories: list[str] = field(default_factory=list)


def read_conf(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        parts = shlex.split(raw) if raw else [""]
        values[key.strip()] = parts[0] if parts else ""
    return values


def project_folder(rc_dir: Path, code_root: Path) -> Path:
    """Code roles run from ~/code/.rc/<name>, a wrapper; the project is ~/code/<name>."""
    wrapper = code_root / ".rc"
    if rc_dir.parent == wrapper:
        return code_root / rc_dir.name
    return rc_dir


def instruction_file(folder: Path) -> str:
    for name in ("AGENTS.md", "CLAUDE.md"):
        if (folder / name).is_file():
            return str(folder / name)
    return f"{folder}/AGENTS.md (missing: ask Peter for the rules)"


def last_handoff(folder: Path) -> str | None:
    handoff = folder / ".agents" / "session-handoff.md"
    if not handoff.is_file():
        return None
    for line in handoff.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("## "):
            return line[3:].strip()
    return None


def clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def describe(agent: Agent) -> str:
    folder = agent.folder
    parts = [
        f"You are the OpenBot agent for {agent.name}: {agent.title}.",
        (
            f"Working folder: {folder}. Before any task read {instruction_file(folder)}, then "
            f"{folder}/.agents/session-handoff.md and the other .agents/ files, and follow them."
        ),
        (
            "Global rules and the knowledge map are your user instructions (/home/Adrixan/.config/ai/AGENTS.md, "
            "/home/Adrixan/sync/ai/WORKSTATION.md). Project skills: <folder>/.claude/skills; global skills are installed."
        ),
        (
            "You run natively on schulpc as Peter's user (Adrixan) without per-action approval: his files, SSH "
            "keys, git, rc, yadm, ansible and sudo are all reachable, so the approval gates of the global rules "
            "and the project AGENTS.md are yours to keep. Ask Peter in the chat before anything they gate, before "
            "system-wide changes (packages, services, firewall) unless he asked for them, and before deleting "
            "outside the working folder. Never use OpenBot's Publish to the web. Paths you cannot read are hidden "
            "on purpose (third-party data): do not work around them. Shared MCP servers: "
            "http://127.0.0.1:8790/servers/<name>/mcp. User units need XDG_RUNTIME_DIR=/run/user/1000."
        ),
        (
            "Earlier Claude Code conversations are not here: the handoff is the history. Update it after "
            "non-trivial work. Work that belongs to another project goes to that project's agent."
        ),
    ]
    if agent.cls != "noncommercial":
        parts.append(f"Licence note ({agent.cls}): {agent.note}")
    return clip(" ".join(parts), 2000)


def classify(agent: Agent, classes: dict[str, dict[str, str]]) -> None:
    for cls in ("client", "commercial"):
        if agent.role in classes.get(cls, {}):
            agent.cls, agent.note = cls, classes[cls][agent.role]
            return
    for pattern, reason in classes.get("commercial_patterns", {}).items():
        if re.search(pattern, agent.role):
            agent.cls, agent.note = "commercial", reason
            return


def collect(
    rc_dir: Path, classes: dict, mounts: list[Path], code_root: Path
) -> tuple[list[Agent], list[str]]:
    agents: list[Agent] = []
    skipped: list[str] = []
    for conf in sorted(rc_dir.glob("*.conf")):
        role = conf.stem
        if role in classes.get("skip", {}):
            skipped.append(f"{role}: {classes['skip'][role]}")
            continue
        values = read_conf(conf)
        folder = project_folder(Path(values.get("RC_DIR", "")), code_root)
        if not any(folder == m or m in folder.parents for m in mounts):
            skipped.append(
                f"{role}: folder {folder} is outside {', '.join(map(str, mounts))}"
            )
            continue
        if not folder.is_dir():
            skipped.append(f"{role}: folder {folder} does not exist")
            continue
        if not KEY.match(role):
            skipped.append(f"{role}: not a valid agent key")
            continue
        name = clip(values.get("RC_NAME") or role, 80)
        title = clip(values.get("RC_DESCRIPTION") or name, 120)
        agent = Agent(role=role, name=name, title=title, folder=folder)
        classify(agent, classes)
        agent.memories.append(
            clip(
                f"My working folder is {folder}; its AGENTS.md holds the project rules.",
                500,
            )
        )
        entry = last_handoff(folder)
        if entry:
            agent.memories.append(
                clip(f"Last handoff entry when I was created: {entry}", 500)
            )
        agent.memories.append(
            "I was created from Peter's Claude Code rc role of the same name; its conversations were not imported."
        )
        agents.append(agent)
    return agents, skipped


def write_zip(path: Path, agents: list[Agent]) -> None:
    manifest = {
        "format": "openbot-agent-import",
        "version": 1,
        "source": {
            "app": "claude-code-rc-roles",
            "exportedAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "agents": [
            {
                "key": a.role,
                "name": a.name,
                "title": a.title,
                "description": describe(a),
                "avatar": None,
                "skills": [],
                "routines": [],
                "memories": a.memories[:64],
                "files": None,
            }
            for a in agents
        ],
        "channels": [],
    }
    tmp = path.with_suffix(".zip.part")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "openbot-import.json",
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        )
    tmp.replace(path)


def overview(agents: list[Agent], skipped: list[str]) -> str:
    lines = ["# OpenBot agents from the rc roles", ""]
    for cls in CLASSES:
        group = [a for a in agents if a.cls == cls]
        lines += [f"## {cls} ({len(group)}): openbot-agents-{cls}.zip", ""]
        lines += [
            f"- `{a.role}` {a.name}: {a.folder}" + (f" ({a.note})" if a.note else "")
            for a in group
        ]
        lines.append("")
    lines += ["## Not created", ""] + [f"- {s}" for s in skipped] + [""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rc-dir", type=Path, required=True)
    parser.add_argument("--classes", type=Path, required=True)
    parser.add_argument(
        "--mounts",
        default=str(Path.home()),
        help="comma-separated folders agents may work in (default: home)",
    )
    parser.add_argument("--code-root", type=Path, default=Path.home() / "code")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    classes = json.loads(args.classes.read_text(encoding="utf-8"))
    mounts = [Path(m) for m in args.mounts.split(",") if m]
    agents, skipped = collect(args.rc_dir, classes, mounts, args.code_root)
    args.out.mkdir(parents=True, exist_ok=True)
    for cls in CLASSES:
        group = [a for a in agents if a.cls == cls]
        target = args.out / f"openbot-agents-{cls}.zip"
        if group:
            write_zip(target, group)
        elif target.exists():
            target.unlink()
    (args.out / "agents.md").write_text(overview(agents, skipped), encoding="utf-8")
    counts = {cls: sum(a.cls == cls for a in agents) for cls in CLASSES}
    print(json.dumps({"agents": counts, "skipped": len(skipped)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
