#!/usr/bin/env bash
# Retired: direct probes bypass the runtime attempt ledger and quota gate.
set -euo pipefail
printf '%s\n' 'Refused: paid MiniMax probes are not authorized; use the local fixture verifier.' >&2
exit 78
