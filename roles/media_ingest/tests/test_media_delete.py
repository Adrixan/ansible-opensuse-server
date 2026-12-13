#!/usr/bin/python3 -I
"""Tests for media-delete: real rclone on local remotes stand in for OneDrive and FTPS.
Run: python3 -I roles/media_ingest/tests/test_media_delete.py"""
import json
import os
import re
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "files" / "media-delete"
LIBRARY = {
    "movies/Coraline.mp4": 1000,
    "movies/Split (2016)/Split.mkv": 3000,
    "movies/Split (2016)/Subs/en.srt": 10,
    "tv/Kalifat - season 1/E01.mkv": 500,
    "tv/Kalifat - season 1/E02.mkv": 500,
    "tv/Outlander/Season 2/E01.mkv": 700,
    "tv/Outlander/Season 2/E02.mkv": 700,
    "tv/Outlander/extra.mkv": 50,
    "anime/Pantheon/S01/E01.mkv": 400,
    "documentary/The Breakthrough/part1.mkv": 900,
}


class MediaDeleteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="media-delete-test."))
        self.od, self.ftp = self.tmp / "od/Mediathek", self.tmp / "ftp/MEDIABACKUP"
        for root in (self.od, self.ftp):
            self.fill(root, LIBRARY)
        self.note = self.tmp / "vault/Media/Media-Liste.md"
        self.note.parent.mkdir(parents=True)
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.tmp),
            "MEDIA_DELETE_NOTE": str(self.note), "MEDIA_DELETE_STATE": str(self.tmp / "state"),
            "MEDIA_DELETE_CONFIG": "/dev/null", "MEDIA_DELETE_REMOTE": "fakeod",
            "MEDIA_DELETE_DEST": str(self.od), "MEDIA_DELETE_OD_TRASH": str(self.tmp / "od/.media-trash"),
            "MEDIA_DELETE_OD_HARD_PURGE": "false",
            "MEDIA_DELETE_FTPS_ENABLED": "true", "MEDIA_DELETE_FTPS_REMOTE": "fakeftp",
            "MEDIA_DELETE_FTPS_DEST": str(self.ftp), "MEDIA_DELETE_FTPS_TRASH": str(self.ftp / ".media-trash"),
            "RCLONE_CONFIG_FAKEOD_TYPE": "local", "RCLONE_CONFIG_FAKEFTP_TYPE": "local",
            "MEDIA_DELETE_QUIET_MINUTES": "0", "MEDIA_DELETE_GRACE_HOURS": "72",
            "MEDIA_DELETE_CAP_ITEMS": "10", "MEDIA_DELETE_CAP_GB": "20",
        }

    def tearDown(self):
        subprocess.run(["chmod", "-R", "u+rwx", str(self.tmp)], check=False)
        subprocess.run(["rm", "-rf", str(self.tmp)], check=True)

    @staticmethod
    def fill(root: Path, files: dict):
        for rel, size in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x" * size)

    def run_job(self, when: str, *args, **extra) -> subprocess.CompletedProcess:
        e = {**self.env, "MEDIA_DELETE_NOW": when, **extra}
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], env=e, capture_output=True, text=True)

    def tick(self, label_start: str, box: str = "delete", mark: str = "x"):
        lines = self.note.read_text().splitlines()
        for i, line in enumerate(lines):
            if line.startswith(f"- {label_start}") and "<!-- md:" in line:
                for j in (i + 1, i + 2):
                    if lines[j].strip().endswith(f"] {box}"):
                        lines[j] = re.sub(r"\[.\]", f"[{mark}]", lines[j], count=1)
                self.note.write_text("\n".join(lines) + "\n")
                return
        self.fail(f"no item {label_start!r} in the note")

    def exists_anywhere(self, rel: str) -> list[str]:
        return [n for n, r in (("od", self.od), ("ftp", self.ftp)) if (r / rel).exists()]

    def log(self) -> list[dict]:
        return [json.loads(x) for x in (self.tmp / "state/log.jsonl").read_text().splitlines()]

    # -------------------------------------------------------------------------------------------------
    def test_index_units_and_boxes(self):
        r = self.run_job("2026-12-13T10:00:00+01:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        text = self.note.read_text()
        for unit in ("movies/Coraline.mp4", "movies/Split (2016)", "tv/Kalifat - season 1",
                     "tv/Outlander/Season 2", "tv/Outlander/extra.mkv", "anime/Pantheon/S01",
                     "documentary/The Breakthrough"):
            self.assertIn("<!-- md:" + unit.replace(" ", " ") , text.replace("%20", " "), unit)
        self.assertEqual(text.count("  - [ ] keep"), 7)
        self.assertIn("- Coraline.mp4 · 1 Datei · 0.0 GB · OneDrive, FRITZ <!-- md:movies/Coraline.mp4 -->", text)
        self.assertNotIn("\n\n", text)

    def test_tick_grace_delete_everywhere(self):
        self.run_job("2026-12-13T10:00:00+01:00")
        self.tick("Split (2016)")
        self.run_job("2026-12-13T10:30:00+01:00")
        self.assertIn("Split (2016) (Filme, 0.0 GB): löscht ab 2026-12-16 10:30", self.note.read_text())
        self.run_job("2026-12-16T10:00:00+01:00")
        self.assertEqual(self.exists_anywhere("movies/Split (2016)"), ["od", "ftp"])
        r = self.run_job("2026-12-16T10:31:00+01:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.exists_anywhere("movies/Split (2016)"), [])
        for trash in (self.tmp / "od/.media-trash/2026-12-16", self.ftp / ".media-trash/2026-12-16"):
            self.assertTrue((trash / "movies/Split (2016)/Subs/en.srt").exists(), trash)
        text = self.note.read_text()
        self.assertIn("Split (2016) (0.0 GB): überall gelöscht 2026-12-16", text)
        self.assertNotIn("md:movies/Split", text)
        events = [e["event"] for e in self.log() if e.get("unit") == "movies/Split (2016)"]
        self.assertEqual(events[0], "tick")
        self.assertEqual(events[-1], "deleted")
        self.assertEqual(self.run_job("2026-12-17T10:00:00+01:00", "tombstoned", "movies/Split (2016)/Split.mkv")
                         .returncode, 0)
        self.assertEqual(self.run_job("2026-12-17T10:00:00+01:00", "tombstoned", "movies/Coraline.mp4").returncode, 1)

    def test_keep_and_delete_means_keep_and_untick_undoes(self):
        self.run_job("2026-12-13T10:00:00+01:00")
        self.tick("Coraline.mp4", "delete")
        self.tick("Coraline.mp4", "keep")
        self.tick("Kalifat - season 1", "delete")
        self.run_job("2026-12-13T10:30:00+01:00")
        text = self.note.read_text()
        self.assertNotIn("Coraline.mp4 (Filme", text)
        self.assertIn("Kalifat - season 1 (Serien", text)
        self.tick("Kalifat - season 1", "delete", " ")
        self.run_job("2026-12-14T10:30:00+01:00")
        self.run_job("2026-12-20T10:30:00+01:00")
        self.assertEqual(self.exists_anywhere("tv/Kalifat - season 1"), ["od", "ftp"])
        self.assertEqual(self.exists_anywhere("movies/Coraline.mp4"), ["od", "ftp"])

    def test_unreadable_store_blocks_new_jobs(self):
        self.run_job("2026-12-13T10:00:00+01:00")
        self.tick("Outlander / Season 2")
        self.run_job("2026-12-13T10:30:00+01:00")
        os.chmod(self.ftp, 0)
        r = self.run_job("2026-12-16T11:00:00+01:00")
        self.assertEqual(r.returncode, 1)
        os.chmod(self.ftp, 0o755)
        self.assertEqual(self.exists_anywhere("tv/Outlander/Season 2"), ["od", "ftp"])
        text = self.note.read_text()
        self.assertIn("FRITZ nicht lesbar", text)
        self.assertIn("Löschungen warten: FRITZ nicht lesbar", text)
        r = self.run_job("2026-12-16T11:30:00+01:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.exists_anywhere("tv/Outlander/Season 2"), [])
        self.assertTrue((self.od / "tv/Outlander/extra.mkv").exists())

    def test_cap_needs_confirm_for_exactly_that_set(self):
        self.env["MEDIA_DELETE_CAP_ITEMS"] = "2"
        self.run_job("2026-12-13T10:00:00+01:00")
        for item in ("Coraline.mp4", "Split (2016)", "Kalifat - season 1"):
            self.tick(item)
        self.run_job("2026-12-13T10:30:00+01:00")
        self.run_job("2026-12-16T11:00:00+01:00")
        self.assertEqual(self.exists_anywhere("movies/Coraline.mp4"), ["od", "ftp"])
        text = self.note.read_text()
        self.assertIn("- [ ] confirm: alle 3 fälligen Einträge löschen", text)
        self.note.write_text(text.replace("- [ ] confirm:", "- [x] confirm:"))
        self.run_job("2026-12-16T11:30:00+01:00")
        for rel in ("movies/Coraline.mp4", "movies/Split (2016)", "tv/Kalifat - season 1"):
            self.assertEqual(self.exists_anywhere(rel), [], rel)

    def test_conflict_copy_blocks_deletions(self):
        self.run_job("2026-12-13T10:00:00+01:00")
        self.tick("Coraline.mp4")
        self.run_job("2026-12-13T10:30:00+01:00")
        (self.note.parent / "Media-Liste.sync-conflict-20261214-101010-ABCDEFG.md").write_text("x")
        self.run_job("2026-12-16T11:00:00+01:00")
        self.assertEqual(self.exists_anywhere("movies/Coraline.mp4"), ["od", "ftp"])
        self.assertIn("Konfliktdatei `Media-Liste.sync-conflict-20261214-101010-ABCDEFG.md`", self.note.read_text())

    def test_ticks_survive_regeneration_new_and_gone_items(self):
        self.run_job("2026-12-13T10:00:00+01:00")
        self.tick("Coraline.mp4", "keep")
        for root in (self.od, self.ftp):
            self.fill(root, {"movies/New One (2026)/New.mkv": 10})
            (root / "documentary/The Breakthrough/part1.mkv").unlink()
        self.run_job("2026-12-13T11:00:00+01:00")
        text = self.note.read_text()
        self.assertRegex(text, r"- Coraline\.mp4 .*\n  - \[x\] keep\n  - \[ \] delete")
        self.assertIn("New One (2026)", text)
        self.assertNotIn("The Breakthrough", text)

    def test_failing_store_retries_and_alerts_others_go_on(self):
        self.run_job("2026-12-13T10:00:00+01:00")
        self.tick("Coraline.mp4")
        self.run_job("2026-12-13T10:30:00+01:00")
        blocker = self.ftp / ".media-trash/2026-12-16"
        blocker.parent.mkdir(parents=True)
        blocker.write_text("a file where the dated trash folder belongs")
        for hour in ("11", "12", "13"):
            r = self.run_job(f"2026-12-16T{hour}:00:00+01:00")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.exists_anywhere("movies/Coraline.mp4"), ["ftp"])
        self.assertIn("FRITZ scheitert (3x)", self.note.read_text())
        blocker.unlink()
        r = self.run_job("2026-12-16T14:00:00+01:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.exists_anywhere("movies/Coraline.mp4"), [])

    def test_trash_purge_after_14_days(self):
        old = self.tmp / "od/.media-trash/2026-11-20/movies/x.mkv"
        old.parent.mkdir(parents=True)
        old.write_text("x")
        young = self.tmp / "od/.media-trash/2026-12-10/movies/y.mkv"
        young.parent.mkdir(parents=True)
        young.write_text("y")
        self.run_job("2026-12-13T10:00:00+01:00")
        self.assertFalse((self.tmp / "od/.media-trash/2026-11-20").exists())
        self.assertTrue(young.exists())

    def test_quiet_period_only_after_foreign_edits(self):
        self.env["MEDIA_DELETE_QUIET_MINUTES"] = "10"
        self.run_job("2026-12-13T10:00:00+01:00")
        for root in (self.od, self.ftp):
            self.fill(root, {"movies/Fresh (2026)/f.mkv": 10})
        self.run_job("2026-12-13T10:30:00+01:00")
        self.assertIn("Fresh (2026)", self.note.read_text())  # own write seconds ago: not busy
        self.tick("Coraline.mp4")
        for root in (self.od, self.ftp):
            self.fill(root, {"movies/Fresher (2026)/f.mkv": 10})
        r = self.run_job("2026-12-13T11:00:00+01:00")
        self.assertIn("note-busy", r.stdout)
        self.assertNotIn("Fresher (2026)", self.note.read_text())
        self.assertIn("event=tick unit=movies/Coraline.mp4", r.stdout)  # the tick counts all the same

    def test_trash_inside_the_ftps_root_stays_out_of_the_list(self):
        self.run_job("2026-12-13T10:00:00+01:00")
        self.tick("Coraline.mp4")
        self.run_job("2026-12-13T10:30:00+01:00")
        self.run_job("2026-12-16T11:00:00+01:00")
        self.assertTrue((self.ftp / ".media-trash/2026-12-16/movies/Coraline.mp4").exists())
        r = self.run_job("2026-12-16T11:30:00+01:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("md:movies/Coraline", self.note.read_text())
        self.assertNotIn(".media-trash", self.note.read_text())

    def test_dlna_reindex_only_when_the_fritz_library_changes(self):
        hits = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ID3")

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.env["MEDIA_DELETE_DLNA_REINDEX_URL"] = f"http://127.0.0.1:{srv.server_port}/.start_indexation.mp3"
        self.run_job("2026-12-13T10:00:00+01:00")
        self.assertEqual(hits, ["/.start_indexation.mp3"])  # first run: index state unknown
        self.run_job("2026-12-13T10:30:00+01:00")
        self.assertEqual(len(hits), 1)  # nothing changed
        self.fill(self.ftp, {"movies/Fresh (2026)/f.mkv": 10})
        self.run_job("2026-12-13T11:00:00+01:00")
        self.assertEqual(len(hits), 1)  # changed, but the last rebuild was less than 2 h ago
        r = self.run_job("2026-12-13T12:05:00+01:00")
        self.assertEqual(len(hits), 2, r.stdout)
        self.assertIn("event=dlna-reindex", r.stdout)
        self.env["MEDIA_DELETE_DLNA_REINDEX_URL"] = "http://127.0.0.1:9/.start_indexation.mp3"
        self.fill(self.ftp, {"movies/Fresher (2026)/f.mkv": 10})
        r = self.run_job("2026-12-13T15:00:00+01:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # unreachable (away from home): retried, no alert
        self.assertIn("dlna-reindex-failed", r.stdout)

    def test_dry_run_changes_nothing(self):
        r = self.run_job("2026-12-13T10:00:00+01:00", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self.note.exists())
        self.assertFalse((self.tmp / "state/state.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
