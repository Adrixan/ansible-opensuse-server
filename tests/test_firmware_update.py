#!/usr/bin/env python3
"""Tests for roles/topgrade_nightly/files/firmware-update with a fake fwupdmgr.

Run: python3 -I tests/test_firmware_update.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HELPER = Path(__file__).resolve().parent.parent / "roles/topgrade_nightly/files/firmware-update"

FAKE = r'''#!/usr/bin/env python3
import json, sys
from pathlib import Path
d = Path(__file__).parent
log = d / "calls.log"
with log.open("a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
cmd = sys.argv[1]
cfg = json.loads((d / "cfg.json").read_text())
if cmd == "refresh":
    sys.exit(cfg.get("refresh_rc", 0))
if cmd == "get-updates":
    print(json.dumps({"Devices": cfg["pending"]}))
    sys.exit(0 if cfg["pending"] else 2)
if cmd == "get-devices":
    print(json.dumps({"Devices": cfg.get("after", [])}))
    sys.exit(0)
if cmd == "update":
    dev = sys.argv[2]
    res = cfg.get("update", {}).get(dev, [0, ""])
    if res[1]:
        print(res[1], file=sys.stderr)
    sys.exit(res[0])
sys.exit(1)
'''

HEALTHY = "md0 : active raid1 sdb[1] sda[0]\n      250058944 blocks super 1.0 [2/2] [UU]\n"
DEGRADED = "md0 : active raid1 sdc[1]\n      250058944 blocks super 1.0 [2/1] [_U]\n"


def dev(dev_id: str, name: str, plugin: str, old: str, new: str, remote: str = "lvfs",
        flags: tuple[str, ...] = ("trusted-metadata", "is-upgrade"), dev_flags: tuple[str, ...] = ()) -> dict:
    return {"DeviceId": dev_id, "Name": name, "Plugin": plugin, "Version": old, "Flags": list(dev_flags),
            "Releases": [{"Version": new, "RemoteId": remote, "Flags": list(flags)}]}


class FirmwareUpdateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.fake = self.dir / "fwupdmgr"
        self.fake.write_text(FAKE)
        self.fake.chmod(0o755)
        self.state = self.dir / "state"
        self.mark = self.dir / "run" / "reboot-needed"
        self.mdstat = self.dir / "mdstat"
        self.mdstat.write_text(HEALTHY)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_helper(self, cfg: dict, *extra: str) -> tuple[int, list[str]]:
        (self.dir / "cfg.json").write_text(json.dumps(cfg))
        r = subprocess.run([sys.executable, "-I", str(HELPER), "--fwupdmgr", str(self.fake),
                            "--state-dir", str(self.state), "--reboot-mark", str(self.mark),
                            "--mdstat", str(self.mdstat), *extra], capture_output=True, text=True)
        self.assertEqual(r.stderr, "")
        return r.returncode, r.stdout.splitlines()

    def calls(self) -> list[str]:
        p = self.dir / "calls.log"
        return p.read_text().splitlines() if p.exists() else []

    def updates(self) -> list[str]:
        return [c for c in self.calls() if c.startswith("update ")]

    def test_none_pending(self) -> None:
        rc, out = self.run_helper({"pending": []})
        self.assertEqual((rc, out), (0, ["none pending"]))

    def test_first_unattended_run_only_reports(self) -> None:
        rc, out = self.run_helper({"pending": [dev("aaaaaaaa11", "UEFI dbx", "uefi_dbx", "1", "2")]})
        self.assertEqual(rc, 0)
        self.assertIn("waits for a watched run", out[0])
        self.assertEqual(self.updates(), [])

    def test_watched_run_installs_and_opens_the_gate(self) -> None:
        d = dev("aaaaaaaa11", "UEFI dbx", "uefi_dbx", "1", "2")
        after = [dict(d, Version="2", Flags=["needs-reboot"])]
        rc, out = self.run_helper({"pending": [d], "after": after}, "--watched")
        self.assertEqual(rc, 0)
        self.assertEqual(out, ["UEFI dbx 1 -> 2: installed, active after the next reboot"])
        self.assertTrue((self.state / "first-flash-done").exists())
        self.assertTrue(self.mark.exists())
        self.assertEqual(self.updates(), ["update aaaaaaaa11 -y --no-reboot-check --no-unreported-check"])
        # the next unattended run installs
        rc, out = self.run_helper({"pending": [d], "after": after})
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.updates()), 2)

    def test_capsule_is_staged_for_the_reboot(self) -> None:
        self.state.mkdir()
        (self.state / "first-flash-done").touch()
        d = dev("bbbbbbbb22", "System Firmware", "uefi_capsule", "3.37.0", "3.38.0")
        rc, out = self.run_helper({"pending": [d], "after": [d]})
        self.assertEqual(rc, 0)
        self.assertEqual(out, ["System Firmware 3.37.0 -> 3.38.0: staged, installs at the next reboot"])
        self.assertTrue(self.mark.exists())

    def test_holds_untrusted_and_testing_never_install(self) -> None:
        self.state.mkdir()
        (self.state / "first-flash-done").touch()
        self.mdstat.write_text(DEGRADED)
        pending = [
            dev("cccccccc33", "SSD", "nvme", "1", "2"),
            dev("dddddddd44", "Board", "uefi_capsule", "1", "2"),
            dev("eeeeeeee55", "Dock", "genesys", "1", "2"),
            dev("ffffffff66", "Webcam", "ccgx", "1", "2", remote="lvfs-testing"),
            dev("1111111177", "Mouse", "logitech", "1", "2", flags=("is-upgrade",)),
        ]
        rc, out = self.run_helper({"pending": pending}, "--hold", "uefi_capsule eeeeeeee")
        self.assertEqual(rc, 0)
        self.assertEqual(self.updates(), [])
        self.assertIn("RAID mirror is healthy", out[0])
        self.assertIn("plugin uefi_capsule", out[1])
        self.assertIn("device on the host's hold list", out[2])
        self.assertIn("remote lvfs-testing is not allowed", out[3])
        self.assertIn("neither metadata nor payload is trusted", out[4])
        self.assertFalse(self.mark.exists())

    def test_storage_installs_on_a_healthy_mirror(self) -> None:
        self.state.mkdir()
        (self.state / "first-flash-done").touch()
        d = dev("cccccccc33", "SSD", "nvme", "1", "2")
        rc, out = self.run_helper({"pending": [d], "after": [dict(d, Version="2")]})
        self.assertEqual((rc, out), (0, ["SSD 1 -> 2: installed"]))

    def test_failure_and_power_refusal(self) -> None:
        self.state.mkdir()
        (self.state / "first-flash-done").touch()
        pending = [dev("aaaaaaaa11", "BIOS", "uefi_capsule", "1", "2"), dev("bbbbbbbb22", "Dock", "x", "1", "2")]
        cfg = {"pending": pending, "update": {
            "aaaaaaaa11": [1, "Cannot install update when not on AC power"],
            "bbbbbbbb22": [1, "Device write failed"]}}
        rc, out = self.run_helper(cfg)
        self.assertEqual(rc, 1)
        self.assertIn("deferred, fwupd's power check refused", out[0])
        self.assertIn("FAILED (Device write failed)", out[1])
        self.assertFalse(self.mark.exists())

    def test_report_mode_and_refresh_failure(self) -> None:
        self.state.mkdir()
        (self.state / "first-flash-done").touch()
        d = dev("aaaaaaaa11", "UEFI dbx", "uefi_dbx", "1", "2")
        rc, out = self.run_helper({"pending": [d], "refresh_rc": 1}, "--mode", "report")
        self.assertEqual(rc, 1)
        self.assertIn("metadata refresh failed", out[0])
        self.assertEqual(out[1], "UEFI dbx 1 -> 2: pending (report only)")
        self.assertEqual(self.updates(), [])

    def test_never_forces(self) -> None:
        self.state.mkdir()
        (self.state / "first-flash-done").touch()
        d = dev("aaaaaaaa11", "UEFI dbx", "uefi_dbx", "1", "2")
        self.run_helper({"pending": [d], "after": [dict(d, Version="2")]})
        for call in self.calls():
            for bad in ("--force", "--allow-older", "--allow-reinstall", "--no-safety-check", "--ignore-power"):
                self.assertNotIn(bad, call)


if __name__ == "__main__":
    unittest.main(verbosity=1)
