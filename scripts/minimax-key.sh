#!/usr/bin/env bash
# Prints a shell-escaped export for eval; the key is read from omp's credential
# store at call time and never written to a file.
key=$(omp auth export 2>/dev/null |
  jq -er '.credentials[] | select(.provider == "minimax-code") | .credential | (.key // .apiKey // .api_key)')
printf 'export NANO_BRAIN_CODE_SUMMARIZE_API_KEY=%q\n' "$key"
unset key
