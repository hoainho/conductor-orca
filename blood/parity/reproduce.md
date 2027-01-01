# Reproducing the local rehearsal

Use the repository root on macOS arm64, zsh, pinned v9 HEAD, Apple command line tools, Python 3.12 with v9 test dependencies, libyaml and pcre2 under /opt/homebrew/opt. No dependency manager, password lookup override, real account state, hosted service, dispatch or global configuration changes are required. Commands generate new evidence in this worktree. Keep the archived evidence separate. Allow several minutes. Run each section consecutively, except the indicated service terminal.

## Clean build

```zsh
export PYTHONDONTWRITEBYTECODE=1 GIT_OPTIONAL_LOCKS=0
umask 077
test "$(git rev-parse HEAD)" = 39f3e3b432c0abaca352bc638798f39101717fdb
git diff --exit-code HEAD
mkdir -p .scratch
D=$(mktemp -d "$PWD/.scratch/verify.XXXXXXXX")
# Use the existing archive or fetch it directly from the upstream release.
curl -q --proto '=https' -fsSL https://github.com/anomalyco/blood/releases/download/v0.0.29/blood-0.0.29-macos-arm64.tar.gz -o "$D/blood.tar.gz"
python3 -IB blood/rebuild.py "$D/blood.tar.gz" >"$D/paths" 2>"$D/build.log" || exit 1
W=$(head -1 "$D/paths")
C=$(tail -1 "$D/paths")
python3 -IB blood/independent_manifest.py "$W" "$C" >"$D/manifest.json"
```

The recorded run used `.scratch/blood.tar.gz` with the same pinned digest. The rebuild verifies the archive, clones v9 into a new temporary working tree, copies durable sources and performs check, test, lint and offline release compilation. W is the binary tree, C the separately assembled toolkit. Keep config, hooks, schemas, native-bin and the launch hardlink together. Access to a real account database directory is prohibited in this rehearsal. Run account-backed commands only through the tests below.

## Focused checks

```zsh
set -e
for t in guard_cases storage_cases sweep_cases decision_cases routes_cases public_cases glue_cases diagnostic_cases external_cases installed_external no_provider_cases installer_service_cases run_cases; do
  python3 -IB "blood/$t.py" "$W" "$C" >"$D/$t.txt"
done
for t in gate_cases account_boundary; do
  python3 -IB "blood/$t.py" "$C" >"$D/$t.txt"
done
for t in standalone_cases route_cases receipt_cases flag_cases session_cases observer_cases; do
  python3 -IB "blood/$t.py" "$W" >"$D/$t.txt"
done
python3 -IB tests/compatibility/run.py > "$D/reference.txt"
python3 -IB tests/compatibility/run.py --candidate-bin "$C/bin" > "$D/frozen.txt"
python3 -IB tests/compatibility/run.py --candidate-bin "$C/native-bin" > "$D/native.txt"
python3 -IB blood/health.py "$C" >"$D/health.txt"
# First command intentionally exposes the original snapshot difference.
python3 -IB blood/claude_cases.py "$W" "$C" >"$D/claude_cases.txt" || grep 'first mismatch 6' "$D/claude_cases.txt"
python3 -IB blood/claude_cases.py "$W" "$C" --native-command >"$D/claude-control.txt"
python3 -IB blood/guard_cases.py "$W" "$C" 16 >"$D/threshold.json"
python3 -IB blood/sweep_clock.py "$W" "$C" >"$D/clock.json"
unsetopt ERR_EXIT
```

The last two controls originally ran on intermediate builds. The UID diagnosis of the historical 336 can be replayed with the earlier 20-command release and a fresh output directory via `python3 -IB blood/account_matrix.py "$C20" "$D/account" > "$D/account.json"`. That exact build is historical. Its manifest and original results are retained under ../services. The test intercepts only model-route. For the current build use the UID comparison below.

## Method-level regression and controls

These tests intentionally return nonzero on observed failures. Keep every shard. Use the parser to detect missing tests and count subtest events. The same arguments were used with separate filenames for each build. The full run recorded here used the first complete core build, followed by targeted retesting and a full release rerun against the original v9 shards after fixes.

```zsh
function run_conductor_shards() {
  local label="$1" target="$2" pattern="$3"
  shift 3
  for i in 0 1 2 3 4; do
    python3 -IB blood/regression.py "$target" "$i/5" "$pattern" --deny-host-inventory "$@" >"$D/$label-$i.log" 2>&1 &
  done
  wait
}
run_conductor_shards v9 . .
run_conductor_shards release "$C" .
run_conductor_shards account "$C" . --fixture-account "$W"
for side in release account; do
  python3 -IB blood/service_results.py "$D"/v9-*.log -- "$D"/$side-*.log > "$D/full-$side.json"
done
subset='^tests[.]test_(dispatch|quota_cli)[.]'
run_conductor_shards uidv9 . "$subset" --uid-account
run_conductor_shards uidrelease "$C" "$subset"
python3 -IB blood/service_results.py "$D"/uidv9-*.log -- "$D"/uidrelease-*.log > "$D/uid.json"
run_conductor_shards equivalent "$C" "$subset" --fixture-account "$W" --fixture-services
run_conductor_shards oracle . "$subset"
python3 -IB blood/service_results.py "$D"/oracle-*.log -- "$D"/equivalent-*.log > "$D/equivalent.json"
for src in . "$C"; do
  python3 -IB blood/regression.py "$src" 0/1 'test_disk_gc_daily.*(test_daily_alerts_changed|test_v7_approval)' --deny-host-inventory --daily-package
done
```

For the recorded equivalent subset, service_results.parsed checked all shards against the original v9 full run, which passed all 408 selected methods. The UID control removes exactly one assignment in the disposable test provider. The separate equivalent build compiles only against a synthetic account and synthetic service identities. Do not put those artifacts in a runtime toolkit.

## Isolated NanoBrain and timing

In another terminal from the same root use `sh blood/memory_instance.sh "$(command -v nano-brain)"` with the pinned binary. It prints a fresh /private/tmp/cbnb.* path. The script consolidates the build and run steps used in this trial. The original trial invoked those stages separately. Check build.log and brain.log in that new directory for readiness. Stop the foreground script with Ctrl-C after all tests. The server and PostgreSQL cluster are disposable. Never use an existing workspace or daemon.

```zsh
# Set N to the new private path printed above, with no trailing slash.
set -e
python3 -IB blood/memory_restart.py "$C" "$N" >"$D/restart.json"
python3 -IB blood/threeway.py "$W" "$C" "$N" >"$D/threeway.json"
python3 -IB blood/dispatch_cases.py "$W" "$C" "$N" 31 >"$D/dispatch.json"
python3 -IB blood/memory_cases.py "$C" "$N" >"$D/memory.json"
python3 -IB blood/memory_lost_ack.py "$C" "$N" >"$D/lost-ack.json"
python3 -IB blood/memory_compat.py "$W" "$C" "$N" >"$D/memory_compat.txt"
```

No live prompts, device/account files, source or tool output are sent to the test API. The compatibility replay uses trusted local test doubles, including Python for the oracle and fake providers. Denial proofs are the separate sandboxed direct, public and installed suites. Never execute the production dispatch CLI against real tools to reproduce these numbers.


For the exact archived candidate, run `sh blood/parity/verify.sh .scratch/parity/paths .scratch/parity/build.log` from the original worktree. A fresh build may have a different binary hash and absolute paths. Compare its new manifest separately.
