# Playbook proposal: weekly disk retention report (item 273)

Proposed only. The owner installs or changes the automation; no automatic apply.

**Schedule:** Mondays at 09:00, `Asia/Ho_Chi_Minh`, on the owner's local Orca, with the owner's normal HOME and local Docker engine. Use the deployed, protected toolkit checkout (not a disposable worker's checkout). Before enabling, confirm that `~/.conductor/protected-worktrees.txt` contains the dispatch-router and health-report worktrees from [`config/protected-worktrees.txt`](../config/protected-worktrees.txt). If that file does not exist on a fresh installation, seed it once with owner approval; do not overwrite an existing list.

**Automation prompt / playbook snippet (replace the toolkit path if deployed elsewhere):**

```text
Chạy trên máy local, chỉ báo cáo:
  "$HOME/orca/workspaces/conductor-orca/conductor-v9/bin/disk-gc" scratch
  "$HOME/orca/workspaces/conductor-orca/conductor-v9/bin/disk-gc" worktrees
Gửi Nho bản tóm tắt tiếng Việt: số mục, GB ước tính có thể thu hồi, số mục và GB bỏ qua theo từng lý do (bao gồm item-open và item-unverified), và nguồn bảo vệ các worktree đang dùng. Nếu lệnh thoát khác 0, báo lỗi và phần chưa xác minh; không suy ra rằng có thể dọn. Không thêm --apply, không xoá trực tiếp, không tự đổi danh sách bảo vệ.
```

**Manual scratch apply:** From a local shell, save stdout first:

```sh
bin/disk-gc scratch > scratch-report.json
```

Review that saved JSON. Each scratch row shows `item`, `item_status`, `bot`, `company` and `last_activity_at` (latest linked ledger event). `item-open` and `item-unverified` cannot be approved. Select only `eligible` rows whose data the owner has verified is recoverable and approved in the item. Export exactly their `path` and `sha256` fields from the saved JSON to `scratch-approved.tsv`, as `path<TAB>sha256` (literal tab, no header, both columns required). Do not type either value by hand or approve all eligible rows automatically.

```sh
bin/disk-gc scratch --apply --approve-file scratch-approved.tsv
```

Use the same `--days` setting as the report. A missing, empty, malformed, duplicate, out-of-root, stale, unreported or ineligible entry rejects the entire list before deletion. If data or eligibility changed, save a new report and obtain fresh approval; do not update hashes from an unapproved report.

**Manual worktree apply:** The owner reviews the current JSON, confirms the scope in the item, and manually runs `bin/disk-gc worktrees --apply` from a local shell.

Avoid starting new workers, reopening items or changing automations, mounts or policies during apply: rechecks cannot make independent services transactional. Do not retry an unconfirmed removal blindly; inspect the reported path and, for worktrees, Orca registration and the local branch. The apply run ID is in `ledger_run_id`.
