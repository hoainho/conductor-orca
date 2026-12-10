# Playbook proposal: weekly disk retention report (item 273)

Proposed only. The owner installs or changes the automation; no automatic apply.

**Schedule:** Mondays at 09:00, `Asia/Ho_Chi_Minh`, on the owner's local Orca, with the owner's normal HOME and local Docker engine. Use the deployed, protected toolkit checkout (not a disposable worker's checkout). Before enabling, confirm that `~/.conductor/protected-worktrees.txt` contains the dispatch-router and health-report worktrees from [`config/protected-worktrees.txt`](../config/protected-worktrees.txt). If that file does not exist on a fresh installation, seed it once with owner approval; do not overwrite an existing list.

**Automation prompt / playbook snippet (replace the toolkit path if deployed elsewhere):**

```text
Chạy trên máy local, chỉ báo cáo:
  "$HOME/orca/workspaces/conductor-orca/conductor-v9/bin/disk-gc" scratch
  "$HOME/orca/workspaces/conductor-orca/conductor-v9/bin/disk-gc" worktrees
Gửi Nho bản tóm tắt tiếng Việt: số mục, GB ước tính có thể thu hồi, số mục bỏ qua theo lý do, và nguồn bảo vệ các worktree đang dùng. Nếu lệnh thoát khác 0, báo lỗi và phần chưa xác minh; không suy ra rằng có thể dọn. Không thêm --apply, không xoá trực tiếp, không tự đổi danh sách bảo vệ.
```

**Manual apply:** The owner reviews the current JSON and the proposed scope, confirms approval in the item, and manually repeats only the approved subcommand with `--apply` from a local shell. Avoid starting new workers or changing automations, mounts or policies during apply: rechecks cannot make those independent services transactional. Do not retry an unconfirmed removal blindly; inspect the reported path, Orca registration, and local branch. The apply run ID is in `ledger_run_id`.
