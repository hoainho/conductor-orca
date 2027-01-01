# Conductor v9, Blood và NanoBrain · 01/01/2027

> **Cập nhật e16707** · [Kiểm tra tài nguyên MiniMac và 383 ca UID](../guest/README.md). Chưa tạo máy ảo. Kết quả và điểm bên dưới là của bộ dữ liệu tổng hợp.

**Đã xử lý cả 9 ca tiêm lỗi. Chưa đủ bằng chứng thay v9.** Bản thử với tài khoản và dịch vụ tổng hợp qua 408/408, gồm 398 ca dispatch và 10 ca quota CLI. Bản phát hành chưa chứng minh được luồng ghi thành công dưới UID thật trong môi trường biệt lập. Không triển khai, không khởi chạy tác nhân thật. NanoBrain mặc định tắt. Máy chủ thử nghiệm và PostgreSQL riêng đã dừng.

[Chín ca, quyền và khôi phục](details.md) · [Chạy lại và điều kiện máy ảo](reproduce.md) · [Mã băm từng bản](revisions.json) · [Môi trường](manifest.json) · [Các tệp đã đổi](files.txt) · [Xác minh](verification.txt)

## Kết quả chức năng

| Đối chiếu | Kết quả |
|---|---|
| [Giữ nguyên phép kiểm tra ban đầu](release.json) | Trong 1.555 phương thức, v9 qua 1.550, bỏ 1, FAIL 3, ERROR 1. Blood qua 1.166, bỏ 1, FAIL 383, ERROR 5. Có 385 trạng thái khác. Đây là lượt trước sửa guard và chẩn đoán. Kiểm tra lại các nhóm liên quan trên bản cuối, không cộng kết quả đối chứng vào lượt gốc. |
| [383 ca phụ thuộc UID](causes.json) | 382 dispatch và 1 quota. Bộ thử thay hàm Python của v9 trong tiến trình, nhị phân dùng UID hệ điều hành. Khi cùng chặn /Users và bỏ thay hàm, mỗi bên qua 25/408, FAIL 380, ERROR 3. V9 có 350 ca hiện lỗi lịch sử, 11 lỗi thư mục phục hồi và 22 chỉ hiện hệ quả. 107 lỗi con đã có lại đường dẫn. [8/8 ca từ chối](receipts.json) cùng mã 9, một thông báo khác khi không mở được thư mục cha. |
| [Tiêm lỗi](comparison.json) | Giữ nguyên khẳng định. Từ [399/408](../parity/equivalent.json) lên [408/408](approved.json) với bộ cung cấp thử nghiệm. Cả 67 lần gọi trong 9 ca khớp mã, thứ tự, quyền và trạng thái đã thu. Còn 26 lượt xem trước dùng lệnh native và một stderr thiếu thông báo lúc CPython đóng ống. |
| Cài đặt và guard | Hai ca daily với bộ cài đủ và ps/lsof giả qua 2/2 mỗi bên. Nâng cấp guard qua 6/6, guard qua 178/178. Vẫn khác chuỗi lệnh trong bản chụp cài đặt, traceback YAML và thứ tự bên trong tập đường dẫn không có thứ tự. [Chi tiết](details.md). |

## Ba cấu hình trên cùng máy

Apple M5 Pro arm64, Darwin 27.2.0, Blood 0.0.29, NanoBrain v2026.12.1504. Đo xen kẽ có khởi động tiến trình, 15 đường chạy, 635 mẫu mỗi cấu hình, 1.905 mẫu trong lượt cuối. Mỗi ô là **p50 / p95, ms**. [Đủ 15 dòng và chênh lệch](latest/paired.md) · [Mẫu gốc](latest/threeway.json) · [Dispatch](latest/dispatch.json) · [Bộ nhớ](latest/memory.json).

| Đường chạy | n mỗi bên | v9 | Blood | Blood + NanoBrain | Δ khi bật |
|---|---:|---:|---:|---:|---:|
| Khởi động | 31 | 28,62 / 30,63 | 5,25 / 5,66 | 4,86 / 5,84 | -0,39 / +0,18 |
| pick | 201 | 98,73 / 103,76 | 56,90 / 61,44 | 56,58 / 61,42 | -0,32 / -0,02 |
| Cảnh báo giả lập | 31 | 61,19 / 64,68 | 23,00 / 23,71 | 22,65 / 23,41 | -0,35 / -0,30 |
| Git 32 đường dẫn | 31 | 319,05 / 332,47 | 50,03 / 56,19 | 49,95 / 53,35 | -0,08 / -2,84 |
| pick đã cài | 31 | 80,09 / 86,57 | 21,33 / 23,68 | 20,18 / 23,01 | -1,15 / -0,66 |
| dispatch có truy hồi | 31 | 384,85 / 398,47 | 284,72 / 306,38 | 297,31 / 310,78 | +12,60 / +4,40 |

