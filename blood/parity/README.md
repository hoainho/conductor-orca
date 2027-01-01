# Conductor v9 → anomalyco/Blood, thử nghiệm cục bộ ngày 01-01-2027

**Đã chuyển phần chạy của 24 lệnh, bảy wrapper cài trong dự án và Claude guard do Conductor quản lý sang Blood. Chưa đủ bằng chứng để thay v9.** Nhánh thực thi mới không liên kết CPython. Tài khoản thử nghiệm chưa chứng minh được luồng ghi thành công bằng bộ tra UID của bản phát hành. Chín phép thử tiêm lỗi bên trong tiến trình Python chưa có bằng chứng tương đương đầy đủ. Không đổi hệ thống đang vận hành.

[Danh sách tệp tuyệt đối](files.txt) · [Lệnh tái lập](reproduce.md) · [Phiên bản và SHA-256](manifest.json) · [Kiểm tra bằng chứng](verification.txt) · [Điều tra UID](account.md) · [NanoBrain](memory.md) · [Số liệu và điểm](performance.md)

## Kết quả chính

* 42/42 ca cố định trên [v9](current/reference.txt), [Blood trực tiếp](current/native.txt), [lệnh công khai](current/frozen.txt) và [cấu hình bật bộ nhớ](current/memory_compat.txt). [Bảy wrapper](current/routes_cases.txt) đạt 45/45 phép thử mỗi cấu hình, bao gồm so khớp thứ tự gọi, trạng thái và lỗi. Đã kiểm tra [24 màn hình trợ giúp](current/no_provider_cases.txt) qua hai đường chạy khi cấm CPython.
* Pick, 201 mẫu mỗi cấu hình, p95 từ 103,76 ms xuống 60,85 ms và 60,53 ms khi bật bộ nhớ. Báo cáo Git 32 đường dẫn, p95 từ 333,11 ms xuống 54,34 ms và 53,22 ms. Hai luồng này không gọi bộ nhớ mới. Trong dispatch với tài khoản tổng hợp, chi phí truy hồi thật tăng 12,33 ms ở trung vị và 3,38 ms ở p95 so với Blood. Không suy ra hiệu năng ở tài khoản thật.
* [Bộ nhớ tùy chọn](memory.md) mặc định tắt. Kết quả khớp 33/33 tài liệu, 11 truy vấn và từ chối 21/21 đầu vào sai. [Khởi động lại](restart.json) và [mất xác nhận sau khi đã ghi](lost-ack.json) đều khôi phục được, không tạo kết quả trùng. Điểm giới hạn cho Blood kèm NanoBrain là **4,8/5 trên bộ đo tổng hợp**. Hai cấu hình còn lại thiếu dữ liệu truy hồi, phục hồi và cách ly tương đương nên chưa có điểm tổng. Điểm không thay thế điều kiện nghiệm thu.

## 336 khác biệt ban đầu và 385 khác biệt hiện tại

[Đối chứng 20 lệnh](account.json) tái hiện 336/336 ca khác biệt, gồm 335 dispatch và một quota CLI. Có 309 ca ghi rõ lỗi truy cập, 27 ca là hệ quả ở bước sau. Bản thử Python thay pwd.getpwuid trong bộ nhớ tiến trình. Lệnh exec sang Blood dùng UID thật, đúng với v9 khi không thay hàm. Khi cả hai dùng cùng bộ tra UID và cấm đọc /Users, không còn khác biệt về trạng thái của 408 phương thức. Xem [ví dụ tối thiểu và yêu cầu máy ảo](account.md).

| Phép đo | Qua | Bỏ qua | FAIL | ERROR | Khác v9 |
|---|---:|---:|---:|---:|---:|
| v9, 1.555 phương thức | 1.550 | 1 | 3 | 1 | — |
| [Bản phát hành cuối](final-release.json) | 1.166 | 1 | 383 | 5 | 385 |
| [Bản trước khi sửa ba ca biên](core24-release.json) | 1.166 | 1 | 383 | 5 | 385 |
| [Chỉ thay tài khoản lúc biên dịch, bản trước](core24-account.json) | 1.481 | 1 | 71 | 2 | 70 |
| [UID thật cùng bị giới hạn, 408 phương thức](uid.json) | 25 | 0 | 380 | 3 | 0 so với v9 cùng điều kiện |
| [Tài khoản và dịch vụ tổng hợp, 408 phương thức](equivalent.json) | 399 | 0 | 9 | 0 | 9 |

