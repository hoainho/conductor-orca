#!/usr/bin/env bash
# Probe the existing omp MiniMax credential without printing or persisting it.
set -euo pipefail

eval "$("$(dirname "$0")/minimax-key.sh")"

probe() {
  local name=$1
  shift
  local response status body
  response=$(curl -sS -w $'\n%{http_code}' "$@")
  status=${response##*$'\n'}
  body=${response%$'\n'*}
  printf '%s_http=%s\n' "$name" "$status"
  case "$name" in
    models)
      jq '{model_count:(.data|length // 0), requested_model_present:([.data[]?.id]|index("MiniMax-M3.1-Flash")!=null), preview_present:([.data[]?.id]|index("MiniMax-M3.1-Flash-Preview")!=null), embedding_models:[.data[]?.id|select(test("embed";"i"))], error:(.error.message // null)}' <<<"$body"
      ;;
    chat)
      jq '{model:(.model // null), choices:(.choices|length // 0), usage:(.usage // null), error:(.error.message // null)}' <<<"$body"
      ;;
    embeddings)
      jq '{response_keys:keys, vector_count:(.vectors|length // .data|length // 0), vector_dimensions:(.vectors[0]|length // .data[0].embedding|length // 0), model:(.model // null), error:(.error.message // .base_resp.status_msg // null)}' <<<"$body"
      ;;
  esac
}

auth_header="Authorization: Bearer $NANO_BRAIN_CODE_SUMMARIZE_API_KEY"
if [[ ${1:-all} != embeddings-only ]]; then
  probe models https://api.minimax.io/v1/models -H "$auth_header"
  probe chat https://api.minimax.io/v1/chat/completions \
    -H "$auth_header" \
    -H 'Content-Type: application/json' \
    -d '{"model":"MiniMax-M3.1-Flash","messages":[{"role":"system","content":"Summarize code symbols briefly."},{"role":"user","content":"function add(a,b){return a+b}"}],"max_tokens":32,"stream":false}'
fi
probe embeddings https://api.minimax.io/v1/embeddings \
  -H "$auth_header" \
  -H 'Content-Type: application/json' \
  -d '{"model":"embo-01","texts":["embedding endpoint probe"],"type":"db"}'

unset NANO_BRAIN_CODE_SUMMARIZE_API_KEY auth_header
