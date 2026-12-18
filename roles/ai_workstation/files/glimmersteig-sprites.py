#!/usr/bin/python3 -I
"""Off-OpenBot sprite generator and rembg cut-out runner for Glimmersteig.

Runs heavy rembg (birefnet-general, ~5.7 GB RAM) and batch generation inside its own
systemd system service (`glimmersteig-sprites.service`, User=Adrixan) outside OpenBot's
2 GiB/3 GiB cgroup limits, with nice/idle IO, an exclusive flock, deadlock-free overlap
checks against topgrade-nightly/backups, and optional OpenBot routine wake on finish.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
AGENT_RE = re.compile(r"^agent-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
BG_AT_RE = re.compile(r"^[0-9]+,[0-9]+$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PREFIX_RE = re.compile(r"^[A-Za-z0-9 _:-]{0,40}$")

ALLOWED_ENV_KEYS = (
    "CLOUDFLARE_WORKERS_AI_TOKEN",
    "CLOUDFLARE_WORKERS_AI_ACCOUNT_ID",
    "HF_ZEROGPU_TOKEN",
)
BUSY_STATES = frozenset({"active", "activating", "deactivating", "reloading", "refreshing"})
MAX_LOG_KEEP = 30
DEFAULT_CONFLICT_SYSTEM = "topgrade-nightly.service,openbot-standby.service,play-release.service"
DEFAULT_CONFLICT_USER = "daily-cloud-sync.service,backup-htpc-pull.service"
HANDOVER_START = "01:55"
HANDOVER_END = "02:02"


def parse_env_file(path: Path, allow_keys: set[str] | None = None) -> dict[str, str]:
    """Safely parse KEY=VAL or `export KEY='VAL'` lines without shell execution."""
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export ") or line.startswith("export\t"):
            line = line[6:].lstrip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not ENV_KEY_RE.match(key):
            continue
        if allow_keys is not None and key not in allow_keys:
            continue
        try:
            tokens = shlex.split(raw_val.strip(), comments=True, posix=True)
        except ValueError as exc:
            raise ValueError(f"Invalid value syntax for {key} in {path}") from exc
        if not tokens:
            result[key] = ""
        elif len(tokens) == 1:
            result[key] = tokens[0]
        else:
            result[key] = " ".join(tokens)
    return result


class Settings:
    """Resolved runtime paths, binaries, and wake defaults."""

    def __init__(self) -> None:
        home = Path.home()
        self.config_file = Path(
            os.environ.get("GLIMMERSTEIG_CONFIG_FILE", str(home / ".config/glimmersteig-sprites/config.env"))
        ).expanduser()
        cfg = parse_env_file(self.config_file)

        default_state = Path(os.environ.get("XDG_STATE_HOME", str(home / ".local/state"))) / "glimmersteig-sprites"
        self.state_dir = Path(os.environ.get("GLIMMERSTEIG_STATE_DIR", str(default_state))).expanduser()
        self.queue_dir = self.state_dir / "queue"
        self.running_dir = self.state_dir / "running"
        self.logs_dir = self.state_dir / "logs"
        self.results_dir = self.state_dir / "results"
        self.lock_file = self.state_dir / "run.lock"

        repo_raw = os.environ.get("GLIMMERSTEIG_REPO") or cfg.get("GLIMMERSTEIG_REPO") or str(home / "code/glimmersteig")
        self.repo = Path(repo_raw).expanduser().resolve()
        self.env_file = Path(
            os.environ.get("GLIMMERSTEIG_ENV_FILE", str(home / ".config/ai/env.local"))
        ).expanduser()

        self.rembg_bin = os.environ.get("GLIMMERSTEIG_REMBG_BIN") or shutil.which("rembg") or str(home / ".local/bin/rembg")
        self.rembg_model_path = Path(
            os.environ.get(
                "REMBG_MODEL_PATH",
                str(home / ".local/share/rembg/models/birefnet-general/birefnet-general.onnx"),
            )
        ).expanduser()
        self.openbot_wake_bin = (
            os.environ.get("GLIMMERSTEIG_OPENBOT_WAKE_BIN")
            or shutil.which("openbot-wake")
            or str(home / ".local/bin/openbot-wake")
        )
        self.systemctl_bin = os.environ.get("GLIMMERSTEIG_SYSTEMCTL_BIN", "/usr/bin/systemctl")
        self.systemd_run_bin = os.environ.get("GLIMMERSTEIG_SYSTEMD_RUN_BIN", "/usr/bin/systemd-run")
        self.sudo_bin = os.environ.get("GLIMMERSTEIG_SUDO_BIN", "/usr/bin/sudo")
        self.kick_bin = os.environ.get("GLIMMERSTEIG_KICK_BIN", "/usr/local/bin/glimmersteig-sprites")
        self.service_name = os.environ.get("GLIMMERSTEIG_SERVICE_NAME", "glimmersteig-sprites.service")
        self.timer_name = os.environ.get("GLIMMERSTEIG_TIMER_NAME", "glimmersteig-sprites.timer")
        self.retry_unit = os.environ.get("GLIMMERSTEIG_RETRY_UNIT", "glimmersteig-sprites-retry")
        self.retry_interval = os.environ.get("GLIMMERSTEIG_RETRY_INTERVAL", "10m")
        self.max_defer_attempts = int(os.environ.get("GLIMMERSTEIG_MAX_DEFER_ATTEMPTS", "24"))
        self.poll_interval = float(os.environ.get("GLIMMERSTEIG_POLL_INTERVAL", "1.0"))
        self.cgroup_root = Path(os.environ.get("GLIMMERSTEIG_CGROUP_ROOT", "/sys/fs/cgroup"))

        sys_units = os.environ.get("GLIMMERSTEIG_SPRITES_CONFLICT_SYSTEM_UNITS", DEFAULT_CONFLICT_SYSTEM)
        usr_units = os.environ.get("GLIMMERSTEIG_SPRITES_CONFLICT_USER_UNITS", DEFAULT_CONFLICT_USER)
        self.conflict_system_units = [u.strip() for u in sys_units.split(",") if u.strip()]
        self.conflict_user_units = [u.strip() for u in usr_units.split(",") if u.strip()]

        self.wake_agent = (
            os.environ.get("GLIMMERSTEIG_SPRITES_WAKE_AGENT")
            or cfg.get("GLIMMERSTEIG_SPRITES_WAKE_AGENT")
            or ""
        ).strip()
        self.wake_routine = (
            os.environ.get("GLIMMERSTEIG_SPRITES_WAKE_ROUTINE")
            or cfg.get("GLIMMERSTEIG_SPRITES_WAKE_ROUTINE")
            or ""
        ).strip()

    def ensure_dirs(self) -> None:
        for d in (self.state_dir, self.queue_dir, self.running_dir, self.logs_dir, self.results_dir):
            d.mkdir(parents=True, exist_ok=True)
            os.chmod(d, 0o700)


def user_systemd_env() -> dict[str, str]:
    """Return environment targeting the user's real systemd --user bus (outside /run/openbot)."""
    env = os.environ.copy()
    uid = os.getuid()
    xdg = env.get("XDG_RUNTIME_DIR", "")
    if not xdg or xdg.startswith("/run/openbot"):
        env["XDG_RUNTIME_DIR"] = f"/run/user/{uid}"
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{uid}/bus"
    elif "DBUS_SESSION_BUS_ADDRESS" not in env:
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={xdg}/bus"
    return env


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def validate_run_id(run_id: str) -> str:
    if not NAME_RE.match(run_id):
        raise ValueError(f"Invalid run_id: {run_id!r}")
    return run_id