* 383/385 khác biệt của bản cuối nằm ở 382 phương thức dispatch và một quota CLI. Khi dispatch cũng chuyển sang Blood, bản vá Python mất tác dụng ở chính lệnh này. [Đối chứng UID](uid.json) tái hiện 383 kết quả không qua trên cả hai phía. Điều đó giải thích kết quả đầu tiên trong môi trường này, không loại trừ lỗi sâu hơn khi được ghi. Chín ca còn mở thuộc tập con, không cộng thêm vào 385.
* Hai khác biệt còn lại thuộc test_disk_gc_daily. Fixture chỉ sao chép launcher và gói Python nên thiếu native-bin/disk-gc. Một ca đổi từ qua sang FAIL, một từ FAIL sang ERROR. Khi cung cấp đủ tệp thực thi và nguồn ps/lsof tổng hợp, cả [v9](current/daily-v9.txt) và [Blood](current/daily-release.txt) qua 2/2. Giữ riêng kết quả ban đầu. Không chạy lsof hay ps trên toàn máy.
* V9 cũng có ba FAIL và một ERROR trong nhóm daily/sweep dưới giới hạn quan sát tiến trình. Một kiểm thử Docker tùy chọn bị bỏ qua. Chín phép thử cần push hoặc merge bị loại trước khi chạy, được liệt kê trong [trình chạy](../regression.py). Các phương thức import module Python trực tiếp và kiểm thử Python guard cũ là bằng chứng tham chiếu. Không tính cả 1.555 là ca chạy nhị phân. Các phép so sánh sau nhận diện rõ đường thực thi.
* Ba sửa đổi sau bản đầu gồm dùng đồng hồ quota đã cấu hình khi chọn đúng mô hình, từ chối số nguyên YAML có thẻ nhưng rỗng, và cho xem trước handoff khi không đọc được thư mục tài khoản. Thao tác thật vẫn bị từ chối trước khi dừng worker hay ghi scratch.

## Ma trận lệnh và phụ thuộc

[Entrypoint](../standalone/main.blood) phân luồng theo tên chương trình. [Trình đóng gói](../integrate.py) tạo toolkit riêng. Tất cả 24 tên, launch, conductor-guard và libexec/conductor-memory dùng cùng ảnh Mach-O. Mã Blood giữ luồng nghiệp vụ, trạng thái và giao tiếp. [Lớp FFI](../standalone/bindings.c) nối API hệ thống, libyaml, PCRE2, ICU và các thao tác mức thấp. Python dùng để dựng, sinh dữ liệu tĩnh, chạy v9, kiểm thử và một số dịch vụ ngoài theo hợp đồng. Launcher chạy thẳng bằng shell, nhánh runpy chỉ exec cùng tệp nhị phân khi bên gọi chủ động dùng Python. Không có đường lùi sang nghiệp vụ Python.

