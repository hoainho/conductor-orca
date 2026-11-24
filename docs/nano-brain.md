# nano-brain workspaces for bot profiles

nano-brain (`http://localhost:3101`, launchd job `dev.nanobrain.personal`, config `~/.nano-brain/config.yml`)
keeps one index per **workspace**. A workspace is registered from a directory; its **name is the directory
basename** and its hash is derived from the absolute path.

## Workspaces per profile

| Profile | Workspace name | Root path | State (2026-11-24) |
|---|---|---|---|
| img2threejs | `img2threejs` | `~/Document/Personal/img2threejs` | 5000 docs, 6695 symbols, 200 summaries |
| img2threejs | `img2` | `~/Document/Personal/img2` | 202 docs, 160 symbols, 80 summaries |
| img2threejs | `img2threejs-showcase` | `~/Document/Personal/img2threejs-showcase` | 4895 docs, 22551 symbols, 200 summaries |
| img2threejs | `img2interior` | `~/Document/Personal/img2interior` | 2866 docs, 4173 symbols, 199 summaries |
| img2threejs | `img2threejs-character` | `~/Document/Personal/img2threejs-character` | 3651 docs, 4075 symbols, 200 summaries |
| img2threejs | `wild-crown` | `~/Document/Personal/wild-crown` | 7212 docs, 19900 symbols, 182 summaries |
| playpark | `playpark` | `~/Document/playpark` | registered, empty (owner fills 2026-12-01) |
| smartosc | `smartosc` | `~/Document/smartosc` | registered, empty (owner fills 2026-12-01) |

These equal `nano_brain_workspace` in `~/.orca/bots/nho/policy/profiles/<profile>.json`.
The older `Personal` workspace (root `~/Document/Personal`) still exists; do not use it for profile work.

## How bots and workers pass the workspace

Pass the **workspace name** (or full hash) as the `workspace` argument on every call:

```
memory_symbols  workspace="img2threejs" query="is_jpeg"
memory_impact   workspace="img2threejs" node="is_jpeg"        # bare symbol name, or relative file::symbol
memory_query    workspace="wild-crown"  query="chapter assets hero kit ids"
```

Do **not** derive it from the current directory. `memory_workspaces_resolve` hashes the exact path, so an Orca
worktree path (`~/orca/workspaces/<repo>/<branch>`) is reported as unregistered. Read `nano_brain_workspace`
from the profile JSON and pass it. Code in the index is the main checkout, not the worker's branch; re-read
changed files from the worktree.

Impact notes: edges are stored with workspace-relative paths; `calls` targets are bare names, so query impact
by symbol name (`is_jpeg`) rather than by a file path. File-level `imports` keep raw specifiers (`./kit`), so
file-path impact is usually empty.

## Re-index

```
scripts/nano-brain-profile.sh status   ~/.orca/bots/nho/policy/profiles/img2threejs.json
scripts/nano-brain-profile.sh reindex  ~/.orca/bots/nho/policy/profiles/img2threejs.json
```
This POSTs `/api/v1/reindex` per workspace (incremental). The watcher also re-scans every 300 s and on file
change. **The watcher scans collections one at a time, so the huge `Personal` collection delays others:** after
a server restart the first documents of new workspaces took many hours to appear. Avoid needless restarts.

## Add a new profile later

1. Create the directory/repo; add `"nano_brain_workspace": "<dirname>"` to each repo in the profile JSON
   (the name must equal the directory basename).
2. `scripts/nano-brain-profile.sh register <profile.json> [repos_root]` (runs `nano-brain init --root <path> --json`).
   It does not index; then run `reindex`. Empty folders register fine.
3. Verify: `memory_workspaces_resolve path=<root>` returns `registered:true`, and `status` shows docs > 0.

## What gets indexed

Global rules in `config.yml` `watcher`: extension allow-list (code, md, yaml...; no images/GLB/json), directory
excludes (assets, models, textures, public, evidence, worktrees...), built-in excludes (node_modules, dist,
build, .git...) and `storage.max_file_size` 1 MiB (generated data files like `surfaceData.ts` are skipped).
Checked on all six workspaces: 0 documents under node_modules/dist/build/asset-source/assets/public and 0 binary
extensions; wild-crown LFS media is never read. I tried adding `dist-*`, `asset-source`, `*-review` excludes; the live config no longer contains them (the file was
rewritten at 2026-11-23 22:11 and I could not tell by whom). They are not needed: the extension allow-list already
drops those contents.

## MiniMax summarization (code_summarization)

- Endpoint `https://api.minimax.io/v1` (OpenAI-compatible `/chat/completions`), model `MiniMax-M3.1-Flash`
  (the omp `@chore` role model). The `api.minimaxi.com` host rejects the key.
- The omp credential for `minimax-code` is an API key, valid for chat. **Embeddings are not available:**
  nano-brain only supports `ollama` and `voyageai` embedding providers, and MiniMax uses a non-OpenAI embeddings
  shape with tight RPM limits. `embedding.provider` stays empty (BM25 + symbol search only).
- The key is read only from env `NANO_BRAIN_CODE_SUMMARIZE_API_KEY`, never from a file. `scripts/minimax-key.sh`
  prints an `export` line pulled from `omp auth export` at call time.
- **Config now has `code_summarization.enabled: false`** (budget: 1 worker, concurrency 1, batch 20,
  `max_requests_per_day: 5` per workspace, 100 summaries per cycle). The summarizer iterates *every* workspace
  including `Personal`; there is no allow-list. So it is run only as a bounded burst: set `enabled: true`,
  `launchctl setenv NANO_BRAIN_CODE_SUMMARIZE_API_KEY "$(...)"`, `launchctl kickstart -k
  gui/$(id -u)/dev.nanobrain.personal`, wait for the budget to exhaust, then set `enabled: false`,
  `launchctl unsetenv ...` and kickstart again. Summaries are stored as documents tagged `symbol-summary`
  (`...?symbol=NAME&kind=KIND&hash=H&summary=true`) and are returned by `memory_query`/`memory_search`.
- Backup of the pre-change config: `~/.nano-brain/config.yml.bak-20261123-index`.