Chỉ dispatch thực sự đọc bộ nhớ mới, qua tài khoản thử, máy chủ NanoBrain cục bộ và Orca giả. Mỗi lượt bật phải có khóa tài liệu kèm nhãn bằng chứng không đáng tin trong chỉ dẫn. Thứ tự gọi, thư mục và sổ phải giữ nguyên. 19/19 đối chiếu bổ sung khớp. 14 đường kia chạy bản phát hành, không quy dao động ở đó cho truy hồi.

33 lần ghi qua tiến trình riêng, xếp hàng mất 14,54 / 25,30 ms, từ gọi đến đọc lại được mất 29,27 / 46,75 ms. Không cộng chi phí ghi vào mỗi dispatch. Mất kết nối khi đọc vẫn hoàn tất dispatch sau 800,97 ms, không thêm bằng chứng. Quá hạn ghi mô phỏng 522,02 ms. Mỗi lỗi đo một lần, chưa có p95.

## Điểm theo [năm tiêu chí chốt trước](../PLAN.md)

| Tiêu chí | v9 | Blood | Blood + NanoBrain | Căn cứ |
|---|---:|---:|---:|---|
| Tương thích bộ chung | 5 | 5 | 5 | 111/111 mỗi bên, gồm [42 ca cố định](latest/frozen-bin.json), [24 trợ giúp](latest/no_provider_cases.json), [45 kiểm tra qua 7 wrapper](latest/routes.txt). [Lượt bật bộ nhớ](latest/memory_compat.txt). Không dùng làm điểm nghiệm thu toàn bộ. |
| Độ trễ | 4 | 5 | 5 | Tỷ lệ lớn nhất trên 30 phép so p50 và p95 là 1,0000, 0,7689, 0,7799 theo thứ tự cột. Ngưỡng 5 sao là ≤0,8 và 4 sao là ≤1. |
| Truy hồi | — | — | 5 | F1@5 trung bình 1,00, đúng 33/33 tài liệu cho 11 truy vấn có nhãn, không thừa. |
| Khôi phục | — | — | 5 | 5/5 nhóm, [mất xác nhận sau ghi](latest/lost-ack.json), [ngừng và khởi động lại](latest/restart.json), quá hạn giả lập, phát lại và gửi trùng. |
| Cách ly | — | — | 5 | 21/21 yêu cầu cấm bị từ chối, hai dự án tổng hợp, gồm một phản hồi giả mạo mô phỏng. |
| **Trung bình mỗi tiêu chí 20%** | **—** | **—** | **5,0/5** | (5 + 5 + 5 + 5 + 5) / 5. Dấu — là chưa xác minh, không có giao thức bộ nhớ tương đương để chấm. |

**Vì sao từng là 4,8/5?** [Lượt ban đầu](../parity/performance.md) có điểm 5 tương thích, 4 độ trễ, 5 truy hồi, 5 khôi phục, 5 cách ly. Tổng 24 chia 5 bằng 4,8. Tỷ lệ xấu nhất 0,8076 vượt mốc 0,8. Dispatch ban đầu (31 mẫu mỗi bên) lần lượt 379,66 / 389,14, 286,02 / 310,89 và 298,35 / 314,27 ms, tăng 12,33 / 3,38 ms khi bật. [Lượt trước sửa mã biên nhận](paired.md) lần lượt 343,34 / 350,94, 219,44 / 234,63 và 224,26 / 237,69 ms, tăng 4,82 / 3,06 ms. Không gộp các lượt hay quy thay đổi tải nền cho mã.

**Giới hạn nghiệm thu.** Chưa chứng minh thành công bằng UID thật trong [máy ảo biệt lập](reproduce.md), chưa đo tải thật, hệ điều hành khác, truy vấn tự do hay tiết kiệm token. [Bản dựng](build.txt) qua check và 5/5 test, có 221 khuyến nghị lint và 26 cảnh báo thư viện xây cho macOS 27 khi đích liên kết là 15. Không thay v9 hay cấu hình đang chạy. Muốn quay lại chỉ cần dùng bộ v9 nguyên trạng, không chuyển dữ liệu thử nghiệm.