| Thành phần | Kiểm chứng và phụ thuộc ngoài |
|---|---|
| quota-gate | [76/76 trực tiếp và công khai](current/gate_cases.txt). Cửa sổ, thanh toán, giới hạn, trạng thái cũ, owner, override, từ chối, gửi chưa rõ kết quả và thử lại. Dùng dữ liệu usage, trạng thái và dịch vụ giả lập. |
| route-decision | [29/29 với tài khoản biên dịch riêng](current/decision_cases.txt) gồm owner, delegate, mã hết hạn, sai quyền, lịch sử và exact. [16 ca lưu biên nhận](current/receipt_cases.txt) dùng chương trình kiểm thử riêng. [Kiểm tra UID bản thật](current/account_boundary.txt). |
| dispatch | [19/19 so sánh](dispatch.json) gồm tám ca bản thật và 11 ca tài khoản thử. Scope, xem trước, sai mô hình, mất biên nhận, ghi sổ lỗi sau khi chấp nhận, helper chưa dừng và handoff. [Mã Blood](../dispatch/dispatch_cli.blood) gọi đúng ranh giới Orca, OMP, judge, Git, quota, ledger, receipt và guard. Chỉ dùng công cụ trả kết quả giả. Chưa xác nhận production canary, tiến trình thật, terminal thật, các lỗi dọn khóa sau khi nhận việc hoặc mọi thứ tự lỗi đồng thời. |
| disk-gc | [19/19 worktree](current/storage_cases.txt), [32/32 sweep](current/sweep_cases.txt) qua hai đường. Bao gồm dry-run, apply, inode thay đổi, quyền, symlink, dirty, crash, giữ và khôi phục. [Tám ca dịch đồng hồ +10 ngày](clock-first.json) dùng bản thử trước. Chỉ Git cục bộ, dữ liệu dùng một lần và inventory giả. Kiểm tra lại tuần tự, tên tệp UTF-8 hỏng bị từ chối. |
| install-claude-hooks và guard | [178/178 fixture, 191 sự kiện](current/guard_cases.txt) có kiểm tra cấm Python cho guard nội bộ, [16 ca cờ](current/flag_cases.txt). [So sánh byte ban đầu](current/claude_cases.txt) khác tại bước 6 vì thay lệnh python3 -I bằng conductor-guard. [Cùng mẫu lệnh](current/claude-control.txt) khớp 21/21 mỗi đường, gồm quyền, sao lưu và hoàn tác. [Thử lặp](threshold-repeats.json) đạt 16/16 assertion nhưng chỉ 8/16 trùng byte khi v9 chọn một trong hai ngưỡng qua set. Guard Python bên ngoài vẫn được gọi tường minh, giữ mode 0600 và mã chặn 2. |
| model-route | [46/46](current/route_cases.txt) với tài khoản thử, gồm từ chối, chuyển cấp, quyền và audit. Xem thêm kiểm tra UID. Judge bên ngoài giữ nguyên hợp đồng. |
| report-glue | [46/46 mỗi đường](current/glue_cases.txt), gồm dữ liệu chứng minh, thứ tự nhóm và tệp riêng tư. |
| observer-run | [24/24 mỗi đường](current/run_cases.txt) với tiến trình con giả, tín hiệu, ghi nhật ký, ledger và khôi phục. |
| conductor-install | [22/22 mỗi đường](current/installer_service_cases.txt), Git và dự án tạm, state và liên kết, từ chối, verify và uninstall. [So sánh wrapper gốc](../services/install-original.txt) vẫn khác byte và hash do thay trình khởi chạy. Không tuyên bố tương thích byte cài đặt. |
| report-check | [13 ca cố định, chín lỗi JSON, tám lỗi UTF-8 và 14 Git](current/public_cases.txt), gồm thứ tự phát hiện và index. [YAML](current/diagnostic_cases.txt) khớp thông báo cuối, vị trí, stdout và mã thoát 12/12 mỗi đường. Stderr nguyên văn 0/12 vì Python in traceback riêng. 16/16 lần mỗi đường khớp tập đường dẫn và thứ tự ngoài nhóm set, 0/16 trùng byte bên trong nhóm không có thứ tự của v9. Giới hạn sâu YAML vẫn cần xác nhận. |
| pick và jev-ask | 24 và năm ca lõi. [Judge thật bằng tệp Python tổng hợp](current/external_cases.txt) và [10 ca đã cài](current/installed_external.txt). Giữ nguyên python3 cho status và judge, gồm tệp không có bit thực thi. Khi thiếu trình thông dịch, pick thoát 2 và jev-ask thoát 1. Không tự chmod hay đổi trình thông dịch. |
| policy-check và new-profile | [Bộ trực tiếp](current/standalone_cases.txt) có 12 ca chính sách và năm lần đọc cộng tạo, trùng, rollback, phục hồi. Cấu hình và policy tạm. |
| alias-guard và install-pre-push | 11 ca định danh và ba ca script, mode, xung đột, force trên Git cục bộ. Không push. |
| quota-alert và reserve-override | 11 lần đọc, 11 chuyển trạng thái alert và 13 ca override với chủ sở hữu giả lập, phân trang, quyền và symlink. |
| ledger-append và ledger-span | Ba lần đọc và 12 chuyển trạng thái append, bốn ca span, endpoint tắt. [Scorecard từ Git object riêng](current/health.txt) khớp năm bước, dữ liệu hỗn hợp bốn dòng, một accepted, first-pass 0,333, Jev 1/1, thời lượng lỗi thoát 2. Không thay scorecard. |
| observer-scan, session-report và observer-check | Mười ca metadata không đọc nội dung phiên, [20 báo cáo](current/session_cases.txt) với hai bước lập ledger bằng v9, [chín ca Phoenix và SQLite](current/observer_cases.txt) dùng endpoint và thời gian cố định trong bản thử. |
| context-pack | [Wrapper và trực tiếp](current/routes_cases.txt), HTTP cục bộ giả lập, thiếu cấu hình, lỗi, lọc, chấm điểm và giới hạn kết quả. Luồng cũ riêng với adapter mới. |

Các bộ cấm Python dùng sandbox-exec với phép thử âm cho trình thông dịch, thư viện và module. Lệnh python3 giả dạng shell chỉ chấp nhận đúng status hoặc judge của fixture. Các phép thử dịch vụ Python thật tách riêng. Đo tốc độ bằng chương trình công khai, bao gồm chi phí khởi động. Không đo tự động hóa thật, không phát lệnh vận hành.

## Phạm vi và hoàn tác

Chỉ xác minh Darwin 27.2.0 arm64. Trình liên kết cảnh báo thư viện dựng cho macOS 27 trong khi đích liên kết là 15. Không suy rộng sang Intel, Linux hoặc macOS cũ. Không có Harness marker, scripts/schema hay harness-cli trong cây này, không có kết quả cổng Janus. Không truy hồi bộ nhớ người dùng vì phạm vi chỉ cho phép dữ liệu tổng hợp.

Để quay lại, ngừng dùng toolkit tạm và dùng bản v9 nguyên vẹn tại 39f3e3b432c0abaca352bc638798f39101717fdb. Không có dự án thật nào cần gỡ cài đặt. Hai dịch vụ thử đã dừng. Không đổi quyền tài khoản, cấu hình toàn cục, công cụ đang triển khai hay nhánh Git khác. Chưa phát hành, hợp nhất hoặc triển khai.