def validate_wake_fields(agent: str, routine: str, wait_id: str, no_wake: bool) -> None:
    if agent and not AGENT_RE.match(agent):
        raise ValueError(f"Invalid --wake-agent: {agent!r}")
    if routine and not UUID_RE.match(routine):
        raise ValueError(f"Invalid --wake-routine: {routine!r}")
    if wait_id and wait_id != "-" and not UUID_RE.match(wait_id):
        raise ValueError(f"Invalid --wake-wait: {wait_id!r}")
    if not no_wake and wait_id and wait_id != "-" and (not agent or not routine):
        raise ValueError("--wake-wait requires configured wake agent and routine (or --no-wake)")


def resolve_jobs_path(repo: Path, raw: str) -> Path:
    allowed_dir = (repo / "art/gen/ai").resolve()
    cand = Path(raw)
    resolved = (cand if cand.is_absolute() else (repo / cand)).resolve()
    if not resolved.is_relative_to(allowed_dir):
        raise ValueError(f"Job list must stay inside {allowed_dir}: {raw}")
    if resolved.suffix != ".json":
        raise ValueError(f"Job list must be a .json file: {raw}")
    if not resolved.is_file():
        raise ValueError(f"Job list not found: {resolved}")
    return resolved


def resolve_cut_paths(repo: Path, raw_src: str, raw_out: str | None) -> tuple[Path, Path]:
    allowed = ((repo / "art").resolve(), (repo / ".scratch").resolve())
    src_cand = Path(raw_src)
    src = (src_cand if src_cand.is_absolute() else (repo / src_cand)).resolve()
    if not any(src.is_relative_to(root) for root in allowed):
        raise ValueError(f"Cut source must stay inside art/ or .scratch/: {raw_src}")
    if not src.is_file():
        raise ValueError(f"Cut source not found: {src}")

    if raw_out:
        out_cand = Path(raw_out)
        out = (out_cand if out_cand.is_absolute() else (repo / out_cand)).resolve()
    else:
        out = src.with_suffix(".png").resolve()
    if not any(out.is_relative_to(root) for root in allowed):
        raise ValueError(f"Cut output must stay inside art/ or .scratch/: {out}")
    if out.suffix.lower() != ".png":
        raise ValueError(f"Cut output must end in .png: {out}")
    if out == src:
        raise ValueError("Cut output path must differ from source path")
    return src, out


