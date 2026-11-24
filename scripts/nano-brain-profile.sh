#!/usr/bin/env bash
# Register, reindex, or report nano-brain workspaces for an Orca bot profile.
# usage: nano-brain-profile.sh <register|reindex|status> <profile.json> [repos_root]
# Workspace name = repo directory basename (nano-brain names a workspace after its root dir).
set -euo pipefail
action=${1:?register|reindex|status}
profile=${2:?profile json}
root=${3:-$HOME/Document/Personal}
nb_url=${NANO_BRAIN_URL:-http://localhost:3101}

case "$action" in
  register|reindex|status) ;;
  *) printf 'unsupported action: %s\n' "$action" >&2; exit 2 ;;
esac

hash_of() {
  curl -fsS "$nb_url/api/v1/workspaces" |
    jq -er --arg name "$1" '.workspaces[] | select(.name == $name) | .hash'
}

while IFS= read -r workspace; do
  repo_root="$root/$workspace"
  if [[ ! -d "$repo_root" ]]; then
    printf 'missing repo root: %s\n' "$repo_root" >&2
    exit 1
  fi
  if [[ "$(basename "$repo_root")" != "$workspace" ]]; then
    printf 'workspace must match repo basename: %s\n' "$workspace" >&2
    exit 1
  fi

  case $action in
    register)
      curl -fsS -X POST "$nb_url/api/v1/init" \
        -H 'Content-Type: application/json' \
        -d "$(jq -nc --arg root "$repo_root" '{root_path:$root}')" |
        jq -r '"registered \(.root_path | split("/")[-1]) \(.workspace_hash)"'
      ;;
    reindex)
      curl -fsS -X POST "$nb_url/api/v1/reindex" \
        -H 'Content-Type: application/json' \
        -d "$(jq -nc --arg workspace "$(hash_of "$workspace")" --arg root "$repo_root" '{workspace:$workspace,root:$root}')" |
        jq -c --arg name "$workspace" '{workspace:$name,status,scanned,skipped,embedded,deleted,duration_ms,message}'
      ;;
    status)
      curl -fsS "$nb_url/api/v1/workspaces" |
        jq -r --arg name "$workspace" '.workspaces[] | select(.name == $name) | "\(.name) \(.hash[0:12]) docs=\(.doc_count) chunks=\(.chunk_count)"'
      ;;
  esac
done < <(jq -er '.repos[].nano_brain_workspace' "$profile")
