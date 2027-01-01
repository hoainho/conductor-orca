# Đối chiếu lỗi, quyền và phục hồi

## Chín phương thức của `tests.test_dispatch.DispatchTest`

[Đối chiếu theo từng lần gọi](comparison.json) · [v9](trace-v9.json) · [trước sửa](trace-red.json) · [sau sửa](trace-final.json) · [mã tiêm lỗi](../fault_exercise.py)

| Tên | Lần gọi | Điểm lỗi và kết quả quan sát |
|---|---:|---|
| `test_delegate_omp_repair_closed_output_before_start_allows_same_receipt` | 2 | Đóng đầu đọc stdout trước khi nhận terminal. Mã 120, không chiếm vòng, dùng lại biên nhận được mã 0. |
| `test_delegate_omp_repair_failed_receipt_claim_frees_round` | 1 | ENOSPC khi tạo hard link. Mã 9, không có .used hay khóa vòng sót lại. |
| `test_delegated_claude_keeps_receipt_and_round_when_the_hook_mark_fails` | 2 | Lỗi đánh dấu hook và ống stderr bị đóng. Mã 2, giữ quyền thử lại, sau đó mã 0. |
| `test_delegated_run_keeps_the_dispatch_when_later_steps_fail` | 32 | 16 cặp lỗi sau xác nhận, gồm in biên nhận, ghi sổ và dọn khóa. Mã 7 kèm mã phiên, phát lại bị chặn bằng mã 9. |
| `test_delegated_run_names_the_dispatch_after_any_error_in_the_cleanup` | 4 | Lỗi đóng khóa sau khi đã đóng descriptor thật, kể cả lỗi kết hợp. Cả bốn trả 7 và giữ mã phiên. |
| `test_delegated_run_names_the_dispatch_after_any_error_in_the_ledger_step` | 6 | Ghi sổ, nguồn chính sách hoặc thông báo lỗi thất bại. Sáu lần trả 7, không mất mã phiên. |
| `test_delegated_run_names_the_dispatch_when_the_ledger_policy_is_malformed` | 2 | Đầu vào chính sách sai dạng qua trình phân tích thật. Hai lần trả 7. |
| `test_standing_repair_checks_comment_and_expiry_again_before_start` | 2 | Thay bằng chứng hoặc dịch đồng hồ sau lần kiểm tra thứ hai. Cả hai trả 4 trước khi khởi chạy. |
| `test_standing_run_keeps_the_dispatch_when_later_steps_fail` | 16 | Phê duyệt thường trực, lỗi xảy ra sau khi nhận. Cả 16 trả 7, không khởi chạy lại. |

Bản [đối chứng trước đây](../parity/equivalent.json) qua 399/408 vì bản thực thi không kế thừa các hàm Python được thay trong tiến trình chạy kiểm thử. Khi tiêm tại chỗ tương ứng trong mã Blood trước sửa, 4/9 phương thức qua, 18 lỗi con thuộc 5 phương thức, 54 lần gọi vì một số phép kiểm tra dừng sớm. Sau sửa, [408/408](approved.json) qua với tài khoản, dịch vụ và lỗi giả lập. Đây là bản biên dịch riêng. Không thêm biến môi trường mở khóa vào bản phát hành. Lỗi ghi hết chỗ và lỗi đóng được đưa vào đúng nhánh xử lý, không lấp đầy ổ thật. Hai chuỗi strerror do v9 đặt riêng được tái tạo trong bản thử. Ống hỏng dùng pipe thật. [Bản trung gian](trace-after.json) lộ 15 chuỗi lệnh khác thứ tự cờ, đã đưa các cờ của adopt về thứ tự v9.

67/67 lần khớp mã thoát, thứ tự gọi dịch vụ giả, chủ sở hữu, mode và số liên kết, quan hệ inode của .used, nội dung khóa vòng, mode thư mục và các trường sổ được thu. Biên nhận và khóa vòng 0600. Khi đã nhận việc, .used và biên nhận dùng cùng inode với hai liên kết. Mã thoát 0 × 2, 2 × 1, 4 × 2, 7 × 44, 9 × 17, 120 × 1. Không đối chiếu mọi byte sổ. Các tệp trace đổi tên gốc tạm thành <tmp> và <repo>. Sau khi tách UUID, đường dẫn công cụ tạm và hạn giả, 26 stdout vẫn hiện lệnh cài hook gốc thay cho `python3 -I -B` và 1 stderr thiếu phần CPython in lúc đóng stdout. Đó là khác biệt nhìn thấy được. [Bộ so sánh](../fault_results.py) lưu riêng cả ba cấp, chỉ loại hai mẫu đã nêu ở cấp hợp đồng.

## Kiểm thử tài khoản và đóng gói

[Phân loại từng phương thức](causes.json) · [Lần gốc](release.json) · [Tắt phép thay pwd trong bản sao test v9](uid-release.json) · [Sau sửa đường dẫn](uid-fixed.json) · [Sau sửa mã thoát](uid-receipts.json) · [26 ca trực tiếp](boundary-final.json)

