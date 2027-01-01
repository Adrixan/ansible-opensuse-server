#!/usr/bin/python3 -I
"""Tests for photo-sync: real rclone on local remotes plus EXIF-stripped dashboard generation.
Run: python3 -I roles/media_ingest/tests/test_photo_sync.py"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "files" / "photo-sync"


def make_jpeg(path: Path, size: tuple[int, int], color: tuple[int, int, int], with_exif: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, color)
    kwargs = {"format": "JPEG", "quality": 90}
    if with_exif:
        ex = im.getexif()
        ex[271] = "TestCamera"
        ex[306] = "2026:07:20 12:00:00"
        kwargs["exif"] = ex.tobytes()
    im.save(path, **kwargs)


def make_png(path: Path, size: tuple[int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, (40, 120, 80, 200)).save(path, format="PNG")


class PhotoSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="photo-sync-test."))
        self.od = self.tmp / "od/Mediathek/photos"
        self.ftp = self.tmp / "ftp/MEDIABACKUP/photos"
        self.trash = self.tmp / "ftp/MEDIABACKUP/.photos-trash"
        self.dash = self.tmp / "dash"
        self.od.mkdir(parents=True)
        self.ftp.mkdir(parents=True)
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.tmp),
            "PHOTO_SYNC_STATE": str(self.tmp / "state"),
            "PHOTO_SYNC_CACHE": str(self.tmp / "cache"),
            "PHOTO_SYNC_CONFIG": "/dev/null",
            "PHOTO_SYNC_REMOTE": "fakeod",
            "PHOTO_SYNC_OD_PATH": str(self.od),
            "PHOTO_SYNC_FTPS_ENABLED": "true",
            "PHOTO_SYNC_FTPS_REMOTE": "fakeftp",
            "PHOTO_SYNC_FTPS_PATH": str(self.ftp),
            "PHOTO_SYNC_FTPS_TRASH": str(self.trash),
            "PHOTO_SYNC_TRASH_DAYS": "30",
            "PHOTO_SYNC_MAX_DELETE_FILES": "2",
            "PHOTO_SYNC_MAX_DELETE_PCT": "50",
            "PHOTO_SYNC_MAX_DELETE_GB": "1",
            "PHOTO_SYNC_DASHBOARD_DIR": str(self.dash),
            "PHOTO_SYNC_DASHBOARD_SIZE": "1920",
            "PHOTO_SYNC_DASHBOARD_QUALITY": "85",
            "PHOTO_SYNC_UNSORTED_DIR": "_Unsortiert",
            "RCLONE_CONFIG_FAKEOD_TYPE": "local",
            "RCLONE_CONFIG_FAKEFTP_TYPE": "local",
        }

    def tearDown(self):
        subprocess.run(["rm", "-rf", str(self.tmp)], check=True)

    def run_sync(self, when: str = "2027-01-01T16:00:00+01:00", *args, **extra) -> subprocess.CompletedProcess:
        e = {**self.env, "PHOTO_SYNC_NOW": when, **extra}
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], env=e, capture_output=True, text=True)

    def test_initial_mirror_and_dashboard_filtering(self):
        make_jpeg(self.od / "Unternehmungen/Wien-Adventmärkte-2023/big.jpg", (3000, 2000), (20, 80, 140))
        make_png(self.od / "Events/Schultüte/card.png", (800, 600))
        make_jpeg(self.od / "_Unsortiert/Julia/2026-07/u1.jpg", (1000, 800), (100, 50, 50))
        make_jpeg(self.od / "just4me/secret.jpg", (500, 500), (10, 10, 10))
        (self.od / "Unternehmungen/Wien-Adventmärkte-2023/Videos").mkdir(parents=True)
        (self.od / "Unternehmungen/Wien-Adventmärkte-2023/Videos/clip.mp4").write_bytes(b"mp4data" * 100)
        (self.od / "Conqueror Challanges/PCT/eml").mkdir(parents=True)
        (self.od / "Conqueror Challanges/PCT/eml/01.eml").write_text("mail")

        r = self.run_sync()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        # Everything mirrors to FRITZ!Box (including _Unsortiert, Videos, eml)
        for rel in (
            "Unternehmungen/Wien-Adventmärkte-2023/big.jpg",
            "Events/Schultüte/card.png",
            "_Unsortiert/Julia/2026-07/u1.jpg",
            "Unternehmungen/Wien-Adventmärkte-2023/Videos/clip.mp4",
            "Conqueror Challanges/PCT/eml/01.eml",
        ):
            self.assertTrue((self.ftp / rel).is_file(), f"missing on FTPS: {rel}")

        # Dashboard gets ONLY sorted photos, resized <=1920, stripped of EXIF
        dash_big = self.dash / "Unternehmungen/Wien-Adventmärkte-2023/big.jpg"
        dash_png = self.dash / "Events/Schultüte/card.png.jpg"
        self.assertTrue(dash_big.is_file())
        self.assertTrue(dash_png.is_file())
        self.assertFalse((self.dash / "_Unsortiert/Julia/2026-07/u1.jpg").exists())
        self.assertFalse((self.dash / "just4me/secret.jpg").exists())
        self.assertFalse((self.dash / "Unternehmungen/Wien-Adventmärkte-2023/Videos/clip.mp4").exists())
        self.assertIn("(?i)/just4me", (self.dash / ".stignore").read_text())

        with Image.open(dash_big) as im:
            self.assertLessEqual(max(im.size), 1920)
            self.assertEqual(im.size, (1920, 1280))
            self.assertEqual(len(im.getexif()), 0)

    def test_move_optimization_and_dashboard_promotion(self):
        make_jpeg(self.od / "_Unsortiert/Julia/2026-08/trip.jpg", (1200, 900), (50, 100, 200))
        r1 = self.run_sync()
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertFalse((self.dash / "Unternehmungen/Baltics-2025/trip.jpg").exists())

        # Julia sorts the photo into Baltics-2025 in OneDrive
        dst = self.od / "Unternehmungen/Baltics-2025/trip.jpg"
        dst.parent.mkdir(parents=True)
        (self.od / "_Unsortiert/Julia/2026-08/trip.jpg").rename(dst)

        r2 = self.run_sync()
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("ftps_moved=1", r2.stdout)
        self.assertIn("ftps_uploaded=0", r2.stdout)
        self.assertIn("ftps_trashed=0", r2.stdout)
        self.assertTrue((self.ftp / "Unternehmungen/Baltics-2025/trip.jpg").is_file())
        self.assertFalse((self.ftp / "_Unsortiert/Julia/2026-08/trip.jpg").exists())
        # Promoted photo now appears on the dashboard
        self.assertTrue((self.dash / "Unternehmungen/Baltics-2025/trip.jpg").is_file())

    def test_delete_trash_guard_override_and_30_day_purge(self):
        for i in range(4):
            make_jpeg(self.od / f"Events/Test/p{i}.jpg", (400, 300), (i * 40, 20, 80))
        self.assertEqual(self.run_sync("2027-01-01T10:00:00+01:00").returncode, 0)

        # Single deletion -> goes to dated trash, dashboard copy removed
        (self.od / "Events/Test/p0.jpg").unlink()
        r = self.run_sync("2027-01-02T10:00:00+01:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ftps_trashed=1", r.stdout)
        self.assertTrue((self.trash / "2027-01-02/Events/Test/p0.jpg").is_file())
        self.assertFalse((self.dash / "Events/Test/p0.jpg").exists())

        # Delete 3 more (> cap 2) -> guard trips, nothing trashed
        for i in (1, 2, 3):
            (self.od / f"Events/Test/p{i}.jpg").unlink()
        # Keep one other file so empty-OneDrive guard does not trigger instead of delete-count guard
        make_jpeg(self.od / "Events/Test/keep.jpg", (400, 300), (10, 20, 30))
        r_guard = self.run_sync("2027-01-03T10:00:00+01:00")
        self.assertEqual(r_guard.returncode, 1, r_guard.stdout + r_guard.stderr)
        self.assertIn("DELETE GUARD", r_guard.stdout)
        self.assertTrue((self.ftp / "Events/Test/p1.jpg").is_file())

        # Override with exact fingerprint -> trashes cleanly
        m = re.search(r"PHOTO_SYNC_ALLOW_DELETE=([0-9a-f]+)", r_guard.stdout)
        self.assertIsNotNone(m, r_guard.stdout)
        r_ok = self.run_sync("2027-01-03T10:05:00+01:00", PHOTO_SYNC_ALLOW_DELETE=m.group(1))
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        self.assertIn("ftps_trashed=3", r_ok.stdout)

        # Day +30 keeps 2027-01-02 trash; day +31 purges 2027-01-02 and keeps 2027-01-03
        self.assertEqual(self.run_sync("2027-02-01T10:00:00+01:00").returncode, 0)
        self.assertTrue((self.trash / "2027-01-02").is_dir())
        self.assertEqual(self.run_sync("2027-02-02T10:00:00+01:00").returncode, 0)
        self.assertFalse((self.trash / "2027-01-02").exists())
        self.assertTrue((self.trash / "2027-01-03").is_dir())

    def test_empty_onedrive_safety_guard(self):
        make_jpeg(self.od / "Events/Test/a.jpg", (400, 300), (10, 20, 30))
        self.assertEqual(self.run_sync().returncode, 0)
        (self.od / "Events/Test/a.jpg").unlink()
        r = self.run_sync()
        self.assertEqual(r.returncode, 1)
        self.assertIn("Safety guard", r.stdout)
        self.assertTrue((self.ftp / "Events/Test/a.jpg").is_file())
        self.assertTrue((self.dash / "Events/Test/a.jpg").is_file())

    def test_overwrite_trashes_old_version(self):
        p = self.od / "Events/Test/edit.jpg"
        make_jpeg(p, (400, 300), (10, 20, 30))
        self.assertEqual(self.run_sync("2027-01-01T10:00:00+01:00").returncode, 0)
        old_size = (self.ftp / "Events/Test/edit.jpg").stat().st_size
        make_jpeg(p, (900, 700), (200, 150, 50))
        r = self.run_sync("2027-01-02T10:00:00+01:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ftps_uploaded=1", r.stdout)
        self.assertEqual((self.trash / "2027-01-02/overwritten/Events/Test/edit.jpg").stat().st_size, old_size)
        self.assertEqual((self.ftp / "Events/Test/edit.jpg").stat().st_size, p.stat().st_size)


if __name__ == "__main__":
    unittest.main()
