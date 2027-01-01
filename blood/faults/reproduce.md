# Chạy lại trong phạm vi thử nghiệm

Dùng macOS arm64 với Apple CLI, Python 3.12 và các thư viện kiểm thử v9, libyaml và PCRE2 như [manifest](manifest.json). Chạy bằng zsh tại gốc worktree. Giữ thư mục mới cho mỗi lượt, không ghi đè bằng chứng cũ. Cần bộ nén anomalyco/Blood 0.0.29 macos-arm64 đúng SHA-256 ở biến ARCHIVE. [Quy trình lấy gói và dựng từ đầu](../parity/reproduce.md). Lần này dùng bản lưu cục bộ .scratch/blood.tar.gz với cùng mã băm. Mã nguồn và bộ so sánh không phụ thuộc thư mục tạm trước.

```zsh
export PYTHONDONTWRITEBYTECODE=1 GIT_OPTIONAL_LOCKS=0
umask 077
mkdir -p .scratch
D=$(mktemp -d "$PWD/.scratch/recheck.XXXXXXXX")
test "$(git rev-parse HEAD)" = 39f3e3b432c0abaca352bc638798f39101717fdb || exit 1
git diff --exit-code HEAD || exit 1
python3 -IB blood/rebuild.py "$ARCHIVE" >"$D/paths" 2>"$D/build.log" || exit 1
W=$(head -1 "$D/paths")
C=$(tail -1 "$D/paths")
python3 -IB blood/independent_manifest.py "$W" "$C" >"$D/manifest.json"
python3 -IB blood/fault_exercise.py "$W" "$C" v9 >"$D/v9.log" 2>&1
python3 -IB blood/fault_exercise.py "$W" "$C" fault >"$D/final.log" 2>&1
python3 -IB blood/fault_results.py "$D" "$D" >"$D/comparison.json"
```

Lời gọi `fault` chỉ thay mã trong bản sao dùng một lần, kiểm tra điểm thay duy nhất trước khi biên dịch. So sánh dùng nguyên chín ID từ [lần trước](../parity/equivalent.json). Các tệp red, after, ordered và preapproval là dấu vết lịch sử. Không chèn lỗi vào nhị phân phát hành. Các lệnh sau ghi cả các kết quả dự kiến không qua. Không bật errexit ở đoạn này.

```zsh
function conductor_recheck_shards() {
  local label="$1" src="$2" pattern="$3"
  shift 3
  for i in 0 1 2 3 4; do
    python3 -IB blood/regression.py "$src" "$i/5" "$pattern" --deny-host-inventory "$@" >"$D/$label-$i.log" 2>&1 &
  done
  wait
}
rx='^tests[.]test_(dispatch|quota_cli)[.]'
conductor_recheck_shards base . .
conductor_recheck_shards raw "$C" .
conductor_recheck_shards oracle . "$rx"
conductor_recheck_shards uid-v9 . "$rx" --uid-account
conductor_recheck_shards uid-receipts "$C" "$rx"
for i in 0 1 2 3 4; do
  python3 -IB blood/fault_exercise.py "$W" "$C" fault --all "$i/5" >"$D/matched-$i.log" 2>&1 &
done
wait
python3 -IB blood/service_results.py "$D"/base-?.log -- "$D"/raw-?.log >"$D/release.json"
python3 -IB blood/service_results.py "$D"/oracle-?.log -- "$D"/matched-?.log >"$D/matched.json"
python3 -IB blood/service_results.py "$D"/uid-v9-?.log -- "$D"/uid-receipts-?.log >"$D/uid-receipts.json"
python3 -IB blood/account_causes.py "$D" "$D" >"$D/causes.json"
for src in . "$C"; do
  python3 -IB blood/regression.py "$src" 0/1 'test_disk_gc_daily.*(test_daily_alerts_changed|test_v7_approval)' --deny-host-inventory
  python3 -IB blood/regression.py "$src" 0/1 'test_disk_gc_daily.*(test_daily_alerts_changed|test_v7_approval)' --deny-host-inventory --daily-package --daily-complete
done
```

