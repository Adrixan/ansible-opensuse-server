#!/usr/bin/python3
"""Tests for roles/ai_workstation/files/glimmersteig-sprites.py.

Run: python3 -I tests/test_glimmersteig_sprites.py
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "roles" / "ai_workstation" / "files" / "glimmersteig-sprites.py"
spec = importlib.util.spec_from_file_location("glimmersteig_sprites", SRC)
assert spec is not None and spec.loader is not None
gs = importlib.util.module_from_spec(spec)
sys.modules["glimmersteig_sprites"] = gs
spec.loader.exec_module(gs)

FAKE_AGENT = "agent-00000000-0000-0000-0000-000000000001"
FAKE_ROUTINE = "00000000-0000-0000-0000-000000000002"
FAKE_WAIT = "00000000-0000-0000-0000-000000000003"


def write_exe(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    os.chmod(path, 0o755)


class GlimmersteigSpritesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "glimmersteig"
        (self.repo / "art/gen/ai").mkdir(parents=True)
        (self.repo / "art/painted/region1").mkdir(parents=True)
        (self.repo / ".scratch").mkdir(parents=True)
        self.state = self.root / "state"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.calls.mkdir()

        self.config_env = self.root / "config.env"
        self.config_env.write_text(
            f"GLIMMERSTEIG_REPO={self.repo}\n"
            f"GLIMMERSTEIG_SPRITES_WAKE_AGENT={FAKE_AGENT}\n"
            f"GLIMMERSTEIG_SPRITES_WAKE_ROUTINE={FAKE_ROUTINE}\n",
            encoding="utf-8",
        )
        self.env_local = self.root / "env.local"
        self.env_local.write_text(
            "# comment\n"
            "export CLOUDFLARE_WORKERS_AI_TOKEN='cf-tok-secret'\n"
            'CLOUDFLARE_WORKERS_AI_ACCOUNT_ID="cf-acct-secret"\n'
            "export HF_ZEROGPU_TOKEN='hf-tok-secret'\n"
            "UNRELATED_SECRET=$(touch /tmp/should-never-run)\n",
            encoding="utf-8",
        )
        self.model = self.root / "birefnet-general.onnx"
        self.model.write_bytes(b"fake-onnx")

        (self.repo / "art/gen/ai/test-jobs.json").write_text('{"jobs":[]}\n', encoding="utf-8")
        (self.repo / "art/painted/region1/sample.jpg").write_bytes(b"fake-jpg")

        # Default stubs
        write_exe(
            self.repo / "art/gen/ai/batch.py",
            f"#!/usr/bin/env python3\nimport json, os, sys\nopen('{self.calls}/batch.json','w').write(json.dumps({{'argv': sys.argv[1:], 'cf': os.environ.get('CLOUDFLARE_WORKERS_AI_TOKEN'), 'unrelated': os.environ.get('UNRELATED_SECRET')}}))\nsys.exit(int(os.environ.get('STUB_BATCH_RC', '0')))\n",
        )
        write_exe(
            self.repo / "art/gen/ai/key.py",
            f"#!/usr/bin/env python3\nimport json, sys\nopen('{self.calls}/key.json','w').write(json.dumps(sys.argv[1:]))\n",
        )
        write_exe(
            self.repo / "art/gen/ai/ears.py",
            f"#!/usr/bin/env python3\nimport json, sys\nopen('{self.calls}/ears.json','w').write(json.dumps(sys.argv[1:]))\n",
        )
        write_exe(
            self.bin / "rembg",
            f"#!/usr/bin/env python3\nimport json, pathlib, sys\nopen('{self.calls}/rembg.json','w').write(json.dumps(sys.argv[1:]))\npathlib.Path(sys.argv[-1]).write_bytes(b'PNG')\n",
        )
        write_exe(
            self.bin / "openbot-wake",
            f"#!/usr/bin/env python3\nimport json, sys\nopen('{self.calls}/wake.json','w').write(json.dumps(sys.argv[1:]))\n",
        )
        write_exe(
            self.bin / "systemctl",
            f"#!/usr/bin/env python3\nimport os, sys\nif 'show' in sys.argv:\n    unit = sys.argv[-1]\n    if unit == os.environ.get('STUB_BUSY_UNIT'):\n        print('activating')\n    else:\n        print('inactive')\nelif 'is-enabled' in sys.argv:\n    print('disabled')\nelif 'is-active' in sys.argv:\n    print('inactive')\n",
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
                "GLIMMERSTEIG_CONFIG_FILE": str(self.config_env),
                "GLIMMERSTEIG_STATE_DIR": str(self.state),
                "GLIMMERSTEIG_REPO": str(self.repo),
                "GLIMMERSTEIG_ENV_FILE": str(self.env_local),
                "GLIMMERSTEIG_REMBG_BIN": str(self.bin / "rembg"),
                "REMBG_MODEL_PATH": str(self.model),
                "GLIMMERSTEIG_OPENBOT_WAKE_BIN": str(self.bin / "openbot-wake"),
                "GLIMMERSTEIG_SYSTEMCTL_BIN": str(self.bin / "systemctl"),
                "GLIMMERSTEIG_SYSTEMD_RUN_BIN": str(self.bin / "systemd-run"),
                "GLIMMERSTEIG_SUDO_BIN": str(self.bin / "sudo"),
                "GLIMMERSTEIG_NOW_HHMM": "12:00",
                "GLIMMERSTEIG_POLL_INTERVAL": "0.05",
            }
        )

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self.saved_env)
        self.tmp.cleanup()

    def test_parse_env_file_allowlist_and_quotes(self) -> None:
        parsed = gs.parse_env_file(self.env_local, set(gs.ALLOWED_ENV_KEYS))
        self.assertEqual(
            parsed,
            {
                "CLOUDFLARE_WORKERS_AI_TOKEN": "cf-tok-secret",
                "CLOUDFLARE_WORKERS_AI_ACCOUNT_ID": "cf-acct-secret",
                "HF_ZEROGPU_TOKEN": "hf-tok-secret",
            },
        )
        self.assertNotIn("UNRELATED_SECRET", parsed)
        self.assertFalse(Path("/tmp/should-never-run").exists())

    def test_path_containment_and_validation(self) -> None:
        outside = self.root / "evil.json"
        outside.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            gs.resolve_jobs_path(self.repo, str(outside))
        with self.assertRaises(ValueError):
            gs.resolve_jobs_path(self.repo, "../evil.json")
        with self.assertRaises(ValueError):
            gs.resolve_jobs_path(self.repo, "art/gen/ai/not-json.txt")
        self.assertEqual(
            gs.resolve_jobs_path(self.repo, "art/gen/ai/test-jobs.json"),
            (self.repo / "art/gen/ai/test-jobs.json").resolve(),
        )

        with self.assertRaises(ValueError):
            gs.resolve_cut_paths(self.repo, "../evil.json", None)
        with self.assertRaises(ValueError):
            gs.resolve_cut_paths(self.repo, "art/painted/region1/sample.jpg", "/tmp/evil.png")
        with self.assertRaises(ValueError):
            gs.resolve_cut_paths(self.repo, "art/painted/region1/sample.jpg", "art/painted/region1/sample.jpg")
        src, out = gs.resolve_cut_paths(self.repo, "art/painted/region1/sample.jpg", ".scratch/out.png")
        self.assertEqual(out, (self.repo / ".scratch/out.png").resolve())
        self.assertTrue(src.is_file())

        with self.assertRaises(ValueError):
            gs.validate_bg_at("10;rm -rf /")
        with self.assertRaises(ValueError):
            gs.validate_ears_top(1.5)
        with self.assertRaises(ValueError):
            gs.validate_wake_fields("bad-agent", FAKE_ROUTINE, "-", False)
        with self.assertRaises(ValueError):
            gs.validate_wake_fields(FAKE_AGENT, "bad-routine", "-", False)
        with self.assertRaises(ValueError):
            gs.validate_wake_fields(FAKE_AGENT, FAKE_ROUTINE, "bad-wait", False)

        rc = gs.main(["batch", "art/gen/ai/test-jobs.json", "--only", "bad/name"])
        self.assertEqual(rc, 2)

    def test_flock_prevents_concurrent_service_run(self) -> None:
        s = gs.Settings()
        s.ensure_dirs()
        fd = os.open(s.lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc = gs.main(["service-run"])
            self.assertEqual(rc, 0)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def test_conflict_unit_defers_with_retry_timer_and_no_sleep(self) -> None:
        os.environ["STUB_BUSY_UNIT"] = "topgrade-nightly.service"
        self.assertEqual(gs.main(["batch", "art/gen/ai/test-jobs.json"]), 0)
        s = gs.Settings()
        qfiles = list(s.queue_dir.glob("*.json"))
        self.assertEqual(len(qfiles), 1)

        rc = gs.main(["service-run"])
        self.assertEqual(rc, 0)
        # Remains queued with attempts=1, retry timer scheduled, no result yet
        job = json.loads(qfiles[0].read_text(encoding="utf-8"))
        self.assertEqual(job["attempts"], 1)
        self.assertTrue((self.calls / "systemd-run.json").is_file())
        sr_args = json.loads((self.calls / "systemd-run.json").read_text(encoding="utf-8"))
        self.assertIn("--on-active=10m", sr_args)
        self.assertIn("kick", sr_args)
        self.assertEqual(list(s.results_dir.glob("*.json")), [])

    def test_conflict_unit_no_defer_returns_75_and_wakes(self) -> None:
        os.environ["STUB_BUSY_UNIT"] = "daily-cloud-sync.service"
        self.assertEqual(gs.main(["batch", "art/gen/ai/test-jobs.json", "--no-defer", "--wake-wait", FAKE_WAIT]), 0)
        rc = gs.main(["service-run"])
        self.assertEqual(rc, 0)
        s = gs.Settings()
        self.assertEqual(list(s.queue_dir.glob("*.json")), [])
        results = list(s.results_dir.glob("*.json"))
        self.assertEqual(len(results), 1)
        res = json.loads(results[0].read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "deferred")
        self.assertEqual(res["exit_code"], 75)
        wake_args = json.loads((self.calls / "wake.json").read_text(encoding="utf-8"))
        self.assertEqual(wake_args[0], FAKE_AGENT)
        self.assertEqual(wake_args[1], FAKE_ROUTINE)
        self.assertEqual(wake_args[2], FAKE_WAIT)
        self.assertIn("status=deferred exit=75", wake_args[3])

    def test_handover_window_deferral_and_bypass(self) -> None:
        os.environ["GLIMMERSTEIG_NOW_HHMM"] = "01:58"
        self.assertEqual(gs.main(["batch", "art/gen/ai/test-jobs.json", "--no-defer"]), 0)
        self.assertEqual(gs.main(["service-run"]), 0)
        s = gs.Settings()
        res = json.loads(next(s.results_dir.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(res["status"], "deferred")
        self.assertIn("handover margin", res["note"])

        # Bypass with --ignore-window
        self.assertEqual(gs.main(["batch", "art/gen/ai/test-jobs.json", "--no-defer", "--ignore-window"]), 0)
        self.assertEqual(gs.main(["service-run"]), 0)
        newest = sorted(s.results_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[0]
        res2 = json.loads(newest.read_text(encoding="utf-8"))
        self.assertEqual(res2["status"], "ok")

        # Dry-run bypasses handover window automatically
        self.assertEqual(gs.main(["dry-run", "--wake-prefix", "wake-test"]), 0)
        self.assertEqual(gs.main(["service-run"]), 0)
        newest = sorted(s.results_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[0]
        res3 = json.loads(newest.read_text(encoding="utf-8"))
        self.assertEqual(res3["status"], "ok")
        wake_args = json.loads((self.calls / "wake.json").read_text(encoding="utf-8"))
        self.assertTrue(wake_args[3].startswith("wake-test glimmersteig-sprites "))

    def test_batch_statuses_and_wake_payload(self) -> None:
        for batch_rc, expected_status, expected_service_rc in ((0, "ok", 0), (2, "quota", 0), (1, "failed", 1)):
            os.environ["STUB_BATCH_RC"] = str(batch_rc)
            self.assertEqual(
                gs.main(["batch", "art/gen/ai/test-jobs.json", "--provider", "hf", "--draft", "--only", "foo", "bar"]),
                0,
            )
            self.assertEqual(gs.main(["service-run"]), expected_service_rc)
            s = gs.Settings()
            newest = sorted(s.results_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[0]
            res = json.loads(newest.read_text(encoding="utf-8"))
            self.assertEqual(res["status"], expected_status)
            self.assertEqual(res["exit_code"], batch_rc)
            b_info = json.loads((self.calls / "batch.json").read_text(encoding="utf-8"))
            self.assertEqual(b_info["cf"], "cf-tok-secret")
            self.assertIsNone(b_info["unrelated"])
            self.assertEqual(
                b_info["argv"],
                ["art/gen/ai/test-jobs.json", "--draft", "--provider", "hf", "--only", "foo", "bar"],
            )

    def test_cut_runs_rembg_key_and_ears(self) -> None:
        self.assertEqual(
            gs.main(
                [
                    "cut",
                    "art/painted/region1/sample.jpg",
                    "--out",
                    ".scratch/cut.png",
                    "--layer",
                    "--bg-at",
                    "12,34",
                    "--ears-top",
                    "0.30",
                    "--no-wake",
                ]
            ),
            0,
        )
        self.assertEqual(gs.main(["service-run"]), 0)
        rembg_args = json.loads((self.calls / "rembg.json").read_text(encoding="utf-8"))
        self.assertEqual(rembg_args[:3], ["i", "-m", "birefnet-general"])
        key_args = json.loads((self.calls / "key.json").read_text(encoding="utf-8"))
        self.assertIn("--haze", key_args)
        self.assertIn("--pockets", key_args)
        self.assertIn("--bg-at", key_args)
        self.assertIn("12,34", key_args)
        ears_args = json.loads((self.calls / "ears.json").read_text(encoding="utf-8"))
        self.assertEqual(ears_args[1:], ["--top", "0.3"])
        self.assertTrue((self.repo / ".scratch/cut.png").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
