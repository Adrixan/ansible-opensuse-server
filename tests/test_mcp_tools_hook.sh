#!/usr/bin/env bash
# Tests for roles/ai_workstation/templates/hook-post-mcp-tools.j2 with a fake uv.
# Run: bash tests/test_mcp_tools_hook.sh <empty scratch dir>
set -uo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
work=${1:?scratch dir missing}
mkdir -p "$work" && work=$(cd "$work" && pwd)
pass=0 fail=0

hook="$work/hook"
sed -e '1{/^#jinja2:/d}' -e 's/{{ ansible_managed }}/test render/' -e "s/{{ ai_workstation_user | quote }}/$(id -un)/" \
    -e "s/{{ ai_workstation_user }}/$(id -un)/" "$repo/roles/ai_workstation/templates/hook-post-mcp-tools.j2" > "$hook"
chmod +x "$hook"
grep -q '{{' "$hook" && { echo "template not fully rendered"; exit 1; }

# fake uv: tools and their behaviour in $work/tools ("name mode"); modes: same, new, flaky<N> (N network
# failures, then success), net (always a network timeout), err (a non-network error). Calls go to $work/calls.
cat > "$work/uv" <<'EOF'
#!/usr/bin/env bash
d=$(dirname "$0")
echo "$*" >> "$d/calls"
if [[ $1 == tool && $2 == list ]]; then
  while read -r n m; do echo "$n v1.0.0"; echo "- $n"; done < "$d/tools"; exit 0
fi
[[ $1 == tool && $2 == upgrade ]] || exit 2
mode=$(awk -v t="$3" '$1 == t {print $2}' "$d/tools")
n=$(grep -c "^tool upgrade $3\$" "$d/calls")
case $mode in
  same) echo "Nothing to upgrade"; exit 0 ;;
  new) echo "Updated $3 v1.0.0 -> v1.1.0"; exit 0 ;;
  flaky*) k=${mode#flaky}; if ((n <= k)); then printf 'error: Failed to upgrade %s\n  Caused by: Request failed after 3 retries\n  Caused by: Failed to fetch: https://pypi.org/simple/%s/\n  Caused by: operation timed out\n' "$3" "$3" >&2; exit 1; fi
          echo "Updated $3 v1.0.0 -> v1.1.0"; exit 0 ;;
  net) printf 'error: Failed to upgrade %s\n  Caused by: Failed to fetch: https://pypi.org/simple/%s/\n  Caused by: operation timed out\n' "$3" "$3" >&2; exit 1 ;;
  err) echo "error: Failed to upgrade $3: No solution found when resolving dependencies" >&2; exit 1 ;;
esac
EOF
chmod +x "$work/uv"

run() {  # run <name> <expected exit> <expected last-line regex> <tools...>: one case
  local name=$1 want_rc=$2 want_re=$3 out rc; shift 3
  printf '%s\n' "$@" > "$work/tools"; : > "$work/calls"
  out=$(HOOK_UV="$work/uv" HOOK_NET_WAIT=0 HOOK_RUN_AS="$(id -un)" "$hook" 2>&1); rc=$?
  LAST_OUT=$out
  if [[ $rc == "$want_rc" ]] && tail -n 1 <<<"$out" | grep -qE "$want_re"; then pass=$((pass + 1)); echo "ok   $name"
  else fail=$((fail + 1)); echo "FAIL $name (exit $rc)"; printf '     %s\n' "$out"; fi
}
calls() { grep -c "^tool upgrade $1\$" "$work/calls"; }
check() {  # check <name> <condition...>
  local name=$1; shift
  if "$@"; then pass=$((pass + 1)); echo "ok   $name"; else fail=$((fail + 1)); echo "FAIL $name"; fi
}

run "all unchanged" 0 '^UP_TO_DATE: uv tools \(2\)$' "a same" "b same"
run "one upgraded" 0 '^CHANGED: 1 of 2 uv tools upgraded \(b\), mcp-shared reloaded$' "a same" "b new"
run "network error, recovered in the hook" 0 '^WARN: oci-cli recovered after a network error; 1 of 2 uv tools upgraded \(oci-cli\)' "a same" "oci-cli flaky1"
check "  recovered tool was called twice" test "$(calls oci-cli)" -eq 2
check "  retry line names the cause" grep -q 'oci-cli: network error, retry in 0s' <<<"$LAST_OUT"
run "persistent network failure, others still upgraded" 1 '^FAILED: uv tools oci-cli \(1 of 3 uv tools upgraded \(c\)\)$' "a same" "oci-cli net" "c new"
check "  failing tool tried twice" test "$(calls oci-cli)" -eq 2
check "  tool after it still upgraded" test "$(calls c)" -eq 1
check "  failure is labelled network" grep -q 'oci-cli: FAILED (network:' <<<"$LAST_OUT"
run "non-network error: no retry" 1 '^FAILED: uv tools broken ' "broken err" "a same"
check "  broken tool tried once" test "$(calls broken)" -eq 1
check "  failure is labelled error" grep -q 'broken: FAILED (error:' <<<"$LAST_OUT"
run "network down: no more waiting" 1 '^FAILED: uv tools x y ' "x net" "y net" "z same"
check "  first tool tried twice" test "$(calls x)" -eq 2
check "  second tool tried once" test "$(calls y)" -eq 1
run "two misses inside, success on the wrapper's retry" 1 '^FAILED: uv tools oci-cli ' "oci-cli flaky2"
: # the wrapper's final pass runs the hook again: the third call succeeds
out=$(HOOK_UV="$work/uv" HOOK_NET_WAIT=0 HOOK_RUN_AS="$(id -un)" "$hook" 2>&1); rc=$?
check "  rerun of the hook succeeds" test "$rc" -eq 0
check "  rerun reports the upgrade" grep -qE '^CHANGED: 1 of 1 uv tools upgraded \(oci-cli\)' <<<"$(tail -n 1 <<<"$out")"

echo "$pass passed, $fail failed"
((fail == 0))
