#!/bin/bash
# shellcheck disable=SC2016,SC2034  # checks are single-quoted on purpose (eval in ok), rc is read inside them
# Test roles/media_ingest/files/media-ingest against local stand-ins: OneDrive = rclone alias remote, FTPS = a local
# explicit-TLS server (tests/ftps_stub.py through uv; needs uv, openssl, network for the first uv download).
# Usage: bash tests/test_media_ingest.sh <empty scratch dir>
set -uo pipefail
S=${1:?scratch dir}
mkdir -p "$S" && S=$(cd "$S" && pwd)
[ -z "$(ls -A "$S")" ] || { echo "scratch dir must be empty"; exit 2; }
BIN=$(cd "$(dirname "$0")/.." && pwd)/roles/media_ingest/files/media-ingest
pass=0 fail=0
ok() { if eval "$2"; then pass=$((pass + 1)); echo "ok   $1"; else fail=$((fail + 1)); echo "FAIL $1"; fi; }

mkdir -p "$S/inbox" "$S/od" "$S/ftp" "$S/cache" "$S/cred"
cat >"$S/rclone.conf" <<EOF
[media]
type = alias
remote = $S/od
EOF
printf -- '- *.part\n- .*\n+ /Anime/**\n+ /Series/**\n- **\n' >"$S/filter.txt"
printf -- '- *.part\n- .*\n+ **\n' >"$S/excludes.txt"
# FTPS stand-in: a local explicit-TLS server with its own self-signed certificate (pinned like the real one) and a
# password with characters that need escaping
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 -addext subjectAltName=IP:127.0.0.1 \
  -keyout "$S/key.pem" -out "$S/cert.pem" >/dev/null 2>&1 || { echo "openssl failed"; exit 2; }
cat "$S/cert.pem" "$S/key.pem" >"$S/server.pem"
printf '%s\n' 'p"w\$`x\\y '"'"'z' >"$S/cred/ftps-password"
PORT=$((20000 + RANDOM % 20000))
STUB=$(cd "$(dirname "$0")" && pwd)/ftps_stub.py
# the interpreter of a uv environment with the server libraries, started directly so kill reaches the server
{ uv venv -q "$S/venv" && uv pip install -q --python "$S/venv/bin/python" pyftpdlib pyopenssl; } \
  || { echo "uv environment for the FTPS stub failed"; exit 2; }
PY=$S/venv/bin/python
srv_pid=""
start_ftps() {  # [cut bytes] [late bytes]
  stop_ftps
  "$PY" -I "$STUB" "$S/ftp" "$PORT" "$S/server.pem" "$S/cred/ftps-password" "${1:-0}" "${2:-0}" >"$S/stub.out" 2>>"$S/stub.log" &
  srv_pid=$!
  for _ in $(seq 1 100); do grep -q ready "$S/stub.out" 2>/dev/null && return 0; sleep 0.2; done
  echo "FTPS stub did not start"; exit 2
}
stop_ftps() { if [ -n "$srv_pid" ]; then kill "$srv_pid" 2>/dev/null; wait "$srv_pid" 2>/dev/null; srv_pid=""; fi; }
trap stop_ftps EXIT
export MEDIA_INGEST_INBOX=$S/inbox MEDIA_INGEST_FOLDERS="Anime Series" MEDIA_INGEST_CONFIG=$S/rclone.conf \
  MEDIA_INGEST_REMOTE=media MEDIA_INGEST_DEST=Mediathek MEDIA_INGEST_FILTER=$S/filter.txt \
  MEDIA_INGEST_EXCLUDES=$S/excludes.txt MEDIA_INGEST_MIN_AGE=15m MEDIA_INGEST_CACHE=$S/cache \
  MEDIA_INGEST_FOLDER_MAP="Series=tv" MEDIA_INGEST_FTPS_ENABLED=true MEDIA_INGEST_FTPS_DEST=MEDIABACKUP HC_URL='' \
  MEDIA_INGEST_FTPS_HOST=127.0.0.1 MEDIA_INGEST_FTPS_PORT=$PORT MEDIA_INGEST_FTPS_USER=tester \
  MEDIA_INGEST_FTPS_CA=$S/cert.pem CREDENTIALS_DIRECTORY=$S/cred MEDIA_INGEST_FTPS_TRIES=20 \
  MEDIA_INGEST_FTPS_RETRY_SLEEP=0 MEDIA_INGEST_FTPS_SETTLE=0 MEDIA_INGEST_WAIT_MAX=0
