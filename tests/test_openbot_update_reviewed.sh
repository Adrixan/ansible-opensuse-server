#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "$0")/.." && pwd)
script="$repo_root/roles/openbot/files/openbot-update"
request_script="$repo_root/roles/openbot/files/openbot-update-request"
defaults="$repo_root/roles/openbot/defaults/main.yml"

bash -n "$script"
bash -n "$request_script"
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck -S warning -x "$script" "$request_script"
fi

# Extract is_reviewed() directly from openbot-update so the test exercises the real implementation.
fn_def=$(awk '/^is_reviewed\(\) \{/,/^\}/' "$script")
[[ -n $fn_def ]] || { echo "FAIL: could not extract is_reviewed()" >&2; exit 1; }
eval "$fn_def"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

printf 'alpha\n' >"$tmp/packages.txt"
printf 'beta\n' >"$tmp/optional-packages.txt"
printf 'gamma\n' >"$tmp/extra.txt"
sum_alpha=$(sha256sum "$tmp/packages.txt" | awk '{print $1}')
sum_beta=$(sha256sum "$tmp/optional-packages.txt" | awk '{print $1}')
sum_gamma=$(sha256sum "$tmp/extra.txt" | awk '{print $1}')

REVIEWED="$tmp/reviewed-hosting.sha256"
cat >"$REVIEWED" <<EOF
# Managed comment

   # indented comment
${sum_alpha}  packages.txt
${sum_beta}	optional-packages.txt
${sum_gamma}  extra.txt trailing
EOF

assert_ok() {
  local label=$1; shift
  if "$@"; then
    echo "PASS: $label"
  else
    echo "FAIL: $label (expected success)" >&2
    exit 1
  fi
}

assert_fail() {
  local label=$1; shift
  if "$@"; then
    echo "FAIL: $label (expected failure)" >&2
    exit 1
  else
    echo "PASS: $label"
  fi
}

assert_ok "exact hash and filename match (spaces)" is_reviewed "packages.txt" "$tmp/packages.txt"
assert_ok "exact hash and filename match (tab)" is_reviewed "optional-packages.txt" "$tmp/optional-packages.txt"
assert_fail "matching hash with wrong filename" is_reviewed "openbot.service" "$tmp/packages.txt"
assert_fail "extra-column malformed line rejected" is_reviewed "extra.txt" "$tmp/extra.txt"

printf 'unreviewed\n' >"$tmp/unreviewed.txt"
assert_fail "unreviewed hash rejected" is_reviewed "packages.txt" "$tmp/unreviewed.txt"

REVIEWED="$tmp/does-not-exist.sha256"
assert_fail "missing reviewed file rejected" is_reviewed "packages.txt" "$tmp/packages.txt"

REVIEWED="$tmp/unreadable.sha256"
printf '%s  packages.txt\n' "$sum_alpha" >"$REVIEWED"
chmod 000 "$REVIEWED"
if [[ $(id -u) -ne 0 ]]; then
  assert_fail "unreadable reviewed file rejected" is_reviewed "packages.txt" "$tmp/packages.txt"
else
  echo "SKIP: unreadable file check (running as root)"
fi

assert_ok "openbot-update defaults cooldown to 0 h" grep -q '^COOLDOWN=\${OPENBOT_COOLDOWN_HOURS:-0}$' "$script"
assert_ok "defaults set openbot_cooldown_hours: 0" grep -q '^openbot_cooldown_hours: 0$' "$defaults"
assert_ok "defaults set openbot_update_weekday: \"\"" grep -q '^openbot_update_weekday: ""$' "$defaults"

echo "ALL TESTS PASSED"
