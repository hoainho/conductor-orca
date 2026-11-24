#!/bin/bash
# Disposable source build + local-only outbound fixtures. Never activates a daemon.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
package="$root/scripts/code-summary-budget"
upstream=${1:-$HOME/Document/Personal/nano-brain-go}
base=49e058f3869df010f512a516a1bbab540804ff89
scratch=$(mktemp -d /tmp/nano-summary-budget-verify.XXXXXX)
container="nano-summary-budget-verify-$$"
started=0
cleanup() {
  status=$?
  trap - EXIT
  if [[ $started == 1 ]]; then
    if ! docker rm -f "$container" >/dev/null; then status=1; fi
    if remaining=$(docker ps -a --filter "name=^/${container}$" --format '{{.ID}}') && [[ -z $remaining ]]; then
      printf 'cleanup_container_absent=1\n'
    else
      printf 'cleanup_container_absent=unverified\n' >&2
      status=1
    fi
  fi
  if ! rm -rf "$scratch"; then status=1; fi
  if [[ ! -e $scratch ]]; then
    printf 'cleanup_copy_absent=1\n'
  else
    printf 'cleanup_copy_absent=0\n' >&2
    status=1
  fi
  exit "$status"
}
check_no_skips() {
  count=$(awk '/^[[:space:]]*--- SKIP:/ {n++} END {print n+0}' "$2")
  printf '%s_skip_count=%s\n' "$1" "$count"
  [[ $count == 0 ]]
}
trap cleanup EXIT
export GOTOOLCHAIN=go1.23.0 GOWORK=off
unset SUMMARY_FIXTURE_CHILD SUMMARY_FIXTURE_URL SUMMARY_FIXTURE_DB SUMMARY_DISPOSABLE_DSN
printf 'source_base=%s\ncopy=%s\n' "$base" "$scratch"
git -C "$upstream" archive "$base" | tar -xf - -C "$scratch"
git -C "$scratch" apply "$root/scripts/nano-brain-code-summary-nil-queue.patch"
cp "$package/red_test.go" "$scratch/internal/codesummarize/send_guard_red_test.go"
cd "$scratch"
# Prove nested skip records are counted, not silently accepted.
printf '    --- SKIP: fixture/nested (0.00s)\n' > nested-skip-control.log
if check_no_skips nested_control nested-skip-control.log; then
  printf 'refused: nested skip detector did not reject its control\n' >&2; exit 1
fi
printf '%s\n' '+ go test ./internal/codesummarize -run ^TestSendBudgetUnscopedCannotSend$ -count=1 (expected RED)'
set +e
go test ./internal/codesummarize -run '^TestSendBudgetUnscopedCannotSend$' -count=1 > red.log 2>&1
red=$?
set -e
cat red.log
printf 'red_exit=%s\n' "$red"
[[ $red != 0 ]]
grep -q 'unscoped content escaped:.*provider_requests=1' red.log
# Install the downstream guard only into this disposable copy.
git apply "$package/wiring.patch"
cp "$package/guard.go" internal/codesummarize/send_guard.go
cp "$package/guard_test.go" internal/codesummarize/send_guard_test.go
cp "$package/provenance_test.go" internal/codesummarize/send_guard_provenance_test.go
cp "$package/runtime_test.go" internal/codesummarize/send_guard_runtime_test.go
for mutation in M2_prefix M5_localday M9_nocaller; do
  case $mutation in
    M2_prefix) test_name=TestSendBudgetSiblingPrefix ;;
    M5_localday) test_name=TestSendBudgetUTCMidnight ;;
    M9_nocaller) test_name=TestSendBudgetQualifiedCaller ;;
  esac
  printf '+ %s: go test ./internal/codesummarize -run ^%s$ -count=1 -v (expected RED)\n' "$mutation" "$test_name"
  git apply --unidiff-zero "$package/mutations/$mutation.patch"
  set +e
  go test ./internal/codesummarize -run "^$test_name$" -count=1 -v > "$mutation.log" 2>&1
  mutation_exit=$?
  set -e
  cat "$mutation.log"
  printf '%s_exit=%s\n' "$mutation" "$mutation_exit"
  [[ $mutation_exit != 0 ]]
  grep -q -- "--- FAIL: $test_name" "$mutation.log"
  check_no_skips "$mutation" "$mutation.log"
  git apply -R --unidiff-zero "$package/mutations/$mutation.patch"
done
printf '%s\n' '+ go test ./internal/codesummarize -run ^TestSendBudget(SiblingPrefix|UTCMidnight|QualifiedCaller)$ -count=1 -v'
go test ./internal/codesummarize -run '^TestSendBudget(SiblingPrefix|UTCMidnight|QualifiedCaller)$' -count=1 -v | tee focused.log
check_no_skips focused focused.log
printf 'focused_exit=0\n'
printf '%s\n' '+ git apply inert.patch; go test guarded paths (expected RED)'
git apply "$package/inert.patch"
set +e
go test ./internal/codesummarize -run '^TestSendBudget' -count=1 > inert.log 2>&1
inert=$?
set -e
cat inert.log
printf 'inert_exit=%s\n' "$inert"
[[ $inert != 0 ]]
grep -q 'TestSendBudgetQuotaAndWorkspace' inert.log
git apply -R "$package/inert.patch"
# Newly-created, no volumes, unique loopback-only port; never nanobrain-pg.
docker image inspect pgvector/pgvector:pg16 >/dev/null
docker run --rm -d --name "$container" -e POSTGRES_HOST_AUTH_METHOD=trust \
  -e POSTGRES_DB=nanobrain_summary_fixture -p 127.0.0.1::5432 pgvector/pgvector:pg16
started=1
port=$(docker port "$container" 5432/tcp | awk -F: '{print $NF}')
[[ $port =~ ^[0-9]+$ ]]
dsn="postgres://postgres@127.0.0.1:$port/nanobrain_summary_fixture?sslmode=disable"
# Host TCP becomes ready only after initdb's temporary socket-only server exits.
ready=0
for ((i=0; i<30; i++)); do
  if PGCONNECT_TIMEOUT=1 psql "$dsn" -Atc 'SELECT 1' >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
[[ $ready == 1 ]]
printf 'disposable_container=%s loopback_port=%s\n' "$container" "$port"
# Only this freshly-created database is passed to the native runtime fixture.
printf '%s\n' '+ go test -race ./internal/codesummarize -count=1 -v'
go test -race ./internal/codesummarize -count=1 -v | tee green.log
check_no_skips green green.log
printf 'green_exit=0\n'
printf '%s\n' '+ CGO_ENABLED=0 go build -trimpath -o nano-brain-budget ./cmd/nano-brain'
CGO_ENABLED=0 go build -trimpath -o nano-brain-budget ./cmd/nano-brain
printf 'build_exit=0\n'
shasum -a 256 nano-brain-budget
printf '%s\n' '+ go test -c -tags summaryfixture -o summary-runtime.test ./internal/codesummarize'
go test -c -tags summaryfixture -o summary-runtime.test ./internal/codesummarize
printf 'native_fixture_build_exit=0\n'
printf '%s\n' '+ SUMMARY_DISPOSABLE_DSN=<owned-container> ./summary-runtime.test -test.run ^TestSendBudgetNativeRuntime$ -test.v'
SUMMARY_DISPOSABLE_DSN="$dsn" ./summary-runtime.test -test.run '^TestSendBudgetNativeRuntime$' -test.v | tee runtime.log
check_no_skips native_runtime runtime.log
printf 'native_runtime_exit=0\nactivation=OFF\npaid_summary_requests=0\n'
