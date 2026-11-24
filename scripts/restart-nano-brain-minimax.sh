#!/usr/bin/env bash
# Retired: activation requires the outbound guard and authoritative quota proof.
set -euo pipefail
printf '%s\n' 'Refused: MiniMax activation is OFF; see docs/code-summary-send-budget.md.' >&2
exit 78
