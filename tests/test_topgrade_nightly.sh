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
c="$T/calls/topgrade"; n=\$(( \$(cat "\$c" 2>/dev/null || echo 0) + 1 )); echo "\$n" > "\$c"
if ((n <= ${2:-0})); then echo "Download (curl) error for 'https://download.opensuse.org/x.rpm': Timeout was reached"; echo "System update: FAILED"; exit 1; fi
printf '―― Summary ――\nSystem update: OK\n'
EOF
  chmod +x "$T/bin/topgrade"
}
run() { OUT=$(TOPGRADE_NIGHTLY_TEST_ROOT="$T" bash "$wrapper" 2>&1); RC=$?; STATUS=$(cut -d' ' -f2 "$T/var/lib/topgrade-status" 2>/dev/null); }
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

setup topgradedown 5; run
check "topgrade keeps failing on the network: run fails" test "$RC" -eq 1
check "  three topgrade attempts" test "$(calls topgrade)" -eq 3
check "  final line" has 'topgrade: failed after 3 attempts \(network\)'

echo "$pass passed, $fail failed"
((fail == 0))
