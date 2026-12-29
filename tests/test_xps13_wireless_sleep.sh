#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "$0")/.." && pwd)
script="$repo_root/roles/power_management/files/xps13-9310-wireless.sleep"

bash -n "$script"
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck -S warning "$script"
fi

# Extract hci_uart_unload_crashes() directly so the test exercises the real implementation.
fn_def=$(awk '/^hci_uart_unload_crashes\(\) \{/,/^\}/' "$script")
[[ -n $fn_def ]] || { echo "FAIL: could not extract hci_uart_unload_crashes()" >&2; exit 1; }
eval "$fn_def"

assert_crashes() {
  local kver=$1
  if hci_uart_unload_crashes "$kver"; then
    echo "PASS: unsafe kernel '$kver'"
  else
    echo "FAIL: expected '$kver' to be flagged unsafe" >&2
    exit 1
  fi
}

assert_safe() {
  local kver=$1
  if hci_uart_unload_crashes "$kver"; then
    echo "FAIL: expected '$kver' to be flagged safe" >&2
    exit 1
  else
    echo "PASS: safe kernel '$kver'"
  fi
}

for kver in 7.3.7 7.3.7-1-default 7.3.8 7.3.8-1-default 7.3.9 7.3.9-1-default; do
  assert_crashes "$kver"
done

for kver in 7.3.5-2-default 7.3.6-1-default 7.3.10 7.3.10-1-default 7.3.11-1-default 7.3.70-1-default 7.4.0-1-default ""; do
  assert_safe "$kver"
done

# Confirm the pre hook guards modprobe -r hci_uart with hci_uart_unload_crashes.
awk '
  /if hci_uart_unload_crashes/ { seen_guard=1; next }
  /modprobe -r hci_uart/ {
    if (!seen_guard) {
      print "FAIL: modprobe -r hci_uart is not guarded by hci_uart_unload_crashes" > "/dev/stderr"
      exit 1
    }
    matched=1
  }
  END {
    if (!matched) {
      print "FAIL: did not find guarded modprobe -r hci_uart" > "/dev/stderr"
      exit 1
    }
  }
' "$script"
echo "PASS: pre hook guards modprobe -r hci_uart"

# Confirm both post modprobe calls are guarded by [ ! -d /sys/module/... ].
grep -q 'modprobe ath11k_pci' < <(grep -A1 -F '[ ! -d /sys/module/ath11k_pci ]' "$script") \
  || { echo "FAIL: post modprobe ath11k_pci is not guarded" >&2; exit 1; }
grep -q 'modprobe hci_uart' < <(grep -A1 -F '[ ! -d /sys/module/hci_uart ]' "$script") \
  || { echo "FAIL: post modprobe hci_uart is not guarded" >&2; exit 1; }
echo "PASS: post hook guards both modprobe calls"

echo "ALL TESTS PASSED"