Lần ghi nhận 1.555 dùng năm shard v9 lưu từ vòng trước và năm shard Blood ngay sau sửa thứ tự adopt, trước sửa cài guard và hai thông báo quyền. 408 ca oracle được chạy lại. uid-release trước sửa, uid-fixed sau sửa repair-rounds, uid-receipts sau sửa từ chối quyết định. matched, verified và approved là các lần chạy 408 tương ứng. Bản giả lập có quyền đọc bộ cung cấp thử nghiệm Python. Không dùng nó để chứng minh thực thi thiếu CPython. Chín ca yêu cầu push hoặc merge bị loại trước khi chạy theo danh sách OMIT, một ca Docker tự bỏ qua. Ca nhập trực tiếp module Python chỉ kiểm chứng tham chiếu.

```zsh
for t in guard_upgrade guard_cases diagnostic_cases no_provider_cases installer_service_cases routes_cases; do
  python3 -IB "blood/$t.py" "$W" "$C" >"$D/$t.txt" || exit 1
done
python3 -IB blood/account_boundary.py "$C" >"$D/boundary.json"
python3 -IB blood/claude_cases.py "$W" "$C" >"$D/claude-original.txt" 2>&1
python3 -IB blood/claude_cases.py "$W" "$C" --native-command >"$D/claude-control.txt"
python3 -IB tests/compatibility/run.py
for route in bin native-bin; do
  python3 -IB tests/compatibility/run.py --candidate-bin "$C/$route"
done
```

Chỉ dùng dịch vụ thử biệt lập. Trong cửa sổ khác, chạy `sh blood/memory_instance.sh "$(command -v nano-brain)"` với bản đúng mã băm như [quy trình](../parity/memory.md). Đặt N là đường dẫn /private/tmp/cbnb.* **mới** do tập lệnh in, không dùng daemon cũ. Lần này sao chép nhị phân NanoBrain và thư mục pg từ bộ dựng tạm đã tắt, khởi tạo cụm và thư mục HOME mới bằng phần từ initdb trở đi của chính tập lệnh. Chờ kiểm thử trước hoàn tất rồi đo, dừng bằng Ctrl-C sau phép thử cuối.

```zsh
set -e
python3 -IB blood/dispatch_cases.py "$W" "$C" "$N" 0 --receipts >"$D/receipts.json"
python3 -IB blood/memory_compat.py "$W" "$C" "$N" >"$D/memory_compat.txt"
python3 -IB blood/memory_lost_ack.py "$C" "$N" >"$D/lost-ack.json"
python3 -IB blood/memory_restart.py "$C" "$N" >"$D/restart.json"
python3 -IB blood/threeway.py "$W" "$C" "$N" >"$D/threeway.json"
python3 -IB blood/dispatch_cases.py "$W" "$C" "$N" 31 >"$D/dispatch.json"
python3 -IB blood/memory_cases.py "$C" "$N" >"$D/memory.json"
python3 -IB blood/fault_metrics.py "$D" >"$D/paired.md"
```

## Bằng chứng dương tính còn thiếu

Cần chủ sở hữu cung cấp **một snapshot macOS arm64 dùng một lần đã được phép sử dụng** với người dùng thường có sẵn conductorfixture, thư mục /Users/conductorfixture sạch, không có .conductor, không dữ liệu thật, khóa, chia sẻ máy chủ, Orca, tác nhân hoặc kết nối ra ngoài. Cần Git, sandbox-exec và Python 3.12 cùng thư viện v9 ngoài /Users. Đặt checkout ghim kèm blood/ và bộ C đúng hash bên dưới /private/tmp trong snapshot. Không cần cài compiler nếu có sẵn bộ C. Không chạy trên tài khoản máy làm việc. Chưa có máy như vậy, tập lệnh mới kiểm tra cú pháp.

```zsh
cd /private/tmp/conductor-blood
C=/private/tmp/artifact/toolkit
# Chạy đúng một lựa chọn mỗi lần khôi phục snapshot, đổi lần lượt v9, public, native.
side=v9
CONDUCTOR_DISPOSABLE_VM=blank-guest-offline python3 -IB blood/vm_account.py "$C" "$side" >"/private/tmp/$side.json"
```

Giữ ba JSON tổng hợp trong vùng bằng chứng biệt lập của lần kiểm tra theo cơ chế do chủ máy cấp rồi so bằng `diff -u v9.json public.json` và `diff -u v9.json native.json`. Mỗi lần bắt đầu từ cùng snapshot trống, không xóa state để tái chạy. Kiểm tra luồng giả lập thành công, ghi đúng nhà UID thay vì HOME, sổ, thư mục scratch 0700, thứ tự gọi và từ chối sau làm hỏng lịch sử. Đây là smoke test quyền ghi của bản phát hành, không thay thế 408 ca.
