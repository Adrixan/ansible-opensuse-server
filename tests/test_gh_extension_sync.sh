#!/usr/bin/env bash
# Tests for roles/github_cli/files/gh-extension-sync against a local upstream repository whose commits carry
# chosen committer dates (no network, nothing outside the scratch dir).
# Run: bash tests/test_gh_extension_sync.sh <empty scratch dir>
set -uo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
work=${1:?scratch dir missing}
mkdir -p "$work" && work=$(cd "$work" && pwd)
sync="$repo/roles/github_cli/files/gh-extension-sync"
pass=0 fail=0
export HOME="$work/home" XDG_DATA_HOME="$work/home/.local/share" GH_EXTENSION_SYNC_URL_BASE="file://$work/up"
export GIT_CONFIG_GLOBAL="$work/gitconfig" GIT_CONFIG_NOSYSTEM=1
git config --file "$GIT_CONFIG_GLOBAL" user.name test
git config --file "$GIT_CONFIG_GLOBAL" user.email test@example.invalid
git config --file "$GIT_CONFIG_GLOBAL" init.defaultBranch main
git config --file "$GIT_CONFIG_GLOBAL" protocol.file.allow always
mkdir -p "$HOME"
up="$work/up/acme/gh-demo.git" src="$work/src"
ext="$XDG_DATA_HOME/gh/extensions/gh-demo"

check() {  # check <label> <expected exit> <expected output regex> -- cmd...
  local label=$1 want_rc=$2 want_re=$3; shift 4
  local out rc
  out=$("$@" 2>&1); rc=$?
  if [[ $rc == "$want_rc" && $out =~ $want_re ]]; then pass=$((pass + 1)); else
    fail=$((fail + 1)); echo "FAIL $label: rc=$rc (want $want_rc) out=$out (want /$want_re/)"; fi
}
commit() {  # commit <age in hours> <content> [nopush]: new commit in src dated that many hours ago, pushed upstream
  local d; d=$(date -d "-$1 hours" --iso-8601=seconds)
  printf '#!/bin/sh\necho %s\n' "$2" >"$src/gh-demo"; chmod +x "$src/gh-demo"
  git -C "$src" add gh-demo
  GIT_COMMITTER_DATE="$d" GIT_AUTHOR_DATE="$d" git -C "$src" commit -q -m "$2"
  [[ ${3:-} == nopush ]] || git -C "$src" push -q origin HEAD:main
  git -C "$src" rev-parse HEAD
}
pins() { find "$ext" -maxdepth 1 -name '.pin-*' -printf '%f\n' 2>/dev/null; }

mkdir -p "$(dirname "$up")" && git init -q --bare "$up"
git init -q "$src" && git -C "$src" remote add origin "$up"

check "usage: bad repo" 2 'usage' -- "$sync" acme/demo 24
check "usage: bad hours" 2 'hours' -- "$sync" acme/gh-demo x
check "usage: bad flag" 2 'unknown' -- "$sync" acme/gh-demo 24 --yes

young=$(commit 2 v-young)
check "install: only young commits held" 1 '^HELD: gh-demo no commit older than 24 h' -- "$sync" acme/gh-demo 24
if [[ ! -e $ext ]]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL held install left $ext"; fi

# Rebuild upstream: an old commit, then a young one on top
rm -rf "$up" "$src"; git init -q --bare "$up"; git init -q "$src"; git -C "$src" remote add origin "$up"
old1=$(commit 72 v1)
young=$(commit 2 v2-young)
check "check: would install the old commit" 0 "^CHANGED: would install gh-demo ${old1:0:12}" -- "$sync" acme/gh-demo 24 --check
if [[ ! -e $ext ]]; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL --check installed"; fi
check "install: newest past cooldown" 0 "^INSTALLED: gh-demo ${old1:0:12}" -- "$sync" acme/gh-demo 24
check "install: checked out" 0 "^${old1}\$" -- git -C "$ext" rev-parse HEAD
check "install: one pin for HEAD" 0 "^\.pin-${old1}\$" -- pins
check "rerun: up to date" 0 "^UP_TO_DATE: gh-demo ${old1:0:12}" -- "$sync" acme/gh-demo 24

# The young commit ages past the cooldown when the cooldown is shorter
check "check: would update" 0 "^CHANGED: would update gh-demo ${old1:0:12} -> ${young:0:12}" -- "$sync" acme/gh-demo 1 --check
check "check left HEAD" 0 "^${old1}\$" -- git -C "$ext" rev-parse HEAD
check "update: moves forward" 0 "^CHANGED: gh-demo ${old1:0:12} -> ${young:0:12}" -- "$sync" acme/gh-demo 1
check "update: pin moved" 0 "^\.pin-${young}\$" -- pins

# Never downgrade: with the 24 h cooldown again the target is older than HEAD
check "no downgrade" 0 "^UP_TO_DATE: gh-demo ${young:0:12}" -- "$sync" acme/gh-demo 24
check "no downgrade: HEAD kept" 0 "^${young}\$" -- git -C "$ext" rev-parse HEAD

# A missing pin (installed by plain `gh extension install`) is added without moving HEAD
rm -f "$ext"/.pin-*
check "pin restored" 0 "^CHANGED: gh-demo pin ${young:0:12}" -- "$sync" acme/gh-demo 24
check "pin restored: file" 0 "^\.pin-${young}\$" -- pins

# Local edits hold an update
new=$(commit 30 v3)  # child of young, dated 30 h back: the newest commit past the 24 h cooldown
echo "# local" >>"$ext/gh-demo"
check "local changes held" 1 "^HELD: gh-demo local changes" -- "$sync" acme/gh-demo 24
git -C "$ext" checkout -q -- gh-demo
check "update after reset" 0 "^CHANGED: gh-demo ${young:0:12} -> ${new:0:12}" -- "$sync" acme/gh-demo 24

# Rewritten upstream history is held for review
git -C "$src" checkout -q --orphan other
other=$(commit 48 rewritten nopush)
git -C "$src" push -q --force origin other:main
check "rewritten history held" 1 "^HELD: gh-demo history rewritten upstream" -- "$sync" acme/gh-demo 24
check "rewritten: HEAD kept" 0 "^${new}\$" -- git -C "$ext" rev-parse HEAD
: "$other"

# A non-git directory with the extension name (binary extension) is left alone
rm -rf "$ext"; mkdir -p "$ext"
check "binary extension held" 1 "^HELD: gh-demo .* not a git checkout" -- "$sync" acme/gh-demo 24

echo "gh-extension-sync: $pass passed, $fail failed"
((fail == 0))