mk() { mkdir -p "$(dirname "$1")"; head -c "$2" /dev/urandom >"$1"; touch -d "${3:--30 min}" "$1"; }
start_ftps

# 1. both targets fine, folder map, special characters, young file and .part stay
mk "$S/inbox/Series/Show/S01E01.mkv" 200000
cp -p "$S/inbox/Series/Show/S01E01.mkv" "$S/orig1"
mk "$S/inbox/Anime/A/ep1.mkv" 1000
mk "$S/inbox/Anime/Frieren (Journey\`s End) [1080p]/Ä ep 1%.mkv" 3000
mk "$S/inbox/Anime/A/ep2.mkv.part" 500
mk "$S/inbox/Anime/young.mkv" 300 "now"
bash "$BIN" >"$S/run1.log" 2>&1; rc=$?
ok "run 1 exits 0" '[ $rc -eq 0 ]'
ok "mapped to tv on OneDrive" '[ -f "$S/od/Mediathek/tv/Show/S01E01.mkv" ]'
ok "mapped to tv on FTPS, same bytes" 'cmp -s "$S/ftp/MEDIABACKUP/tv/Show/S01E01.mkv" "$S/orig1"'
ok "unmapped folder keeps its name" '[ -f "$S/od/Mediathek/Anime/A/ep1.mkv" ] && [ -f "$S/ftp/MEDIABACKUP/Anime/A/ep1.mkv" ]'
ok "special characters on FTPS (UTF-8 announced)" '[ -f "$S/ftp/MEDIABACKUP/Anime/Frieren (Journey\`s End) [1080p]/Ä ep 1%.mkv" ]'
ok "uploaded files deleted locally" '[ ! -e "$S/inbox/Series/Show/S01E01.mkv" ] && [ ! -e "$S/inbox/Anime/A/ep1.mkv" ]'
ok ".part stays and is not uploaded" '[ -f "$S/inbox/Anime/A/ep2.mkv.part" ] && [ ! -e "$S/od/Mediathek/Anime/A/ep2.mkv.part" ]'
ok "young file stays and is not uploaded" '[ -f "$S/inbox/Anime/young.mkv" ] && [ ! -e "$S/od/Mediathek/Anime/young.mkv" ]'
ok "no partial file left on FTPS" '[ -z "$(find "$S/ftp" -name "*.media-ingest-partial")" ]'
ok "password not in the log" '! grep -qF "p\"w" "$S/run1.log"'

# 2. FTPS server down: OneDrive gets the file, the local copy stays, the run fails naming FTPS
stop_ftps
mk "$S/inbox/Series/Show/S01E02.mkv" 1000
MEDIA_INGEST_FTPS_TRIES=2 bash "$BIN" >"$S/run2.log" 2>&1; rc=$?
ok "run 2 fails" '[ $rc -eq 1 ]'
ok "failure names FTPS only" 'grep -q "FAILED: FTPS$" "$S/run2.log"'
ok "OneDrive got the file" '[ -f "$S/od/Mediathek/tv/Show/S01E02.mkv" ]'
ok "local copy kept" '[ -f "$S/inbox/Series/Show/S01E02.mkv" ]'

# 3. FTPS back, cutting every data connection after 50 kB: resumed uploads, read back, then deleted locally
start_ftps 50000
mk "$S/inbox/Series/Show/S01E03.mkv" 230000
cp -p "$S/inbox/Series/Show/S01E03.mkv" "$S/orig3"
bash "$BIN" >"$S/run3.log" 2>&1; rc=$?
ok "run 3 exits 0" '[ $rc -eq 0 ]'
ok "FTPS got the earlier file on retry" '[ -f "$S/ftp/MEDIABACKUP/tv/Show/S01E02.mkv" ]'
ok "cut upload resumed to the same bytes" 'cmp -s "$S/ftp/MEDIABACKUP/tv/Show/S01E03.mkv" "$S/orig3"'
ok "resume was read back" 'grep -q "S01E03.mkv (230000 bytes, [0-9]* connection(s), resumed, read back and compared)" "$S/run3.log"'
ok "local copies deleted after both" '[ ! -e "$S/inbox/Series/Show/S01E02.mkv" ] && [ ! -e "$S/inbox/Series/Show/S01E03.mkv" ]'

