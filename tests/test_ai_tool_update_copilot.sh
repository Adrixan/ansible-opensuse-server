#!/usr/bin/env bash
# Tests for the copilot case of roles/ai_desktop/files/ai-tool-update with fake npm, osv-scanner, cooldown
# helper and Copilot CLI (no network, nothing installed).
# Run: bash tests/test_ai_tool_update_copilot.sh <empty scratch dir>
set -uo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
work=${1:?scratch dir missing}
mkdir -p "$work" && work=$(cd "$work" && pwd)
pass=0 fail=0

# The helper with the cooldown lookup pointed at a fake that prints $work/target (empty: no release)
sed "s|^readonly HELPER=.*|readonly HELPER=$work/release-past-cooldown|" "$repo/roles/ai_desktop/files/ai-tool-update" >"$work/ai-tool-update"
chmod +x "$work/ai-tool-update"
grep -q "HELPER=$work/" "$work/ai-tool-update" || { echo "HELPER line not replaced"; exit 1; }
cat >"$work/release-past-cooldown" <<'EOF'
import pathlib, sys
t = pathlib.Path(__file__).with_name("target").read_text().strip()
sys.exit(1) if not t else print(t)
EOF

mkdir -p "$work/bin"
# fake npm: `install -g --prefix P pkg@V` writes a copilot reporting V into P/bin; `audit --json` reports
# $work/audit findings ("err": invalid output); resolve fails when $work/resolve says "fail"
cat >"$work/bin/npm" <<'EOF'
#!/usr/bin/env bash
w=$(cd "$(dirname "$0")/.." && pwd)
echo "$*" >>"$w/calls"
case $1 in
install)
  if [[ $* == *--package-lock-only* ]]; then
    [[ $(cat "$w/resolve") == fail ]] && exit 1
    echo '{"lockfileVersion":3}' >package-lock.json; exit 0
  fi
  [[ $2 == -g && $3 == --prefix ]] || exit 2
  v=${5##*@}; mkdir -p "$4/bin"
  printf '#!/bin/sh\necho "GitHub Copilot CLI %s."\n' "$v" >"$4/bin/copilot"; chmod +x "$4/bin/copilot" ;;
audit)
  a=$(cat "$w/audit"); [[ $a == err ]] && { echo 'npm error'; exit 1; }
  printf '{"metadata":{"vulnerabilities":{"total":%s}}}\n' "$a"; ((a == 0)) ;;
*) exit 2 ;;
esac
EOF
# fake osv-scanner: exits with the code in $work/osv
# shellcheck disable=SC2016 # expands in the fake, not here
printf '#!/bin/sh\nexit "$(cat "$(dirname "$0")/../osv")"\n' >"$work/bin/osv-scanner"
chmod +x "$work/bin/npm" "$work/bin/osv-scanner"

run() { # run <name> <installed|-> <target> <audit> <osv> <resolve> <want rc> <want line regex> [--check]
  local name=$1 inst=$2 out rc home="$work/home"
  rm -rf "$home" "$work/calls"; mkdir -p "$home/.local/bin"
  [[ $inst == - ]] || { printf '#!/bin/sh\necho "GitHub Copilot CLI %s."\n' "$inst" >"$home/.local/bin/copilot"; chmod +x "$home/.local/bin/copilot"; }
  echo "$3" >"$work/target"; echo "$4" >"$work/audit"; echo "$5" >"$work/osv"; echo "$6" >"$work/resolve"
  out=$(HOME="$home" PATH="$work/bin:/usr/bin:/bin" "$work/ai-tool-update" copilot 24 ${9:+"$9"} 2>&1); rc=$?
  if [[ $rc == "$7" && $(tail -n 1 <<<"$out") =~ $8 ]]; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1)); echo "FAIL $name: rc=$rc out=$out"
  fi
}

run current        1.0.122 1.0.122 0 0 ok 0 '^UP_TO_DATE: copilot 1.0.122$'
run never-down     1.0.130 1.0.122 0 0 ok 0 '^UP_TO_DATE: copilot 1.0.130$'
run upgrade        1.0.100 1.0.122 0 0 ok 0 '^CHANGED: copilot 1.0.100 -> 1.0.122$'
run fresh          -       1.0.122 0 0 ok 0 '^CHANGED: copilot installed 1.0.122$'
run check-upgrade  1.0.100 1.0.122 0 0 ok 0 '^CHANGED: would upgrade copilot 1.0.100 -> 1.0.122$' --check
run check-fresh    -       1.0.122 0 0 ok 0 '^CHANGED: would install copilot 1.0.122$' --check
run npm-findings   1.0.100 1.0.122 3 0 ok 1 '^HELD: copilot 1.0.122 kept back, npm audit reports 3 advisories; 1.0.100 stays$'
run osv-findings   1.0.100 1.0.122 0 1 ok 1 '^HELD: copilot 1.0.122 kept back, osv-scanner reports advisories; 1.0.100 stays$'
run check-held     1.0.100 1.0.122 2 0 ok 1 '^HELD: ' --check
run osv-error      1.0.100 1.0.122 0 127 ok 1 '^ERROR: osv-scanner failed \(127\)'
run audit-error    1.0.100 1.0.122 err 0 ok 1 '^ERROR: npm audit failed'
run resolve-error  1.0.100 1.0.122 0 0 fail 1 '^ERROR: npm cannot resolve @github/copilot@1.0.122$'
run no-release     1.0.100 ''      0 0 ok 1 '^ERROR: no Copilot CLI release past the 24 h cooldown found, 1.0.100 kept$'
run bad-version    1.0.100 'x1'    0 0 ok 1 "^ERROR: unexpected Copilot CLI version 'x1'$"

# a held or checked run never installs
run held-no-install 1.0.100 1.0.122 1 0 ok 1 '^HELD: '
if grep -q -- '^install -g' "$work/calls"; then fail=$((fail + 1)); echo "FAIL held run installed"; else pass=$((pass + 1)); fi
run check-no-install 1.0.100 1.0.122 0 0 ok 0 '^CHANGED: would' --check
if grep -q -- '^install -g' "$work/calls"; then fail=$((fail + 1)); echo "FAIL check run installed"; else pass=$((pass + 1)); fi

echo "passed $pass, failed $fail"
((fail == 0))