def validate_bg_at(value: str | None) -> str | None:
    if value is not None and not BG_AT_RE.match(value):
        raise ValueError(f"Invalid --bg-at coordinates (expected X,Y): {value!r}")
    return value


def validate_ears_top(value: float | None) -> float | None:
    if value is not None and not (0.0 < value < 1.0):
        raise ValueError(f"--ears-top must be between 0 and 1 (exclusive): {value}")
    return value


def validate_prefix(value: str) -> str:
    if not PREFIX_RE.match(value):
        raise ValueError("Invalid --wake-prefix (allowed: up to 40 ASCII letters/digits/spaces/_:-)")
    return value


def make_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{os.getpid()}-{secrets.token_hex(3)}"


def systemctl_show_state(settings: Settings, unit: str, user_scope: bool) -> str:
    cmd = [settings.systemctl_bin]
    env = None
    if user_scope:
        cmd.append("--user")
        env = user_systemd_env()
    cmd.extend(["show", "-p", "ActiveState", "--value", unit])
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def check_conflicts(settings: Settings, mode: str, ignore_window: bool) -> str | None:
    for unit in settings.conflict_system_units:
        state = systemctl_show_state(settings, unit, user_scope=False)
        if state in BUSY_STATES:
            return f"conflicting system unit {unit} is {state}"
    for unit in settings.conflict_user_units:
        state = systemctl_show_state(settings, unit, user_scope=True)
        if state in BUSY_STATES:
            return f"conflicting user unit {unit} is {state}"
    if mode != "dry-run" and not ignore_window:
        hhmm = os.environ.get("GLIMMERSTEIG_NOW_HHMM") or datetime.now().strftime("%H:%M")
        if HANDOVER_START <= hhmm <= HANDOVER_END:
            return f"inside nightly handover margin ({HANDOVER_START}-{HANDOVER_END}, now {hhmm})"
    return None


