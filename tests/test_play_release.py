#!/usr/bin/python3
"""Tests for roles/ai_workstation/files/play-release.py.

Run: python3 -I tests/test_play_release.py
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "roles" / "ai_workstation" / "files" / "play-release.py"
spec = importlib.util.spec_from_file_location("play_release", SRC)
assert spec is not None and spec.loader is not None
pr = importlib.util.module_from_spec(spec)
sys.modules["play_release"] = pr
spec.loader.exec_module(pr)

FAKE_AGENT = "agent-00000000-0000-0000-0000-000000000001"
FAKE_ROUTINE = "00000000-0000-0000-0000-000000000002"
FAKE_WAIT = "00000000-0000-0000-0000-000000000003"


def write_exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    os.chmod(path, 0o755)


class PlayReleaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.code = self.root / "code"
        self.code.mkdir()
        self.state = self.root / "state"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.calls.mkdir()

        # Multi-app repo (npm scripts.play)
        self.multi = self.code / "lernspiele-trainer-android"
        (self.multi / "play").mkdir(parents=True)
        (self.multi / "package.json").write_text(
            json.dumps({"name": "lernspiele-trainer-android", "scripts": {"play": "bash kit/scripts/play-release.sh"}}),
            encoding="utf-8",
        )
        (self.multi / "play/release.json").write_text(
            json.dumps(
                {
                    "lernspiele-kids": {"package": "org.aufner.lernspiele.kids", "track": "production"},
                    "lernspiele-teens": {"package": "org.aufner.lernspiele.teens", "track": "production"},
                }
            ),
            encoding="utf-8",
        )

        # Single-app repo (npm scripts.play)
        self.single = self.code / "venomous-snake-android"
        (self.single / "play").mkdir(parents=True)
        (self.single / "package.json").write_text(
            json.dumps({"name": "venomous-snake-android", "scripts": {"play": "bash kit/scripts/play-release.sh"}}),
            encoding="utf-8",
        )
        (self.single / "play/release.json").write_text(
            json.dumps({"venomous-snake": {"package": "org.aufner.lernspiele.snake", "track": "production"}}),
            encoding="utf-8",
        )

        # Native scripts/play.sh repo (Taktfunke)
        self.native = self.code / "taktfunke-android"
        (self.native / "play").mkdir(parents=True)
        (self.native / "scripts").mkdir(parents=True)
        (self.native / "play/release.json").write_text(
            json.dumps({"taktfunke": {"package": "org.aufner.taktfunke", "track": "production"}}),
            encoding="utf-8",
        )
        write_exe(self.native / "scripts/play.sh", "#!/usr/bin/env bash\necho native\n")

        # Fake cgroup outside openbot.service with 5500M memory.max
        self.cg_root = self.root / "cgroup"
        cg_rel = self._read_self_cgroup_rel() or "/test.slice/play-release.service"
        self.cg_dir = self.cg_root / cg_rel.lstrip("/")
        self.cg_dir.mkdir(parents=True, exist_ok=True)
        if "openbot.service" in cg_rel:
            # Test runs inside openbot.service; dry-run check verifies openbot.service exclusion cleanly
            pass
        (self.cg_dir / "memory.max").write_text(str(5500 * 1024 * 1024), encoding="utf-8")
        (self.cg_dir / "memory.peak").write_text("3456789012\n", encoding="utf-8")

        self.android_home = self.root / "android-sdk"
        write_exe(self.android_home / "platform-tools/adb", "#!/usr/bin/env bash\nexit 0\n")
        write_exe(self.android_home / "emulator/emulator", "#!/usr/bin/env bash\nexit 0\n")

        self.kvm = self.root / "kvm"
        self.kvm.write_text("", encoding="utf-8")
        os.chmod(self.kvm, 0o666)

        self.play_key = self.root / "play-publisher.json"
        self.play_key.write_text('{"type":"service_account"}\n', encoding="utf-8")
        self.publish_env = self.root / "play-publish.env"
        self.publish_env.write_text(f"PLAY_KEY={self.play_key}\nPLAY_SA=play-publisher@example.invalid\n", encoding="utf-8")

        self.config_env = self.root / "config.env"
        self.config_env.write_text(
            f"PLAY_RELEASE_CODE_DIR={self.code}\n"
            f"PLAY_RELEASE_WAKE_AGENT={FAKE_AGENT}\n"
            f"PLAY_RELEASE_WAKE_ROUTINE={FAKE_ROUTINE}\n",
            encoding="utf-8",
        )

        write_exe(
            self.bin / "npm",
            f"#!/usr/bin/env python3\nimport json, os, sys\nopen('{self.calls}/npm.json','w').write(json.dumps({{'cwd': os.getcwd(), 'argv': sys.argv[1:]}}))\n"
            "out = os.environ.get('STUB_PLAY_STDOUT', '')\nif out: print(out)\n"
            "err = os.environ.get('STUB_PLAY_STDERR', '')\nif err: print(err, file=sys.stderr)\n"
            "sys.exit(int(os.environ.get('STUB_PLAY_RC', '0')))\n",
        )
        write_exe(self.bin / "node", "#!/usr/bin/env bash\nexit 0\n")
        write_exe(
            self.bin / "bash",
            f"#!/usr/bin/env python3\nimport json, os, sys\nopen('{self.calls}/bash.json','w').write(json.dumps({{'cwd': os.getcwd(), 'argv': sys.argv[1:]}}))\n"
            "out = os.environ.get('STUB_PLAY_STDOUT', '')\nif out: print(out)\n"
            "sys.exit(int(os.environ.get('STUB_PLAY_RC', '0')))\n",
        )
        write_exe(
            self.bin / "openbot-wake",
            f"#!/usr/bin/env python3\nimport json, sys\nopen('{self.calls}/wake.json','w').write(json.dumps(sys.argv[1:]))\n",
        )
        write_exe(
            self.bin / "systemctl",
            "#!/usr/bin/env python3\nimport os, sys\n"
            "if 'show' in sys.argv:\n"
            "    unit = sys.argv[-1]\n"
            "    print('activating' if unit == os.environ.get('STUB_BUSY_UNIT') else 'inactive')\n",
        )
        write_exe(
            self.bin / "systemd-run",
            f"#!/usr/bin/env python3\nimport json, sys\nopen('{self.calls}/systemd-run.json','w').write(json.dumps(sys.argv[1:]))\n",
        )
        write_exe(
            self.bin / "sudo",
            f"#!/usr/bin/env python3\nimport json, sys\nopen('{self.calls}/sudo.json','w').write(json.dumps(sys.argv[1:]))\n",
        )

        self.saved_env = os.environ.copy()
        os.environ.update(
            {
                "PLAY_RELEASE_CONFIG_FILE": str(self.config_env),
                "PLAY_RELEASE_STATE_DIR": str(self.state),
                "PLAY_RELEASE_CODE_DIR": str(self.code),
                "PLAY_RELEASE_ANDROID_HOME": str(self.android_home),
                "PLAY_RELEASE_PUBLISH_ENV": str(self.publish_env),
                "PLAY_RELEASE_KVM_DEVICE": str(self.kvm),
                "PLAY_RELEASE_NODE_BIN": str(self.bin / "node"),
                "PLAY_RELEASE_NPM_BIN": str(self.bin / "npm"),
                "PLAY_RELEASE_BASH_BIN": str(self.bin / "bash"),
                "PLAY_RELEASE_OPENBOT_WAKE_BIN": str(self.bin / "openbot-wake"),
                "PLAY_RELEASE_SYSTEMCTL_BIN": str(self.bin / "systemctl"),
                "PLAY_RELEASE_SYSTEMD_RUN_BIN": str(self.bin / "systemd-run"),
                "PLAY_RELEASE_SUDO_BIN": str(self.bin / "sudo"),
                "PLAY_RELEASE_CGROUP_ROOT": str(self.cg_root),
                "PLAY_RELEASE_NOW_HHMM": "12:00",
                "PLAY_RELEASE_POLL_INTERVAL": "0.05",
            }
        )

    @staticmethod
    def _read_self_cgroup_rel() -> str:
        try:
            for line in Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines():
                if line.startswith("0::"):
                    return line.split("::", 1)[1].strip()
        except OSError:
            pass
        return ""

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self.saved_env)
        self.tmp.cleanup()

    def test_repo_and_app_validation(self) -> None:
        # Outside code_dir / traversal / non-android name rejected
        for bad_repo in ("../evil-android", "not-android", "foo/bar-android", "missing-android"):
            with self.assertRaises(ValueError):
                pr.resolve_repo_and_app(self.code, bad_repo, None)

        # Symlink escaping code_dir rejected
        outside = self.root / "outside-android"
        (outside / "play").mkdir(parents=True)
        (outside / "play/release.json").write_text('{"x":{}}', encoding="utf-8")
        (self.code / "escape-android").symlink_to(outside)
        with self.assertRaises(ValueError):
            pr.resolve_repo_and_app(self.code, "escape-android", None)

        # Multi-app requires --app
        with self.assertRaises(ValueError):
            pr.resolve_repo_and_app(self.code, "lernspiele-trainer-android", None)
        with self.assertRaises(ValueError):
            pr.resolve_repo_and_app(self.code, "lernspiele-trainer-android", "unknown")
        repo, app = pr.resolve_repo_and_app(self.code, "lernspiele-trainer-android", "lernspiele-kids")
        self.assertEqual(repo, self.multi.resolve())
        self.assertEqual(app, "lernspiele-kids")

        # Single-app auto-resolves
        repo_s, app_s = pr.resolve_repo_and_app(self.code, "venomous-snake-android", None)
        self.assertEqual(repo_s, self.single.resolve())
        self.assertEqual(app_s, "venomous-snake")

        # Step and flag allowlists
        self.assertEqual(pr.main(["run", "status", "--repo", "lernspiele-trainer-android"]), 2)
        self.assertEqual(pr.main(["run", "release", "--repo", "bad"]), 2)
        with self.assertRaises(ValueError):
            pr.build_play_command(pr.Settings(), self.single, "promote", "venomous-snake", [])
        with self.assertRaises(ValueError):
            pr.build_play_command(pr.Settings(), self.single, "release", "venomous-snake", ["--track"])

    def test_command_builder_npm_and_native_play_sh(self) -> None:
        s = pr.Settings()
        cmd_npm = pr.build_play_command(s, self.multi, "release", "lernspiele-teens", ["--dry-run"])
        self.assertEqual(cmd_npm, [str(self.bin / "npm"), "run", "play", "--", "release", "lernspiele-teens", "--dry-run"])

        cmd_sh = pr.build_play_command(s, self.native, "check", "taktfunke", ["--offline"])
        self.assertEqual(cmd_sh, [str(self.bin / "bash"), "scripts/play.sh", "check", "taktfunke", "--offline"])

    def test_flock_prevents_concurrent_service_run(self) -> None:
        s = pr.Settings()
        s.ensure_dirs()
        fd = os.open(s.lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(pr.main(["service-run"]), 0)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def test_conflict_defers_with_retry_timer_and_no_defer_wakes(self) -> None:
        os.environ["STUB_BUSY_UNIT"] = "glimmersteig-sprites.service"
        self.assertEqual(pr.main(["run", "release", "--repo", "venomous-snake-android"]), 0)
        s = pr.Settings()
        qfiles = list(s.queue_dir.glob("*.json"))
        self.assertEqual(len(qfiles), 1)

        self.assertEqual(pr.main(["service-run"]), 0)
        job = json.loads(qfiles[0].read_text(encoding="utf-8"))
        self.assertEqual(job["attempts"], 1)
        sr_args = json.loads((self.calls / "systemd-run.json").read_text(encoding="utf-8"))
        self.assertIn("--on-active=10m", sr_args)
        self.assertIn("--unit=play-release-retry", sr_args)
        self.assertIn("kick", sr_args)
        qfiles[0].unlink()

        os.environ["STUB_BUSY_UNIT"] = "topgrade-nightly.service"
        self.assertEqual(
            pr.main(["run", "release", "--repo", "venomous-snake-android", "--no-defer", "--wake-wait", FAKE_WAIT]),
            0,
        )
        self.assertEqual(pr.main(["service-run"]), 0)
        res = json.loads(next(s.results_dir.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "deferred")
        self.assertEqual(res["exit_code"], 75)
        wake_args = json.loads((self.calls / "wake.json").read_text(encoding="utf-8"))
        self.assertEqual(wake_args[:3], [FAKE_AGENT, FAKE_ROUTINE, FAKE_WAIT])
        self.assertIn("status=deferred exit=75", wake_args[3])

    def test_handover_window_and_silent_wake_skip_when_routine_empty(self) -> None:
        self.config_env.write_text(f"PLAY_RELEASE_CODE_DIR={self.code}\nPLAY_RELEASE_WAKE_AGENT={FAKE_AGENT}\n", encoding="utf-8")
        os.environ["PLAY_RELEASE_NOW_HHMM"] = "01:58"
        self.assertEqual(pr.main(["run", "check", "--repo", "venomous-snake-android", "--no-defer"]), 0)
        self.assertEqual(pr.main(["service-run"]), 0)
        s = pr.Settings()
        res = json.loads(next(s.results_dir.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "deferred")
        self.assertIsNone(res["wake_rc"])
        self.assertFalse((self.calls / "wake.json").exists())

        # --wake-wait != '-' requires a wake routine
        self.assertEqual(pr.main(["run", "check", "--repo", "venomous-snake-android", "--wake-wait", FAKE_WAIT]), 2)

    def test_run_release_success_parses_log_and_wakes(self) -> None:
        os.environ["STUB_PLAY_STDOUT"] = (
            "lernspiele-kids 1.0.5, versionCode 1000005\n"
            "play-release: lernspiele-kids 1.0.5 (versionCode 1000005) von Play übernommen (Track production)\n"
        )
        os.environ["STUB_PLAY_RC"] = "0"
        self.assertEqual(
            pr.main(["run", "release", "--repo", "lernspiele-trainer-android", "--app", "lernspiele-kids", "--dry-run"]),
            0,
        )
        self.assertEqual(pr.main(["service-run"]), 0)

        npm_call = json.loads((self.calls / "npm.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(npm_call["cwd"]), self.multi.resolve())
        self.assertEqual(npm_call["argv"], ["run", "play", "--", "release", "lernspiele-kids", "--dry-run"])

        s = pr.Settings()
        res = json.loads(next(s.results_dir.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["version"], "1.0.5")
        self.assertEqual(res["version_code"], 1000005)
        self.assertEqual(res["track"], "production")
        self.assertTrue(res["play_accepted"])
        self.assertEqual(res["memory_peak_bytes"], 3456789012)

        wake_args = json.loads((self.calls / "wake.json").read_text(encoding="utf-8"))
        self.assertIn("repo=lernspiele-trainer-android app=lernspiele-kids step=release status=ok exit=0 code=1000005 track=production accepted=true", wake_args[3])

    def test_run_release_failure_parses_fehlgeschlagen(self) -> None:
        os.environ["STUB_PLAY_STDOUT"] = "venomous-snake 1.0.5, versionCode 1000005\n"
        os.environ["STUB_PLAY_STDERR"] = (
            "play-release: release venomous-snake 1.0.5 (versionCode 1000005) FEHLGESCHLAGEN (exit 1): nicht veröffentlicht, keinen Tag setzen.\n"
        )
        os.environ["STUB_PLAY_RC"] = "1"
        self.assertEqual(pr.main(["run", "release", "--repo", "venomous-snake-android", "--no-wake"]), 0)
        self.assertEqual(pr.main(["service-run"]), 1)

        s = pr.Settings()
        res = json.loads(next(s.results_dir.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["exit_code"], 1)
        self.assertEqual(res["version"], "1.0.5")
        self.assertEqual(res["version_code"], 1000005)
        self.assertFalse(res["play_accepted"])

    def test_status_and_native_play_sh_execution(self) -> None:
        self.assertEqual(pr.main(["run", "status", "--repo", "taktfunke-android", "--no-wake"]), 0)
        self.assertEqual(pr.main(["service-run"]), 0)
        bash_call = json.loads((self.calls / "bash.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(bash_call["cwd"]), self.native.resolve())
        self.assertEqual(bash_call["argv"], ["scripts/play.sh", "status", "taktfunke"])
        self.assertEqual(pr.main(["status"]), 0)

    def test_dry_run_checks(self) -> None:
        with mock.patch.object(
            pr,
            "read_cgroup_info",
            return_value=("/system.slice/play-release.service", {"memory.max": str(5500 * 1024 * 1024)}, self.cg_dir),
        ):
            self.assertEqual(pr.main(["dry-run", "--wake-prefix", "wake-test"]), 0)
            self.assertEqual(pr.main(["service-run"]), 0)
        s = pr.Settings()
        res = json.loads(next(s.results_dir.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["mode"], "dry-run")
        wake_args = json.loads((self.calls / "wake.json").read_text(encoding="utf-8"))
        self.assertTrue(wake_args[3].startswith("wake-test play-release "))


if __name__ == "__main__":
    unittest.main(verbosity=2)