# 3c. cut sessions that append late (FRITZ!Box): the grown partial is caught, removed, the local copy stays;
# the next run without late writes uploads the file correctly
start_ftps 50000 16384
mk "$S/inbox/Series/Show/S01E05.mkv" 230000
cp -p "$S/inbox/Series/Show/S01E05.mkv" "$S/orig5"
MEDIA_INGEST_FTPS_SETTLE=4 bash "$BIN" >"$S/run3c.log" 2>&1; rc=$?
sleep 3
ok "late append: run fails" '[ $rc -eq 1 ]'
ok "late append: detected" 'grep -qE "S01E05.mkv (changed to|differs after a resumed upload|grew beyond the local size)" "$S/run3c.log"'
ok "late append: no grown file under the final name" '[ ! -e "$S/ftp/MEDIABACKUP/tv/Show/S01E05.mkv" ]'
ok "late append: grown partial removed" '[ -z "$(find "$S/ftp" -name "S01E05.mkv.media-ingest-partial")" ]'
ok "late append: local copy kept" '[ -f "$S/inbox/Series/Show/S01E05.mkv" ]'
start_ftps 50000
bash "$BIN" >"$S/run3d.log" 2>&1; rc=$?
ok "after late append: next run exits 0" '[ $rc -eq 0 ]'
ok "after late append: same bytes on FTPS" 'cmp -s "$S/ftp/MEDIABACKUP/tv/Show/S01E05.mkv" "$S/orig5"'

# 3b. a different file of the same name on the server is never overwritten
start_ftps
mkdir -p "$S/ftp/MEDIABACKUP/tv/Show"; head -c 777 /dev/urandom >"$S/ftp/MEDIABACKUP/tv/Show/S01E04.mkv"
mk "$S/inbox/Series/Show/S01E04.mkv" 1000
bash "$BIN" >"$S/run3b.log" 2>&1; rc=$?
ok "conflict: run fails" '[ $rc -eq 1 ]'
ok "conflict: server file untouched" '[ "$(stat -c %s "$S/ftp/MEDIABACKUP/tv/Show/S01E04.mkv")" = 777 ]'
ok "conflict: local copy kept" '[ -f "$S/inbox/Series/Show/S01E04.mkv" ]'
rm -f "$S/inbox/Series/Show/S01E04.mkv"

# 4. FTPS login missing (manual run): OneDrive only, nothing deleted
mk "$S/inbox/Anime/B/ep1.mkv" 1000
env -u CREDENTIALS_DIRECTORY bash "$BIN" >"$S/run4.log" 2>&1; rc=$?
ok "run 4 exits 0" '[ $rc -eq 0 ]'
ok "OneDrive got the file" '[ -f "$S/od/Mediathek/Anime/B/ep1.mkv" ]'
ok "local copy kept without FTPS login" '[ -f "$S/inbox/Anime/B/ep1.mkv" ]'
ok "run 4 says nothing deleted" 'grep -q "FTPS login missing, nothing deleted" "$S/run4.log"'

# 5. FTPS off: OneDrive alone decides (old behaviour)
MEDIA_INGEST_FTPS_ENABLED=false bash "$BIN" >"$S/run5.log" 2>&1; rc=$?
ok "run 5 exits 0" '[ $rc -eq 0 ]'
ok "local copy deleted with FTPS off" '[ ! -e "$S/inbox/Anime/B/ep1.mkv" ]'

# 6. differing file on a target is never deleted locally (same path, other content)
mk "$S/inbox/Anime/C.mkv" 1000
mkdir -p "$S/od/Mediathek/Anime"; head -c 1000 /dev/urandom >"$S/od/Mediathek/Anime/C.mkv"; touch -d '-1 day' "$S/od/Mediathek/Anime/C.mkv"
MEDIA_INGEST_FTPS_ENABLED=false MEDIA_INGEST_ON_CONFLICT=refuse bash "$BIN" >"$S/run6.log" 2>&1; rc=$?
ok "refuse: run 6 fails" '[ $rc -eq 1 ]'
ok "refuse: local copy kept" '[ -f "$S/inbox/Anime/C.mkv" ]'

