#!/bin/bash
# shellcheck disable=SC2016,SC2034  # checks are single-quoted on purpose (eval in ok), rc is read inside them
# Test roles/media_ingest/files/media-ingest against local stand-ins for both targets (rclone alias remotes).
# Usage: bash tests/test_media_ingest.sh <empty scratch dir>
set -uo pipefail
S=${1:?scratch dir}
mkdir -p "$S" && S=$(cd "$S" && pwd)
[ -z "$(ls -A "$S")" ] || { echo "scratch dir must be empty"; exit 2; }
BIN=$(cd "$(dirname "$0")/.." && pwd)/roles/media_ingest/files/media-ingest
pass=0 fail=0
ok() { if eval "$2"; then pass=$((pass + 1)); echo "ok   $1"; else fail=$((fail + 1)); echo "FAIL $1"; fi; }

mkdir -p "$S/inbox" "$S/od" "$S/ftp" "$S/cache"
cat >"$S/rclone.conf" <<EOF
[media]
type = alias
remote = $S/od
[mediaftps]
type = alias
remote = $S/ftp
EOF
printf -- '- *.part\n- .*\n+ /Anime/**\n+ /Series/**\n- **\n' >"$S/filter.txt"
printf -- '- *.part\n- .*\n+ **\n' >"$S/excludes.txt"
export MEDIA_INGEST_INBOX=$S/inbox MEDIA_INGEST_FOLDERS="Anime Series" MEDIA_INGEST_CONFIG=$S/rclone.conf \
  MEDIA_INGEST_REMOTE=media MEDIA_INGEST_DEST=Mediathek MEDIA_INGEST_FILTER=$S/filter.txt \
  MEDIA_INGEST_EXCLUDES=$S/excludes.txt MEDIA_INGEST_MIN_AGE=15m MEDIA_INGEST_CACHE=$S/cache \
  MEDIA_INGEST_FOLDER_MAP="Series=tv" MEDIA_INGEST_FTPS_ENABLED=true MEDIA_INGEST_FTPS_DEST=MEDIABACKUP HC_URL=
unset CREDENTIALS_DIRECTORY MEDIA_INGEST_FTPS_HOST
mk() { mkdir -p "$(dirname "$1")"; head -c "$2" /dev/urandom >"$1"; touch -d "${3:--30 min}" "$1"; }

# 1. both targets fine, folder map, young file and .part stay
mk "$S/inbox/Series/Show/S01E01.mkv" 200000
mk "$S/inbox/Anime/A/ep1.mkv" 1000
mk "$S/inbox/Anime/A/ep2.mkv.part" 500
mk "$S/inbox/Anime/young.mkv" 300 "now"
bash "$BIN" >"$S/run1.log" 2>&1; rc=$?
ok "run 1 exits 0" '[ $rc -eq 0 ]'
ok "mapped to tv on OneDrive" '[ -f "$S/od/Mediathek/tv/Show/S01E01.mkv" ]'
ok "mapped to tv on FTPS" '[ -f "$S/ftp/MEDIABACKUP/tv/Show/S01E01.mkv" ]'
ok "unmapped folder keeps its name" '[ -f "$S/od/Mediathek/Anime/A/ep1.mkv" ] && [ -f "$S/ftp/MEDIABACKUP/Anime/A/ep1.mkv" ]'
ok "uploaded files deleted locally" '[ ! -e "$S/inbox/Series/Show/S01E01.mkv" ] && [ ! -e "$S/inbox/Anime/A/ep1.mkv" ]'
ok ".part stays and is not uploaded" '[ -f "$S/inbox/Anime/A/ep2.mkv.part" ] && [ ! -e "$S/od/Mediathek/Anime/A/ep2.mkv.part" ]'
ok "young file stays and is not uploaded" '[ -f "$S/inbox/Anime/young.mkv" ] && [ ! -e "$S/od/Mediathek/Anime/young.mkv" ]'

# 2. FTPS target fails: OneDrive gets the file, the local copy stays, the run fails naming FTPS
mk "$S/inbox/Series/Show/S01E02.mkv" 1000
chmod 555 "$S/ftp/MEDIABACKUP/tv/Show"
bash "$BIN" >"$S/run2.log" 2>&1; rc=$?
ok "run 2 fails" '[ $rc -eq 1 ]'
ok "failure names FTPS only" 'grep -q "FAILED: FTPS$" "$S/run2.log"'
ok "OneDrive got the file" '[ -f "$S/od/Mediathek/tv/Show/S01E02.mkv" ]'
ok "local copy kept" '[ -f "$S/inbox/Series/Show/S01E02.mkv" ]'

# 3. FTPS back: the next run uploads to FTPS and only then deletes
chmod 755 "$S/ftp/MEDIABACKUP/tv/Show"
bash "$BIN" >"$S/run3.log" 2>&1; rc=$?
ok "run 3 exits 0" '[ $rc -eq 0 ]'
ok "FTPS got the file on retry" '[ -f "$S/ftp/MEDIABACKUP/tv/Show/S01E02.mkv" ]'
ok "local copy deleted after both" '[ ! -e "$S/inbox/Series/Show/S01E02.mkv" ]'

# 4. FTPS login missing (manual run): OneDrive only, nothing deleted
sed -i '/^\[mediaftps\]/,$d' "$S/rclone.conf"
mk "$S/inbox/Anime/B/ep1.mkv" 1000
bash "$BIN" >"$S/run4.log" 2>&1; rc=$?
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

echo "passed $pass, failed $fail"
[ "$fail" -eq 0 ]
