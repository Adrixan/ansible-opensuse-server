#!/usr/bin/env bash
# Offline tests for mdadm-alert: curl and logger are stubs, mdstat and the config are temp files.
# Run: bash roles/raid_alerts/tests/test-mdadm-alert.sh
# shellcheck disable=SC2016,SC2034 # checks are eval'd strings
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
pass=0 fail=0
check() { if eval "$2"; then pass=$((pass + 1)); echo "ok   $1"; else fail=$((fail + 1)); echo "FAIL $1"; fi; }
mkdir "$T/stub"
printf '#!/bin/sh\nfor a in "$@"; do last="$a"; done\necho "$last" >>"$CURL_LOG"\n' >"$T/stub/curl"
printf '#!/bin/sh\nexit 0\n' >"$T/stub/logger"
chmod +x "$T/stub/curl" "$T/stub/logger"
echo "HC_URL=https://hc.example/ping/abc" >"$T/conf"
export MDADM_ALERT_PATH="$T/stub:/usr/bin:/bin" MDADM_ALERT_CONF="$T/conf" CURL_LOG="$T/curl.log" MDADM_ALERT_SMART_DIR="$T/smart"
cat >"$T/good" <<'M'
Personalities : [raid1]
md0 : active raid1 sda[0] sdb[1]
      250058944 blocks super 1.0 [2/2] [UU]
M
cat >"$T/bad" <<'M'
Personalities : [raid1]
md0 : active raid1 sda[0](F) sdb[1]
      250058944 blocks super 1.0 [2/1] [_U]
M
run() { : >"$CURL_LOG"; MDSTAT="$T/$1" bash "$here/../files/mdadm-alert" "${@:2}"; }
run good --state; rc=$?
check "complete array: exit 0" '[[ $rc -eq 0 ]]'
check "complete array: success ping" '[[ "$(cat "$CURL_LOG")" == "https://hc.example/ping/abc" ]]'
run bad --state; rc=$?
check "degraded array: exit 1" '[[ $rc -eq 1 ]]'
check "degraded array: fail ping" 'grep -qx "https://hc.example/ping/abc/fail" "$CURL_LOG"'
run good Fail /dev/md0 /dev/sda
check "Fail event: fail ping" 'grep -qx "https://hc.example/ping/abc/fail" "$CURL_LOG"'
run good DegradedArray /dev/md0
check "DegradedArray event: fail ping" 'grep -qx "https://hc.example/ping/abc/fail" "$CURL_LOG"'
run good TestMessage /dev/md0
check "TestMessage: log ping" 'grep -qx "https://hc.example/ping/abc/log" "$CURL_LOG"'
run good RebuildFinished /dev/md0
check "RebuildFinished on a complete array: success ping" 'grep -qx "https://hc.example/ping/abc" "$CURL_LOG"'
smart() { : >"$CURL_LOG"; SMARTD_FAILTYPE="$1" SMARTD_DEVICE=/dev/sdc SMARTD_DEVICESTRING="/dev/sdc [SAT]" \
  SMARTD_MESSAGE="$2" MDSTAT="$T/good" bash "$here/../files/mdadm-alert"; }
smart EmailTest "test"
check "smartd EmailTest: log ping, no marker" 'grep -qx "https://hc.example/ping/abc/log" "$CURL_LOG" && [[ ! -e $T/smart/smart-_dev_sdc ]]'
smart CurrentPendingSector "1 Currently unreadable (pending) sectors"
check "smartd problem: fail ping" 'grep -qx "https://hc.example/ping/abc/fail" "$CURL_LOG"'
check "smartd problem: marker written" 'grep -q "CurrentPendingSector" "$T/smart/smart-_dev_sdc"'
run good --state; rc=$?
check "complete array but fresh SMART marker: exit 1, fail ping" '[[ $rc -eq 1 ]] && grep -qx "https://hc.example/ping/abc/fail" "$CURL_LOG"'
touch -d "3 days ago" "$T/smart/smart-_dev_sdc"
run good --state; rc=$?
check "SMART marker older than 2 days: removed, success ping" '[[ $rc -eq 0 && ! -e $T/smart/smart-_dev_sdc ]] && grep -qx "https://hc.example/ping/abc" "$CURL_LOG"'
echo "passed $pass, failed $fail"
((fail == 0))