# 7. FTPS before OneDrive, across folders
start_ftps
mk "$S/inbox/Anime/D.mkv" 1000
mk "$S/inbox/Series/E.mkv" 1000
bash "$BIN" >"$S/run7.log" 2>&1; rc=$?
ok "order: run 7 exits 0" '[ $rc -eq 0 ]'
ok "order: every FTPS upload precedes the first OneDrive copy" \
  '[ "$(grep -n "FTPS: uploaded" "$S/run7.log" | tail -1 | cut -d: -f1)" -lt "$(grep -n "Copied (" "$S/run7.log" | head -1 | cut -d: -f1)" ]'

# 8. a file held open for writing stays although it is old enough
mk "$S/inbox/Anime/open.mkv" 1000
exec 7>>"$S/inbox/Anime/open.mkv"
bash "$BIN" >"$S/run8.log" 2>&1
ok "open file stays" '[ -f "$S/inbox/Anime/open.mkv" ] && [ ! -e "$S/ftp/MEDIABACKUP/Anime/open.mkv" ]'
exec 7>&-
bash "$BIN" >"$S/run8b.log" 2>&1
ok "closed file goes" '[ ! -e "$S/inbox/Anime/open.mkv" ] && [ -f "$S/ftp/MEDIABACKUP/Anime/open.mkv" ]'

# 9. pickup folders: single file flat, several files as a folder; unfinished downloads and taken names stay
P=$S/pickup; export MEDIA_INGEST_PICKUP="$P=Series"
mk "$P/Film (1978)/Film (1978).mkv" 1000
mk "$P/Pack [x]/Pack.mp4" 1000; mk "$P/Pack [x]/Subs/de.srt" 50
mk "$P/Loading/Loading.temp_full.mkv" 1000
mk "$P/Young/Young.mkv" 1000 now
mk "$P/Held/Held.mkv" 1000; exec 7>>"$P/Held/Held.mkv"
mk "$P/Twin/Twin.mkv" 1000; mk "$S/inbox/Series/Twin.mkv" 500 now
bash "$BIN" >"$S/run9.log" 2>&1; rc=$?
exec 7>&-
ok "pickup: run 9 exits 0" '[ $rc -eq 0 ]'
ok "pickup: single file lands flat on both" '[ -f "$S/ftp/MEDIABACKUP/tv/Film (1978).mkv" ] && [ -f "$S/od/Mediathek/tv/Film (1978).mkv" ]'
ok "pickup: folder with several files keeps its name" '[ -f "$S/ftp/MEDIABACKUP/tv/Pack [x]/Subs/de.srt" ] && [ -f "$S/od/Mediathek/tv/Pack [x]/Pack.mp4" ]'
ok "pickup: finished entries are gone" '[ ! -e "$P/Film (1978)" ] && [ ! -e "$P/Pack [x]" ]'
ok "pickup: temp, young and open files stay" '[ -f "$P/Loading/Loading.temp_full.mkv" ] && [ -f "$P/Young/Young.mkv" ] && [ -f "$P/Held/Held.mkv" ]'
ok "pickup: a name taken in the inbox is not overwritten" '[ -f "$P/Twin/Twin.mkv" ] && [ "$(stat -c %s "$S/inbox/Series/Twin.mkv")" = 500 ]'
rm -rf "$P" "$S/inbox/Series/Twin.mkv"

# 10. one run waits for a file that is still too young, then uploads it
mk "$P/Late/Late.mkv" 1000 "-50 sec"
MEDIA_INGEST_MIN_AGE=1m MEDIA_INGEST_WAIT_MAX=60 bash "$BIN" >"$S/run10.log" 2>&1; rc=$?
ok "wait: the same run uploads the file" '[ $rc -eq 0 ] && [ -f "$S/ftp/MEDIABACKUP/tv/Late.mkv" ] && [ -f "$S/od/Mediathek/tv/Late.mkv" ]'

echo "passed $pass, failed $fail"
[ "$fail" -eq 0 ]
