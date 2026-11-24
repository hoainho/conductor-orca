#!/usr/bin/env bash
# Inject the omp MiniMax API key into the launchd environment and safely restart nano-brain.
set -euo pipefail

label=dev.nanobrain.personal
domain="gui/$(id -u)"
key=$(omp auth export 2>/dev/null | jq -er '.credentials[] | select(.provider == "minimax-code") | .credential | (.key // .apiKey // .api_key)')
trap 'unset key' EXIT

old_pid=$(launchctl print "$domain/$label" 2>/dev/null | awk '/pid =/ {print $3; exit}')
launchctl setenv NANO_BRAIN_CODE_SUMMARIZE_API_KEY "$key"
key_chars=$(launchctl getenv NANO_BRAIN_CODE_SUMMARIZE_API_KEY | awk '{print length}')
printf 'launchd_key_chars=%s\n' "$key_chars"

launchctl kickstart -k "$domain/$label"

for _ in $(seq 1 30); do
  if health=$(curl -fsS http://localhost:3101/health 2>/dev/null); then
    new_pid=$(launchctl print "$domain/$label" 2>/dev/null | awk '/pid =/ {print $3; exit}')
    printf 'old_pid=%s new_pid=%s\n' "${old_pid:-unknown}" "${new_pid:-unknown}"
    jq '{status,ready,version,workspace_count}' <<<"$health"
    exit 0
  fi
  sleep 1
done

printf 'nano-brain did not become healthy within 30 seconds\n' >&2
exit 1
