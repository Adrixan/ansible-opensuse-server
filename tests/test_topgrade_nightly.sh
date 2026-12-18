#!/usr/bin/env bash
# Tests for the final retry pass of roles/topgrade_nightly/files/topgrade-nightly, run without root in a sandbox
# (TOPGRADE_NIGHTLY_TEST_ROOT): fake topgrade, fake post hooks, REBOOT=false, firmware off, no pings.
# Run: bash tests/test_topgrade_nightly.sh <empty scratch dir>
set -uo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
work=${1:?scratch dir missing}
mkdir -p "$work" && work=$(cd "$work" && pwd)
wrapper="$repo/roles/topgrade_nightly/files/topgrade-nightly"
pass=0 fail=0

# hook <name> <failures before success | always | error>: a post hook that counts its calls in $T/calls/<name>
mkhook() {
  local f="$T/etc/topgrade/post.d/$1"
  cat > "$f" <<EOF
#!/usr/bin/env bash
c="$T/calls/$1"; n=\$(( \$(cat "\$c" 2>/dev/null || echo 0) + 1 )); echo "\$n" > "\$c"
case "$2" in
  always) echo "error: Failed to fetch: https://pypi.org/simple/oci/"; echo "Caused by: operation timed out"; echo "FAILED: uv tools oci-cli"; exit 1 ;;
  error) echo "FAILED: permission denied writing /usr/local/bin/tool"; exit 1 ;;
  multi) echo "CHANGED: syncthing 2.1.7 -> 2.1.8, restarted, healthy"; echo "some progress output"
         echo "UP_TO_DATE: caddy 2.11.4"; echo "services: 2 checked, 0 failed" ;;
  multifail) echo "UP_TO_DATE: caddy 2.11.4"; echo "FAILED: transmission-daemon@u not active after the restart"
             echo "FAILED: 1 of 2 services"; exit 1 ;;
  *) if ((n <= $2)); then echo "Caused by: operation timed out"; echo "FAILED: uv tools oci-cli"; exit 1; fi
     echo "UP_TO_DATE: $1" ;;
esac
EOF
  chmod +x "$f"
}
setup() {  # setup <topgrade network failures>
  T="$work/$1-$RANDOM"; mkdir -p "$T/etc/topgrade/pre.d" "$T/etc/topgrade/post.d" "$T/var/lib" "$T/bin" "$T/calls"
  printf 'REBOOT=false\nFIRMWARE=off\nRETRY_WAIT_MIN=0\nRETRY_ATTEMPTS=3\nMIN_FREE_MB=1\n' > "$T/etc/topgrade/nightly.conf"
  : > "$T/etc/topgrade/nightly.toml"
  cat > "$T/bin/topgrade" <<EOF
#!/usr/bin/env bash
if [[ " \$* " == *" --dry-run "* ]]; then  # the config check before the run
  echo "\$TOPGRADE_SKIP_BRKC_NOTIFY" > "$T/calls/skip-notice"
  if [[ -f "$T/bad-config" ]]; then printf 'ERROR Failed to deserialize nightly.toml: TOML parse error at line 6\\nunknown field \`no_retry\`\\n'; fi
  printf 'Dry running: /usr/bin/zypper dist-upgrade\\n'; exit 0
fi
c="$T/calls/topgrade"; n=\$(( \$(cat "\$c" 2>/dev/null || echo 0) + 1 )); echo "\$n" > "\$c"
if ((n <= ${2:-0})); then echo "Download (curl) error for 'https://download.opensuse.org/x.rpm': Timeout was reached"; echo "System update: FAILED"; exit 1; fi
printf '―― Summary ――\nSystem update: OK\n'
EOF
  chmod +x "$T/bin/topgrade"
  printf '#!/usr/bin/env bash\nexit %s\n' "${ZYPPER_NEEDS_REBOOT:-0}" > "$T/bin/zypper"  # 102: a reboot is needed
  chmod +x "$T/bin/zypper"
}
run() { OUT=$(TOPGRADE_NIGHTLY_TEST_ROOT="$T" bash "$wrapper" 2>&1); RC=$?; STATUS=$(cut -d' ' -f2 "$T/var/lib/topgrade-status" 2>/dev/null); PENDING=$(cut -d' ' -f3 "$T/var/lib/topgrade-status" 2>/dev/null); }
calls() { cat "$T/calls/$1" 2>/dev/null || echo 0; }
check() {  # check <name> <condition...>
  local name=$1; shift
  if "$@"; then pass=$((pass + 1)); echo "ok   $name"; else fail=$((fail + 1)); echo "FAIL $name"; printf '     %s\n' "$OUT" | tail -n 15; fi
}
has() { grep -qE -- "$1" <<<"$OUT"; }

setup recovered; mkhook 10-ok 0; mkhook 45-mcp-tools 1; run
check "recovered hook: run succeeds" test "$RC" -eq 0
check "  status ok" test "$STATUS" = ok
check "  hook ran twice" test "$(calls 45-mcp-tools)" -eq 2
check "  warning line" has 'post hook 45-mcp-tools: recovered on attempt 2 \(warning: an earlier attempt failed on the network\): UP_TO_DATE'
check "  first attempt noted as deferred" has '45-mcp-tools: network failure, retried later'
check "  healthy hook ran once" test "$(calls 10-ok)" -eq 1