def schedule_retry_timer(settings: Settings) -> tuple[bool, str]:
    env = user_systemd_env()
    timer_unit = f"{settings.retry_unit}.timer"
    svc_unit = f"{settings.retry_unit}.service"
    subprocess.run([settings.systemctl_bin, "--user", "stop", timer_unit], capture_output=True, env=env, check=False)
    subprocess.run(
        [settings.systemctl_bin, "--user", "reset-failed", timer_unit, svc_unit],
        capture_output=True,
        env=env,
        check=False,
    )
    proc = subprocess.run(
        [
            settings.systemd_run_bin,
            "--user",
            f"--unit={settings.retry_unit}",
            f"--on-active={settings.retry_interval}",
            "--timer-property=AccuracySec=30s",
            "--collect",
            settings.kick_bin,
            "kick",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode == 0:
        return True, (proc.stderr or proc.stdout).strip()
    return False, (proc.stderr or proc.stdout).strip()


def read_cgroup_info(settings: Settings) -> tuple[str, dict[str, str], Path | None]:
    rel = ""
    try:
        for line in Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines():
            if line.startswith("0::"):
                rel = line.split("::", 1)[1].strip()
                break
    except OSError:
        return "unknown", {}, None
    if not rel:
        return "unknown", {}, None
    cg_dir = settings.cgroup_root / rel.lstrip("/")
    metrics: dict[str, str] = {}
    for fname in ("memory.high", "memory.max", "memory.swap.max", "cpu.max"):
        try:
            metrics[fname] = (cg_dir / fname).read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return rel, metrics, cg_dir


def read_memory_peak(cg_dir: Path | None) -> int | None:
    if cg_dir is None:
        return None
    try:
        raw = (cg_dir / "memory.peak").read_text(encoding="utf-8").strip()
        return int(raw) if raw.isdigit() else None
    except OSError:
        return None


def invoke_wake(settings: Settings, job: dict[str, Any], status: str, exit_code: int, log_path: Path) -> int | None:
    if job.get("no_wake"):
        return None
    agent = str(job.get("wake_agent") or "")
    routine = str(job.get("wake_routine") or "")
    wait_id = str(job.get("wake_wait") or "-")
    if not agent or not routine:
        return None
    prefix_raw = str(job.get("wake_prefix") or "")
    prefix = f"{prefix_raw} " if prefix_raw and not prefix_raw.endswith(" ") else prefix_raw
    payload = f"{prefix}glimmersteig-sprites run={job['run_id']} status={status} exit={exit_code} log={log_path}"[:1000]
    proc = subprocess.run(
        [settings.openbot_wake_bin, agent, routine, wait_id, payload],
        capture_output=True,
        text=True,
        check=False,
    )
    with log_path.open("a", encoding="utf-8") as lf:
        lf.write(f"\n== openbot-wake exit={proc.returncode}\n")
        if proc.returncode != 0 and proc.stderr:
            lf.write(proc.stderr.strip()[:400] + "\n")
    return proc.returncode


def prune_old_files(directory: Path, suffix: str, keep: int = MAX_LOG_KEEP) -> None:
    files = sorted(directory.glob(f"*{suffix}"), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in files[keep:]:
        stale.unlink(missing_ok=True)


def run_dry_check(settings: Settings, log_fh: Any) -> int:
    checks: list[tuple[str, bool, str]] = []
    batch_py = settings.repo / "art/gen/ai/batch.py"
    key_py = settings.repo / "art/gen/ai/key.py"
    checks.append(("batch.py", batch_py.is_file(), str(batch_py)))
    checks.append(("key.py", key_py.is_file(), str(key_py)))

    rembg_ok = os.access(settings.rembg_bin, os.X_OK)
    checks.append(("rembg_bin", rembg_ok, settings.rembg_bin))
    checks.append(("birefnet_model", settings.rembg_model_path.is_file(), str(settings.rembg_model_path)))

    env_readable = settings.env_file.is_file() and os.access(settings.env_file, os.R_OK)
    found_count = 0
    if env_readable:
        parsed = parse_env_file(settings.env_file, set(ALLOWED_ENV_KEYS))
        found_count = sum(1 for k in ALLOWED_ENV_KEYS if parsed.get(k))
    checks.append(("env_local_tokens", env_readable and found_count == len(ALLOWED_ENV_KEYS), f"{found_count}/{len(ALLOWED_ENV_KEYS)} present"))

    all_ok = True
    for name, ok, detail in checks:
        log_fh.write(f"check {name}: {'OK' if ok else 'FAIL'} ({detail})\n")
        if not ok:
            all_ok = False
    return 0 if all_ok else 1


def run_batch_job(settings: Settings, job: dict[str, Any], log_fh: Any) -> int:
    jobs_path = resolve_jobs_path(settings.repo, str(job["jobs_file"]))
    rel_jobs = str(jobs_path.relative_to(settings.repo))
    cmd = [sys.executable, str(settings.repo / "art/gen/ai/batch.py"), rel_jobs]
    if job.get("draft"):
        cmd.append("--draft")
    if job.get("provider"):
        cmd.extend(["--provider", str(job["provider"])])
    only = job.get("only") or []
    if only:
        cmd.append("--only")
        cmd.extend(str(item) for item in only)

    child_env = os.environ.copy()
    child_env.update(parse_env_file(settings.env_file, set(ALLOWED_ENV_KEYS)))
    log_fh.write(f"exec cwd={settings.repo} cmd={json.dumps(cmd)}\n")
    log_fh.flush()
    proc = subprocess.run(cmd, cwd=str(settings.repo), env=child_env, stdout=log_fh, stderr=subprocess.STDOUT, check=False)
    return proc.returncode


def run_cut_job(settings: Settings, job: dict[str, Any], log_fh: Any) -> int:
    src, out = resolve_cut_paths(settings.repo, str(job["src"]), job.get("out"))
    out.parent.mkdir(parents=True, exist_ok=True)
    rembg_cmd = [settings.rembg_bin, "i", "-m", "birefnet-general", str(src), str(out)]
    log_fh.write(f"exec {json.dumps(rembg_cmd)}\n")
    log_fh.flush()
    rc = subprocess.run(rembg_cmd, cwd=str(settings.repo), stdout=log_fh, stderr=subprocess.STDOUT, check=False).returncode
    if rc != 0:
        return rc

    key_cmd = [sys.executable, str(settings.repo / "art/gen/ai/key.py"), str(src), str(out)]
    if job.get("layer"):
        key_cmd.extend(["--haze", "--pockets"])
    if job.get("bg_at"):
        key_cmd.extend(["--bg-at", str(job["bg_at"])])
    log_fh.write(f"exec {json.dumps(key_cmd)}\n")
    log_fh.flush()
    rc = subprocess.run(key_cmd, cwd=str(settings.repo), stdout=log_fh, stderr=subprocess.STDOUT, check=False).returncode
    if rc != 0:
        return rc

    if job.get("ears_top") is not None:
        ears_cmd = [sys.executable, str(settings.repo / "art/gen/ai/ears.py"), str(out), "--top", str(job["ears_top"])]
        log_fh.write(f"exec {json.dumps(ears_cmd)}\n")
        log_fh.flush()
        rc = subprocess.run(ears_cmd, cwd=str(settings.repo), stdout=log_fh, stderr=subprocess.STDOUT, check=False).returncode
    return rc


def execute_job(settings: Settings, qfile: Path, job: dict[str, Any]) -> tuple[str, bool]:
    """Execute or defer one queued job. Returns (status, stop_queue)."""
    run_id = validate_run_id(str(job["run_id"]))
    mode = str(job["mode"])
    log_path = settings.logs_dir / f"{run_id}.log"
    result_path = settings.results_dir / f"{run_id}.json"

    conflict = check_conflicts(settings, mode, bool(job.get("ignore_window")))
    if conflict:
        attempts = int(job.get("attempts", 0))
        with log_path.open("a", encoding="utf-8") as lf:
            lf.write(f"== {datetime.now(timezone.utc).isoformat()} deferred (attempt {attempts + 1}): {conflict}\n")
        if job.get("defer", True) and attempts < settings.max_defer_attempts:
            job["attempts"] = attempts + 1
            job["last_deferred_at"] = datetime.now(timezone.utc).isoformat()
            job["last_defer_reason"] = conflict
            atomic_write_json(qfile, job)
            ok, msg = schedule_retry_timer(settings)
            if ok:
                with log_path.open("a", encoding="utf-8") as lf:
                    lf.write(f"scheduled {settings.retry_unit}.timer ({settings.retry_interval}) {msg}\n")
                return "deferred_requeued", True
            with log_path.open("a", encoding="utf-8") as lf:
                lf.write(f"failed to schedule retry timer: {msg}\n")
            conflict = f"{conflict}; retry timer failed: {msg}"

        qfile.unlink(missing_ok=True)
        now = datetime.now(timezone.utc).isoformat()
        result_data: dict[str, Any] = {
            "run_id": run_id,
            "mode": mode,
            "status": "deferred",
            "exit_code": 75,
            "log": str(log_path),
            "started_at": now,
            "finished_at": now,
            "cgroup": None,
            "memory_peak_bytes": None,
            "wake_rc": None,
            "note": conflict,
        }
        atomic_write_json(result_path, result_data)
        wake_rc = invoke_wake(settings, job, "deferred", 75, log_path)
        if wake_rc is not None:
            result_data["wake_rc"] = wake_rc
            atomic_write_json(result_path, result_data)
        prune_old_files(settings.logs_dir, ".log")
        prune_old_files(settings.results_dir, ".json")
        return "deferred", True

    rfile = settings.running_dir / qfile.name
    os.replace(qfile, rfile)
    started_at = datetime.now(timezone.utc).isoformat()
    cg_rel, cg_limits, cg_dir = read_cgroup_info(settings)
    try:
        nice_val = os.nice(0)
    except OSError:
        nice_val = 0

    rc = 1
    note = ""
    try:
        with os.fdopen(os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as lf:
            lf.write(f"== start {started_at} run_id={run_id} mode={mode}\n")
            lf.write(f"cgroup={cg_rel} nice={nice_val} limits={json.dumps(cg_limits)}\n")
            lf.flush()
            if mode == "dry-run":
                rc = run_dry_check(settings, lf)
            elif mode == "batch":
                rc = run_batch_job(settings, job, lf)
            elif mode == "cut":
                rc = run_cut_job(settings, job, lf)
            else:
                lf.write(f"unknown mode: {mode}\n")
                note = f"unknown mode: {mode}"
                rc = 2
    except Exception as exc:
        note = str(exc)
        with log_path.open("a", encoding="utf-8") as lf:
            lf.write(f"ERROR: {exc}\n")
        rc = 1
    finally:
        rfile.unlink(missing_ok=True)

    finished_at = datetime.now(timezone.utc).isoformat()
    mem_peak = read_memory_peak(cg_dir)
    if mode == "batch" and rc == 2:
        status = "quota"
    elif rc == 0:
        status = "ok"
    else:
        status = "failed"

    with log_path.open("a", encoding="utf-8") as lf:
        peak_str = f"{mem_peak} bytes ({mem_peak / (1024 * 1024):.1f} MiB)" if mem_peak is not None else "unavailable"
        lf.write(f"== finish {finished_at} status={status} exit={rc} memory_peak={peak_str}\n")

    result_data = {
        "run_id": run_id,
        "mode": mode,
        "status": status,
        "exit_code": rc,
        "log": str(log_path),
        "started_at": started_at,
        "finished_at": finished_at,
        "cgroup": cg_rel,
        "memory_peak_bytes": mem_peak,
        "wake_rc": None,
        "note": note,
    }
    atomic_write_json(result_path, result_data)
    wake_rc = invoke_wake(settings, job, status, rc, log_path)
    if wake_rc is not None:
        result_data["wake_rc"] = wake_rc
        atomic_write_json(result_path, result_data)
    prune_old_files(settings.logs_dir, ".log")
    prune_old_files(settings.results_dir, ".json")
    return status, False


def cmd_service_run(settings: Settings) -> int:
    settings.ensure_dirs()
    lock_fd = os.open(settings.lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("glimmersteig-sprites: already locked; exiting", file=sys.stderr)
            return 0

        os.write(lock_fd, f"{os.getpid()}\n".encode())
        any_failed = False
        ran_any = False
        while True:
            queued = sorted(settings.queue_dir.glob("*.json"))
            if not queued:
                if not ran_any:
                    print("glimmersteig-sprites: queue empty; idle")
                break
            ran_any = True
            qfile = queued[0]
            try:
                job = json.loads(qfile.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(f"glimmersteig-sprites: corrupt queue entry {qfile.name}: {exc}", file=sys.stderr)
                qfile.unlink(missing_ok=True)
                any_failed = True
                continue
            status, stop_queue = execute_job(settings, qfile, job)
            if status == "failed":
                any_failed = True
            if stop_queue:
                break
        return 1 if any_failed else 0
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def start_systemd_service(settings: Settings) -> tuple[int, str]:
    cmd: list[str] = []
    if settings.sudo_bin:
        cmd.extend([settings.sudo_bin, "-n"])
    cmd.extend([settings.systemctl_bin, "start", "--no-block", settings.service_name])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return proc.returncode, (proc.stderr or proc.stdout).strip()


def cmd_kick(settings: Settings) -> int:
    settings.ensure_dirs()
    if not any(settings.queue_dir.glob("*.json")):
        return 0
    rc, msg = start_systemd_service(settings)
    if rc != 0:
        print(f"glimmersteig-sprites kick failed ({rc}): {msg}", file=sys.stderr)
    return rc


def cmd_enqueue(settings: Settings, job: dict[str, Any], wait: bool, wait_timeout: int) -> int:
    settings.ensure_dirs()
    run_id = str(job["run_id"])
    qfile = settings.queue_dir / f"{run_id}.json"
    rfile = settings.running_dir / f"{run_id}.json"
    resfile = settings.results_dir / f"{run_id}.json"
    log_path = settings.logs_dir / f"{run_id}.log"

    atomic_write_json(qfile, job)
    rc, msg = start_systemd_service(settings)
    if rc != 0:
        qfile.unlink(missing_ok=True)
        print(f"Failed to start {settings.service_name}: {msg}", file=sys.stderr)
        return rc

    if not wait:
        print(
            json.dumps(
                {
                    "run_id": run_id,
                    "status": "queued",
                    "log": str(log_path),
                    "result": str(resfile),
                }
            )
        )
        return 0

    deadline = time.monotonic() + wait_timeout
    started_wait = time.monotonic()
    while time.monotonic() < deadline:
        if resfile.is_file():
            try:
                data = json.loads(resfile.read_text(encoding="utf-8"))
                print(json.dumps(data, ensure_ascii=False))
                return int(data.get("exit_code", 1))
            except ValueError:
                pass
        elapsed = time.monotonic() - started_wait
        if elapsed >= 5.0 and not rfile.exists() and not resfile.exists():
            svc_state = systemctl_show_state(settings, settings.service_name, user_scope=False)
            retry_state = systemctl_show_state(settings, f"{settings.retry_unit}.timer", user_scope=True)
            if not qfile.exists() and svc_state in ("inactive", "failed", ""):
                print(f"Run {run_id} disappeared before producing a result (service={svc_state})", file=sys.stderr)
                return 1
            if qfile.exists() and svc_state == "failed" and retry_state not in BUSY_STATES:
                print(f"{settings.service_name} failed before completing {run_id}", file=sys.stderr)
                return 1
        time.sleep(settings.poll_interval)

    print(f"Timed out waiting for run {run_id} after {wait_timeout} s", file=sys.stderr)
    return 124


def cmd_status(settings: Settings, run_id: str | None) -> int:
    settings.ensure_dirs()
    lock_held = False
    if settings.lock_file.exists():
        fd = os.open(settings.lock_file, os.O_RDONLY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError:
                lock_held = True
        finally:
            os.close(fd)

    queued = [p.stem for p in sorted(settings.queue_dir.glob("*.json"))]
    running = [p.stem for p in sorted(settings.running_dir.glob("*.json"))]

    result_obj: dict[str, Any] | None = None
    if run_id:
        validate_run_id(run_id)
        rp = settings.results_dir / f"{run_id}.json"
        if rp.is_file():
            result_obj = json.loads(rp.read_text(encoding="utf-8"))
    else:
        results = sorted(settings.results_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if results:
            result_obj = json.loads(results[0].read_text(encoding="utf-8"))

    svc_proc = subprocess.run(
        [settings.systemctl_bin, "show", "-p", "ActiveState", "-p", "SubState", "-p", "Result", settings.service_name],
        capture_output=True,
        text=True,
        check=False,
    )
    svc_info: dict[str, str] = {}
    for line in svc_proc.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            svc_info[k] = v

    timer_enabled = subprocess.run(
        [settings.systemctl_bin, "is-enabled", settings.timer_name], capture_output=True, text=True, check=False
    ).stdout.strip()
    timer_active = subprocess.run(
        [settings.systemctl_bin, "is-active", settings.timer_name], capture_output=True, text=True, check=False
    ).stdout.strip()

    payload = {
        "service": svc_info,
        "timer": {"name": settings.timer_name, "enabled": timer_enabled or "unknown", "active": timer_active or "unknown"},
        "lock_held": lock_held,
        "queued_count": len(queued),
        "queued": queued,
        "running": running,
        "result": result_obj,
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def add_common_job_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--wait", action="store_true", help="Wait for completion and print result JSON")
    p.add_argument("--wait-timeout", type=int, default=7200, help="Timeout in seconds for --wait (default 7200)")
    defer_group = p.add_mutually_exclusive_group()
    defer_group.add_argument("--defer", action="store_true", default=None, help="Requeue with retry timer when blocked")
    defer_group.add_argument("--no-defer", action="store_false", dest="defer", help="Return deferred (75) instead of requeueing")
    p.add_argument("--ignore-window", action="store_true", help="Skip the 01:55-02:02 pre-backup margin check")
    p.add_argument("--wake-agent", default=None, help="Override OpenBot wake agentId")
    p.add_argument("--wake-routine", default=None, help="Override OpenBot wake routineId")
    p.add_argument("--wake-wait", default="-", help="OpenBot waitId to continue ('-' for none)")
    p.add_argument("--no-wake", action="store_true", help="Do not call openbot-wake on finish")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="glimmersteig-sprites", description="Off-OpenBot Glimmersteig sprite runner")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_batch = sub.add_parser("batch", help="Run art/gen/ai/batch.py inside glimmersteig-sprites.service")
    p_batch.add_argument("jobs_file", help="Path to job JSON under art/gen/ai/")
    p_batch.add_argument("--provider", choices=("cloudflare", "hf"), default="cloudflare")
    p_batch.add_argument("--draft", action="store_true")
    p_batch.add_argument("--only", nargs="+", default=[], help="Restrict to named outputs")
    add_common_job_flags(p_batch)

    p_cut = sub.add_parser("cut", help="Run rembg + key.py (+ optional ears.py) on one image")
    p_cut.add_argument("src", help="Source image under art/ or .scratch/")
    p_cut.add_argument("--out", default=None, help="Output PNG path under art/ or .scratch/")
    p_cut.add_argument("--layer", action="store_true", help="Pass --haze --pockets to key.py")
    p_cut.add_argument("--bg-at", default=None, help="Pass --bg-at X,Y to key.py")
    p_cut.add_argument("--ears-top", type=float, default=None, help="Run ears.py --top FLOAT after key.py")
    add_common_job_flags(p_cut)

    p_dry = sub.add_parser("dry-run", help="Verify unit cgroup, rembg model, and tokens without generating")
    p_dry.add_argument("--wake-prefix", default="", help="Optional prefix for wake payload (e.g. wake-test)")
    add_common_job_flags(p_dry)

    p_status = sub.add_parser("status", help="Show service, timer, queue, and latest result JSON")
    p_status.add_argument("--run-id", default=None, help="Read a specific run result")

    sub.add_parser("kick", help="Start the service if queued jobs are waiting")
    sub.add_parser("service-run", help="Internal entrypoint invoked by glimmersteig-sprites.service")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings()

    try:
        if args.cmd == "service-run":
            return cmd_service_run(settings)
        if args.cmd == "kick":
            return cmd_kick(settings)
        if args.cmd == "status":
            return cmd_status(settings, args.run_id)

        if args.wait_timeout < 1:
            raise ValueError("--wait-timeout must be >= 1")
        wake_agent = settings.wake_agent if args.wake_agent is None else args.wake_agent
        wake_routine = settings.wake_routine if args.wake_routine is None else args.wake_routine
        validate_wake_fields(wake_agent, wake_routine, args.wake_wait, args.no_wake)

        defer = (not args.wait) if args.defer is None else bool(args.defer)
        base_job: dict[str, Any] = {
            "run_id": make_run_id(),
            "mode": args.cmd,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "attempts": 0,
            "defer": defer,
            "ignore_window": bool(args.ignore_window),
            "wake_agent": wake_agent,
            "wake_routine": wake_routine,
            "wake_wait": args.wake_wait,
            "no_wake": bool(args.no_wake),
        }

        if args.cmd == "batch":
            jobs_path = resolve_jobs_path(settings.repo, args.jobs_file)
            for item in args.only:
                if not NAME_RE.match(item):
                    raise ValueError(f"Invalid --only name: {item!r}")
            base_job.update(
                {
                    "jobs_file": str(jobs_path.relative_to(settings.repo)),
                    "provider": args.provider,
                    "draft": bool(args.draft),
                    "only": list(args.only),
                }
            )
        elif args.cmd == "cut":
            src, out = resolve_cut_paths(settings.repo, args.src, args.out)
            validate_bg_at(args.bg_at)
            validate_ears_top(args.ears_top)
            base_job.update(
                {
                    "src": str(src),
                    "out": str(out),
                    "layer": bool(args.layer),
                    "bg_at": args.bg_at,
                    "ears_top": args.ears_top,
                }
            )
        elif args.cmd == "dry-run":
            base_job["wake_prefix"] = validate_prefix(args.wake_prefix)

        return cmd_enqueue(settings, base_job, bool(args.wait), int(args.wait_timeout))
    except ValueError as exc:
        print(f"glimmersteig-sprites: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
