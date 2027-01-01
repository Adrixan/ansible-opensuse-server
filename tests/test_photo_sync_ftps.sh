#!/bin/bash
# Test photo-sync's explicit-TLS curl upload, resume+readback, UTF-8 names, server-side move and trash
# against the local FRITZ!Box stand-in (tests/ftps_stub.py).
# Usage: bash tests/test_photo_sync_ftps.sh <empty scratch dir>
set -uo pipefail
S=${1:?scratch dir}
mkdir -p "$S" && S=$(cd "$S" && pwd)
[ -z "$(ls -A "$S")" ] || { echo "scratch dir must be empty"; exit 2; }
REPO=$(cd "$(dirname "$0")/.." && pwd)
BIN=$REPO/roles/media_ingest/files/photo-sync
STUB=$REPO/tests/ftps_stub.py
pass=0 fail=0
ok() { if eval "$2"; then pass=$((pass + 1)); echo "ok   $1"; else fail=$((fail + 1)); echo "FAIL $1"; fi; }

mkdir -p "$S/od/Mediathek/photos" "$S/ftp/MEDIABACKUP" "$S/state" "$S/cache" "$S/dash" "$S/cred"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 -addext subjectAltName=IP:127.0.0.1 \
  -keyout "$S/key.pem" -out "$S/cert.pem" >/dev/null 2>&1 || { echo "openssl failed"; exit 2; }
cat "$S/cert.pem" "$S/key.pem" >"$S/server.pem"
printf '%s\n' 'p"w$x\y z' >"$S/cred/ftps-password"
PORT=$((25000 + RANDOM % 15000))
{ uv venv -q "$S/venv" && uv pip install -q --python "$S/venv/bin/python" pyftpdlib pyopenssl; } \
  || { echo "uv environment failed"; exit 2; }
PY=$S/venv/bin/python
srv_pid=""
start_ftps() {
  stop_ftps
  "$PY" -I "$STUB" "$S/ftp" "$PORT" "$S/server.pem" "$S/cred/ftps-password" "${1:-0}" "${2:-0}" >"$S/stub.out" 2>>"$S/stub.log" &
  srv_pid=$!
  for _ in $(seq 1 100); do grep -q ready "$S/stub.out" 2>/dev/null && return 0; sleep 0.2; done
  echo "FTPS stub did not start"; exit 2
}
stop_ftps() { if [ -n "$srv_pid" ]; then kill "$srv_pid" 2>/dev/null; wait "$srv_pid" 2>/dev/null; srv_pid=""; fi; }
trap stop_ftps EXIT

export PHOTO_SYNC_STATE=$S/state PHOTO_SYNC_CACHE=$S/cache PHOTO_SYNC_CONFIG=/dev/null \
  PHOTO_SYNC_REMOTE=fakeod PHOTO_SYNC_OD_PATH=$S/od/Mediathek/photos \
  PHOTO_SYNC_FTPS_ENABLED=true PHOTO_SYNC_FTPS_PATH=MEDIABACKUP/photos \
  PHOTO_SYNC_FTPS_TRASH=MEDIABACKUP/.photos-trash PHOTO_SYNC_FTPS_CA=$S/cert.pem \
  PHOTO_SYNC_TRASH_DAYS=30 PHOTO_SYNC_MAX_DELETE_FILES=10 PHOTO_SYNC_MAX_DELETE_PCT=50 PHOTO_SYNC_MAX_DELETE_GB=1 \
  PHOTO_SYNC_DASHBOARD_DIR=$S/dash PHOTO_SYNC_DASHBOARD_SIZE=1920 PHOTO_SYNC_DASHBOARD_QUALITY=85 \
  PHOTO_SYNC_UNSORTED_DIR=_Unsortiert RCLONE_CONFIG_FAKEOD_TYPE=local \
  MEDIA_INGEST_FTPS_HOST=127.0.0.1 MEDIA_INGEST_FTPS_PORT=$PORT MEDIA_INGEST_FTPS_USER=tester \
  CREDENTIALS_DIRECTORY=$S/cred PHOTO_SYNC_FTPS_TRIES=20 PHOTO_SYNC_FTPS_RETRY_SLEEP=0 PHOTO_SYNC_FTPS_SETTLE=0 \
  PHOTO_SYNC_FTPS_MAX_TIME=10 PHOTO_SYNC_NOW="2027-01-01T16:00:00+01:00"

# Create a 220 kB JPEG with umlauts + spaces and test with 50 kB connection cuts (forces multi-resume + readback)
python3 - "$S/od/Mediathek/photos" <<'PY'
import os, sys
from pathlib import Path
from PIL import Image
root = Path(sys.argv[1])
p = root / "Unternehmungen/Wien-Adventmärkte-2023/Schultüte (1).jpg"
p.parent.mkdir(parents=True, exist_ok=True)
# Noisy image so compressed JPEG is > 150 kB
im = Image.frombytes("RGB", (600, 400), os.urandom(600 * 400 * 3))
im.save(p, format="JPEG", quality=95)
u = root / "_Unsortiert/Julia/2026-08/clip.mp4"
u.parent.mkdir(parents=True, exist_ok=True)
u.write_bytes(os.urandom(180000))
PY

start_ftps 50000
python3 -I "$BIN" >"$S/run1.log" 2>&1; rc=$?
ok "run 1 (cut+resume+UTF8) exits 0" '[ $rc -eq 0 ]'
ok "UTF-8 photo reached FTPS identically" 'cmp -s "$S/od/Mediathek/photos/Unternehmungen/Wien-Adventmärkte-2023/Schultüte (1).jpg" "$S/ftp/MEDIABACKUP/photos/Unternehmungen/Wien-Adventmärkte-2023/Schultüte (1).jpg"'
ok "video reached FTPS identically" 'cmp -s "$S/od/Mediathek/photos/_Unsortiert/Julia/2026-08/clip.mp4" "$S/ftp/MEDIABACKUP/photos/_Unsortiert/Julia/2026-08/clip.mp4"'
ok "no partial left on FTPS" '[ -z "$(find "$S/ftp" -name "*.photo-sync-partial")" ]'
ok "dashboard got sorted photo only" '[ -f "$S/dash/Unternehmungen/Wien-Adventmärkte-2023/Schultüte (1).jpg" ] && [ ! -e "$S/dash/_Unsortiert" ]'
ok "password not in log" '! grep -qF "p\"w" "$S/run1.log"'

# Move the video in OneDrive -> server-side FTPS move, zero uploads
mkdir -p "$S/od/Mediathek/photos/Unternehmungen/Baltics-2025/Videos"
mv "$S/od/Mediathek/photos/_Unsortiert/Julia/2026-08/clip.mp4" "$S/od/Mediathek/photos/Unternehmungen/Baltics-2025/Videos/clip.mp4"
python3 -I "$BIN" >"$S/run2.log" 2>&1; rc=$?
ok "run 2 (move on FTPS) exits 0" '[ $rc -eq 0 ]'
ok "video moved server-side" 'grep -q "ftps_moved=1" "$S/run2.log" && grep -q "ftps_uploaded=0" "$S/run2.log"'
ok "video at new FTPS path" '[ -f "$S/ftp/MEDIABACKUP/photos/Unternehmungen/Baltics-2025/Videos/clip.mp4" ] && [ ! -e "$S/ftp/MEDIABACKUP/photos/_Unsortiert/Julia/2026-08/clip.mp4" ]'

echo "pass=$pass fail=$fail"
[ "$fail" -eq 0 ]