Trong 385 chênh lệch, 382 thuộc dispatch, 1 thuộc quota_cli và 2 thuộc daily. Fixture v9 gán pwd.getpwuid trong Python. Bản thực thi dùng getpwuid_r theo UID thật, độc lập HOME. Không thể chỉ đổi HOME để cho phép ghi. Khi bỏ duy nhất phép gán đó ở bản sao fixture v9 và chặn đọc /Users, hai bên cùng 25 qua, 380 FAIL, 3 ERROR. Đúng 383 mã phương thức của lần gốc tái hiện. Mỗi bên 801 sự kiện. Trên v9, 350 phương thức có 656 sự kiện từ chối nhật ký route-decisions.jsonl, 11 có 107 sự kiện từ chối repair-rounds và 22 chỉ hiện hệ quả. Còn 38 sự kiện phụ, trong đó 31 sai trạng thái, 4 lỗi giải mã JSON, 2 thiếu biên nhận và 1 khẳng định khác. Năm phương thức có cả lỗi gốc và hệ quả. Đếm theo khối lỗi, không đếm số lần xuất hiện của từ khóa.

Đã khôi phục đường dẫn trong 107 lỗi mở thư mục repair-rounds. Hai phương thức schema 1 từng khác mã khi bị chặn, dù đều có trạng thái FAIL. Với lỗi mở quyết định hoặc chỉ mục, Blood nay chuyển lỗi hệ điều hành thành lỗi quyết định như _approved_route của v9. Bản v9 mở thẳng tệp bằng O_NOFOLLOW còn Blood mở thư mục cha không theo symlink rồi mới mở tệp tương đối. [Trước sửa](receipts-before.json) lệch mã ở 3/8 trường hợp. [Sau sửa](receipts.json) khớp mã 9 ở 8/8, cả cách gọi công khai và trực tiếp, không gọi dịch vụ, không ghi sổ hay đổi tệp. Khớp cả chẩn đoán 7/8, gồm sai mode, đã dùng, thiếu ràng buộc schema 1, thiếu tệp và từ chối tệp hiện hữu. Khi thư mục cha bị chặn và không có tệp, v9 báo không tìm thấy, Blood vẫn báo EPERM kèm đường dẫn vì dừng ở thư mục cha. Hai ID tương ứng là test_schema_one_unused_receipt_cannot_supply_missing_worktree_binding và test_schema_one_used_receipt_is_refused_as_replay. Không tự nhận tệp vắng mặt khi không có quyền. Trong 383 ca ở phía Blood, 350 từ chối lịch sử, 11 từ chối repair-rounds, 2 từ chối tệp và 20 chỉ hiện hệ quả. Không có quyền truy cập tài khoản thực trong các lệnh thử.

[Daily v9 gốc](latest/daily-v9-original.log) qua 1/2 vì không có quan sát tiến trình. [Blood gốc](latest/daily-release-original.log) FAIL 1, ERROR 1 do fixture chỉ sao chép launcher và gói Python. Với bộ cài đầy đủ và ps/lsof giả, [v9](latest/daily-v9-complete.log) và [Blood](latest/daily-release-complete.log) cùng qua 2/2, giữ nguyên khẳng định. Cả hai chỉ dùng tệp tạm. Không sửa quy tắc xóa hay quyền phê duyệt.

## Guard và chẩn đoán

* [Trước sửa](guard-upgrade-before.json) hai lượt nâng cấp thiếu state giữ sáu hook cũ song song. Chỉ khi áp dụng mới nhận diện lệnh v9 đúng đường dẫn của checkout. [Sau sửa](latest/guard-upgrade.json) qua 6/6 lượt, bao gồm mất state, tệp đã chỉnh tay, lặp lại và hoàn tác. Giữ hook ngoài, onFailure=block, mode 0600 và nội dung sao lưu. [So byte gốc](latest/claude-original.txt) vẫn khác ở bước 6 vì chuỗi command chạy guard Blood thay Python. [Đối chứng chuỗi chạy](latest/claude-controlled.txt) giữ nguyên kiểm tra còn lại, 21/21 cho mỗi đường.
* [Guard cuối](latest/guard_cases.json) 178/178 khẳng định qua, 191 sự kiện. Lượt này 178/178 khớp bản ghi, [lượt trước](current/guard_cases.json) chỉ 177/178 vì lựa chọn từ tập hợp. [Thử lặp gốc](../parity/threshold-repeats.json). Guard Python bên ngoài vẫn gọi python3 -I vào tệp 0600 và trả 2, không tự cấp quyền chạy. Trình chấm ngoài có thể cần Python. Đây là phụ thuộc do cấu hình bên ngoài, tách khỏi CPython của Conductor.
* [YAML và lỗi nhiều đường dẫn](latest/diagnostic_cases.json) trên mỗi đường trực tiếp và công khai, 12/12 mã và thông báo YAML cuối khớp, 0/12 stderr giống từng byte vì v9 có traceback Python. 16/16 báo cáo khớp mã, tập đường dẫn và vị trí nhóm lỗi, 0/16 giống byte. Thứ tự năm phần tử trong tập không ổn định phía Python. Không sắp xếp lại các nhóm khác. Khác biệt này nhìn thấy được, không chỉ là byte của tệp cài đặt.