setup persistent; mkhook 45-mcp-tools always; mkhook 60-ok 0; run
check "persistent network failure: run fails" test "$RC" -eq 1
check "  status failed" test "$STATUS" = failed
check "  three attempts" test "$(calls 45-mcp-tools)" -eq 3
check "  final failure line" has 'post hook 45-mcp-tools: failed after 3 attempts \(network: FAILED: uv tools oci-cli\)'
check "  other hook unaffected" test "$(calls 60-ok)" -eq 1

setup other; mkhook 40-broken error; run
check "non-network failure: run fails" test "$RC" -eq 1
check "  no retry" test "$(calls 40-broken)" -eq 1
check "  failed line" has 'post hook 40-broken: failed \(FAILED: permission denied'

setup topgrade 1; mkhook 10-ok 0; run
check "topgrade network failure recovers: run succeeds" test "$RC" -eq 0
check "  topgrade ran twice" test "$(calls topgrade)" -eq 2
check "  warning line" has 'topgrade: recovered on attempt 2'

setup badconfig; touch "$T/bad-config"; mkhook 10-ok 0; run
check "config topgrade rejects: run fails" test "$RC" -eq 1
check "  topgrade not run" test "$(calls topgrade)" -eq 0
check "  rejected line" has 'topgrade: config .*nightly.toml rejected, update skipped \(ERROR Failed to deserialize'
check "  breaking-change notice skipped" test "$(cat "$T/calls/skip-notice")" = true

setup topgradedown 5; run
check "topgrade keeps failing on the network: run fails" test "$RC" -eq 1
check "  three topgrade attempts" test "$(calls topgrade)" -eq 3
check "  final line" has 'topgrade: failed after 3 attempts \(network\)'

setup multi; mkhook 80-services multi; run
check "multi-service hook: run succeeds" test "$RC" -eq 0
check "  one line per service" has 'post hook 80-services: CHANGED: syncthing 2.1.7 -> 2.1.8'
check "  second service line" has 'post hook 80-services: UP_TO_DATE: caddy 2.11.4'
check "  summary line" has 'post hook 80-services: services: 2 checked'
check "  no progress noise" bash -c '! grep -q "80-services: some progress" <<<"$1"' _ "$OUT"

setup multifail; mkhook 80-services multifail; run
check "multi-service hook failure: run fails" test "$RC" -eq 1
check "  failed service line" has 'post hook 80-services: FAILED: transmission-daemon@u not active'
check "  healthy service line" has 'post hook 80-services: UP_TO_DATE: caddy'
check "  failure summary" has 'post hook 80-services: failed \(FAILED: 1 of 2 services\)'

# REBOOT stays false in every test (the gate then answers "automatic reboot is off"): never a real reboot
setup always; mkhook 10-ok 0; echo 'REBOOT_ALWAYS=true' >> "$T/etc/topgrade/nightly.conf"; run
check "reboot always: run succeeds" test "$RC" -eq 0
check "  reboot requested" has 'reboot: nightly reboot \(REBOOT_ALWAYS\)'
check "  reboot pending in the status" test "$PENDING" = yes
check "  gates still apply" has 'reboot needed, pending: automatic reboot is off'

ZYPPER_NEEDS_REBOOT=102 setup alwaysneeded; mkhook 10-ok 0; echo 'REBOOT_ALWAYS=true' >> "$T/etc/topgrade/nightly.conf"; run
check "reboot always when an update needs one anyway: no extra line" bash -c '! grep -q "REBOOT_ALWAYS" <<<"$1"' _ "$OUT"
check "  reboot pending in the status" test "$PENDING" = yes

setup alwayswatched; mkhook 10-ok 0; echo 'REBOOT_ALWAYS=true' >> "$T/etc/topgrade/nightly.conf"
OUT=$(TOPGRADE_NIGHTLY_WATCHED=1 TOPGRADE_NIGHTLY_TEST_ROOT="$T" bash "$wrapper" 2>&1); RC=$?
check "reboot always, watched run (update-system): no forced reboot" bash -c '! grep -q "REBOOT_ALWAYS" <<<"$1"' _ "$OUT"

setup alwaysfail; mkhook 40-broken error; echo 'REBOOT_ALWAYS=true' >> "$T/etc/topgrade/nightly.conf"; run
check "reboot always, failed run: run fails" test "$RC" -eq 1
check "  no reboot line after a failure" bash -c '! grep -q "reboot: needed" <<<"$1"' _ "$OUT"

setup syswaitidle; mkhook 10-ok 0
printf '#!/usr/bin/env bash\necho inactive\n' > "$T/bin/systemctl"
chmod +x "$T/bin/systemctl"
printf 'WAIT_UNITS="system:glimmersteig-sprites.service"\nWAIT_MAX_MIN=0\n' >> "$T/etc/topgrade/nightly.conf"
run
check "system wait unit inactive: run succeeds" test "$RC" -eq 0
check "  status ok" test "$STATUS" = ok
check "  no start wait note" bash -c '! grep -q "start: still running" <<<"$1"' _ "$OUT"

setup syswaitbusy; mkhook 10-ok 0
printf '#!/usr/bin/env bash\necho activating\n' > "$T/bin/systemctl"
chmod +x "$T/bin/systemctl"
printf 'WAIT_UNITS="system:glimmersteig-sprites.service"\nWAIT_MAX_MIN=0\n' >> "$T/etc/topgrade/nightly.conf"
run
check "system wait unit busy: run continues safely after wait" test "$RC" -eq 0
check "  status ok" test "$STATUS" = ok
check "  logs wait unit name" has 'start: still running after 0 min: glimmersteig-sprites\.service'

echo "$pass passed, $fail failed"
((fail == 0))
