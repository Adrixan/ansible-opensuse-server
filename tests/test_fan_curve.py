#!/usr/bin/env python3
"""Tests for roles/fan_control/files/fan-curve: the curve and write logic, and a run against a fake sysfs.

Run: python3 -I tests/test_fan_curve.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "roles/fan_control/files/fan-curve"
_loader = importlib.machinery.SourceFileLoader("fan_curve", str(SCRIPT))
_spec = importlib.util.spec_from_loader("fan_curve", _loader)
fc = importlib.util.module_from_spec(_spec)
sys.modules["fan_curve"] = fc  # dataclasses look the module up while the class body runs
_loader.exec_module(fc)

CURVE = fc.Curve(on=58, off=50, high=68, high_off=62)


class CurveTest(unittest.TestCase):
    def test_off_until_on(self) -> None:
        self.assertEqual(CURVE.target(57.9, 0), 0)
        self.assertEqual(CURVE.target(58, 0), 1)

    def test_low_holds_down_to_off(self) -> None:
        self.assertEqual(CURVE.target(51, 1), 1)
        self.assertEqual(CURVE.target(50, 1), 0)

    def test_high_and_back(self) -> None:
        self.assertEqual(CURVE.target(68, 0), 2)
        self.assertEqual(CURVE.target(68, 1), 2)
        self.assertEqual(CURVE.target(63, 2), 2)
        self.assertEqual(CURVE.target(62, 2), 1)
        self.assertEqual(CURVE.target(49, 2), 0)

    def test_unreadable_is_high(self) -> None:
        for state in (0, 1, 2):
            self.assertEqual(CURVE.target(None, state), 2)

    def test_validate(self) -> None:
        CURVE.validate()
        for bad in (fc.Curve(50, 58, 68, 62), fc.Curve(58, 50, 55, 52), fc.Curve(58, 50, 68, 70)):
            with self.assertRaises(ValueError):
                bad.validate()


class ControllerTest(unittest.TestCase):
    def ctl(self) -> object:
        return fc.Controller(CURVE, fc.Timing(dwell=60, check=30, correct=120, settle=15))

    def test_first_step_always_writes(self) -> None:
        c = self.ctl()
        self.assertEqual(c.step(0, 45), 0)
        self.assertEqual(c.step(0, 60), 1)

    def test_more_cooling_at_once_less_after_dwell(self) -> None:
        c = self.ctl()
        c.wrote(0, 0)
        self.assertIsNone(c.step(1, 57))
        self.assertEqual(c.step(2, 58), 1)
        c.wrote(2, 1)
        self.assertEqual(c.step(3, 70), 2)  # up again right away
        c.wrote(3, 2)
        self.assertIsNone(c.step(30, 45))  # down only after the dwell
        self.assertEqual(c.step(63, 45), 0)

    def test_no_write_without_change(self) -> None:
        c = self.ctl()
        c.wrote(0, 1)
        for t in range(1, 200, 5):
            self.assertIsNone(c.step(t, 55))

    def test_correction_when_bios_starts_the_fan(self) -> None:
        c = self.ctl()
        c.wrote(0, 0)
        self.assertIsNone(c.correction(10, 4000))  # still settling
        self.assertEqual(c.correction(20, 4000), 0)
        self.assertIsNone(c.correction(50, 4000))  # rate limit
        self.assertEqual(c.correction(140, 4000), 0)
        self.assertIsNone(c.correction(300, 0))  # agrees

    def test_correction_when_fan_stops_while_cooling(self) -> None:
        c = self.ctl()
        c.wrote(0, 1)
        self.assertIsNone(c.correction(20, 3500))
        self.assertEqual(c.correction(20, 0), 1)
        self.assertIsNone(c.correction(20, None))  # unreadable: no write

    def test_correction_needs_a_state(self) -> None:
        self.assertIsNone(self.ctl().correction(100, 4000))


class FakeSysfs:
    def __init__(self, root: Path, core: int = 45000, rpm: int = 0) -> None:
        self.root = root
        hw = root / "class/hwmon"
        self.smm, self.core = hw / "hwmon2", hw / "hwmon1"
        for d, name in ((hw / "hwmon0", "ACAD"), (self.core, "coretemp"), (self.smm, "dell_smm")):
            d.mkdir(parents=True)
            (d / "name").write_text(name + "\n")
        self.set_core(core)
        (self.smm / "temp1_input").write_text("40000\n")
        (self.smm / "pwm1").write_text("77\n")  # no valid state: the first write shows
        self.set_rpm(rpm)

    def set_core(self, milli: int) -> None:
        for i in (2, 3):
            (self.core / f"temp{i}_input").write_text(f"{milli}\n")

    def set_rpm(self, rpm: int) -> None:
        (self.smm / "fan1_input").write_text(f"{rpm}\n")

    def pwm(self) -> int:
        return int((self.smm / "pwm1").read_text())


def wait_for(cond, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


class RunTest(unittest.TestCase):
    FAST = ["--interval", "0.02", "--check", "0.1", "--dwell", "0.3", "--correct", "0.3", "--settle", "0.1", "--wait", "1"]

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.fs = FakeSysfs(Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def start(self, *extra: str) -> subprocess.Popen[str]:
        return subprocess.Popen([sys.executable, "-I", str(SCRIPT), "--sysfs", self.tmp.name, *self.FAST, *extra],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_curve_correction_and_stop(self) -> None:
        self.fs.set_rpm(4000)  # the BIOS has the fan on at 45 C
        p = self.start()
        try:
            self.assertTrue(wait_for(lambda: self.fs.pwm() == 0 and p.poll() is None))
            (self.fs.smm / "pwm1").write_text("77\n")  # marker: only a correction rewrites state 0
            self.assertTrue(wait_for(lambda: self.fs.pwm() == 0))
            self.fs.set_core(60000)
            self.assertTrue(wait_for(lambda: self.fs.pwm() == 128))
            self.fs.set_rpm(3500)
            self.fs.set_core(70000)
            self.assertTrue(wait_for(lambda: self.fs.pwm() == 255))
            self.fs.set_core(45000)
            self.assertTrue(wait_for(lambda: self.fs.pwm() == 0))
            self.fs.set_rpm(0)
        finally:
            p.send_signal(signal.SIGTERM)
            out, _ = p.communicate(timeout=5)
        self.assertEqual(p.returncode, 0, out)
        self.assertEqual(self.fs.pwm(), 255, out)  # failsafe on stop
        self.assertIn("corrected: the fan disagreed with state 0", out)
        self.assertIn("state 0 -> 1 at 60 C", out)
        self.assertIn("state 1 -> 2 at 70 C", out)
        self.assertIn("stopping: fan left on state 2", out)

    def test_unreadable_temperature_means_high(self) -> None:
        for i in (2, 3):
            (self.fs.core / f"temp{i}_input").unlink()
        (self.fs.smm / "temp1_input").unlink()
        p = self.start()
        try:
            self.assertTrue(wait_for(lambda: self.fs.pwm() == 255))
        finally:
            p.send_signal(signal.SIGTERM)
            out, _ = p.communicate(timeout=5)
        self.assertIn("state start -> 2 at unreadable", out)

    def test_failsafe_mode(self) -> None:
        out = subprocess.run([sys.executable, "-I", str(SCRIPT), "--sysfs", self.tmp.name, "--failsafe"],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(self.fs.pwm(), 255)
        self.assertIn("fan set to state 2", out)
        out = subprocess.run([sys.executable, "-I", str(SCRIPT), "--sysfs", self.tmp.name, "--failsafe"],
                             capture_output=True, text=True, check=True).stdout
        self.assertIn("already on state 2", out)

    def test_missing_device_fails(self) -> None:
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), "--sysfs", empty.name, "--wait", "0"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no hwmon device named dell_smm", r.stdout)

    def test_bad_curve_refused(self) -> None:
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), "--sysfs", self.tmp.name, "--on", "45"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("need off < on < high", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
