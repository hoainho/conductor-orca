# Đo trước và sau trên cùng máy

**Kết quả có giới hạn ở bộ thử nghiệm.** Xem [tiêu chí chốt trước khi đo](../PLAN.md), [mẫu gốc](threeway.json), [dispatch](dispatch.json), [ghi và truy hồi](memory.json) và [môi trường](manifest.json). Đơn vị là mili giây, mỗi cặp là p50 / p95. Cột Δ là chênh lệch tuyệt đối so với v9. Cột cuối là phần tăng hoặc giảm khi bật bộ nhớ so với Blood. Giá trị âm là nhanh hơn.

| Đường chạy | n mỗi cấu hình | v9 | Blood | Blood + NanoBrain | Δ Blood | Δ có bộ nhớ | Chi phí thêm bộ nhớ |
|---|---:|---:|---:|---:|---:|---:|---:|
| startup | 31 | 28.73 / 31.37 | 5.25 / 6.03 | 4.98 / 5.58 | -23.48 / -25.33 | -23.75 / -25.79 | -0.27 / -0.45 |
| pick | 201 | 99.01 / 103.76 | 56.83 / 60.85 | 56.55 / 60.53 | -42.17 / -42.91 | -42.46 / -43.23 | -0.29 / -0.32 |
| alert-stub | 31 | 61.10 / 65.93 | 23.10 / 24.03 | 22.73 / 24.42 | -37.99 / -41.90 | -38.37 / -41.50 | -0.37 / +0.40 |
| report | 31 | 34.36 / 37.09 | 5.44 / 6.19 | 5.15 / 5.78 | -28.92 / -30.89 | -29.22 / -31.31 | -0.29 / -0.42 |
| report-many | 31 | 86.25 / 89.36 | 5.91 / 6.78 | 5.39 / 6.13 | -80.35 / -82.58 | -80.86 / -83.23 | -0.51 / -0.65 |
| gate-preview | 31 | 52.36 / 53.98 | 5.84 / 6.35 | 5.35 / 6.63 | -46.52 / -47.63 | -47.01 / -47.35 | -0.49 / +0.28 |
| report-git | 31 | 321.05 / 333.11 | 49.86 / 54.34 | 49.76 / 53.22 | -271.20 / -278.76 | -271.29 / -279.89 | -0.09 / -1.13 |
| installed report-check --help | 31 | 37.39 / 39.95 | 9.93 / 10.98 | 9.51 / 11.81 | -27.47 / -28.97 | -27.88 / -28.14 | -0.41 / +0.82 |
| installed report-check worker-report.json task-spec.yaml | 31 | 42.91 / 44.96 | 10.04 / 10.67 | 9.77 / 10.65 | -32.87 / -34.29 | -33.14 / -34.31 | -0.27 / -0.02 |
| installed policy-check --json | 31 | 43.60 / 45.23 | 10.11 / 10.50 | 9.79 / 10.34 | -33.50 / -34.73 | -33.81 / -34.89 | -0.31 / -0.16 |
| installed pick personal implement --json | 31 | 80.33 / 84.70 | 21.53 / 22.56 | 20.67 / 23.99 | -58.81 / -62.14 | -59.66 / -60.71 | -0.86 / +1.42 |
| installed ledger-append ledger-record.json | 31 | 52.88 / 55.87 | 21.47 / 24.01 | 20.99 / 22.74 | -31.40 / -31.86 | -31.88 / -33.13 | -0.48 / -1.27 |
| installed jev-ask --questions {} | 31 | 63.44 / 67.54 | 17.04 / 17.47 | 15.92 / 18.96 | -46.40 / -50.07 | -47.52 / -48.57 | -1.12 / +1.50 |
| installed context-pack recall unit --task spec --item 42 | 31 | 86.86 / 90.83 | 25.05 / 26.58 | 23.34 / 26.30 | -61.81 / -64.25 | -63.52 / -64.53 | -1.71 / -0.28 |
| dispatch với tài khoản thử nghiệm | 31 | 379.66 / 389.14 | 286.02 / 310.89 | 298.35 / 314.27 | -93.64 / -78.25 | -81.31 / -74.87 | +12.33 / +3.38 |

Máy Apple M5 Pro, 15 CPU logic, 64 GiB, Darwin 27.2.0 arm64. Mỗi vòng đổi cấu hình chạy đầu tiên. Tính cả khởi động tiến trình, đợi tiến trình kết thúc, thu stdout và stderr. Không tính tạo bộ dữ liệu, cài đặt hoặc đặt lại trạng thái. Lấy hạng gần nhất. Mỗi đường chạy có ba vòng làm nóng, riêng dispatch có hai. Git dùng vòng đầu để ghi dấu gọi lệnh. Cả ba cấu hình dùng cùng bộ dữ liệu và công cụ giả lập. Tổng cộng 635 lần đo mỗi cấu hình, 1.905 mẫu. Không kiểm soát tải nền của hệ điều hành.

* 14 đường đầu dùng bản phát hành. Startup là report-check --help. Bảy dòng installed đo sáu tên lệnh, gồm hai cách gọi report-check. Alias-guard được kiểm thử chức năng riêng. Git có 32 đường dẫn, v9 gọi show 32 lần, Blood dùng cat-file theo lô một lần. Kết quả và chỉ mục Git được đối chiếu từng vòng.
* Chỉ dispatch đọc thông tin bổ sung. Trên 14 đường khác, cờ bật có trong môi trường và không phát sinh truy hồi bổ sung. Sai khác vài mili giây ở đó không đủ để kết luận bộ nhớ tăng tốc. Thời gian dispatch gồm sandbox, lệnh giả lập, ghi sổ và truy hồi thực. Bộ tra tài khoản được thay bằng thư mục dùng một lần cho cả ba. Chi phí bộ nhớ ở p50 là +12,33 ms, p95 là +3,38 ms. Khi cổng không nhận kết nối, một lần đo là 798,87 ms tổng cộng, không phải p95. Lệnh vẫn chạy với đúng chuỗi gọi và sổ cũ.
* 33 lần ghi qua tiến trình riêng. Từ gọi đến trả quyền sau xếp hàng là 14,30 / 24,18 ms. Từ gọi đến có kết quả truy hồi bền vững là 29,39 / 46,30 ms, bao gồm đợi tệp xác nhận và chạy một tiến trình đọc khác. Bộ mô phỏng hết hạn ghi nhận 523,82 ms cho một lần thất bại. Đây là phép đo riêng, không cộng vào mọi lần dispatch. Hai cấu hình không có bộ ghi này không được gán chi phí bằng 0.

## Chấm theo năm tiêu chí có trọng số bằng nhau

| Tiêu chí | v9 | Blood | Blood + NanoBrain | Cơ sở |
|---|---:|---:|---:|---|
| Tương thích trong bộ chung | 5/5 | 5/5 | 5/5 | 42 kết quả cố định, 24 lệnh --help và 45 phép thử cài đặt, 111/111 mỗi cấu hình. Đây là bộ so sánh chung. Cổng chấp nhận toàn bộ vẫn mở. |
| Độ trễ | 4/5 | 5/5 | 4/5 | Tỷ lệ xấu nhất lần lượt là 1,0000, 0,7989 và 0,8076 trên 30 tỷ lệ p50 và p95, gồm dispatch thử nghiệm. Mốc 0,8 rất sát kết quả nên điểm có thể đổi khi đo lại. |
| Truy hồi | Chưa xác minh | Chưa xác minh | 5/5 | F1@5 trung bình 1,00. Đúng 33/33 tài liệu thuộc 11 truy vấn, không có tài liệu thừa. Chủ đề và câu mẫu đã giới hạn sẵn. |
| Khôi phục bộ nhớ | Chưa xác minh | Chưa xác minh | 5/5 | 5/5 tình huống gồm mất xác nhận sau ghi, máy chủ ngừng và chạy lại, quá hạn mô phỏng, phát lại và gửi trùng. [Mất xác nhận](lost-ack.json) và [khởi động lại](restart.json). |
| Cách ly bộ nhớ | Chưa xác minh | Chưa xác minh | 5/5 | 21/21 trường hợp bị từ chối, gồm một phản hồi giả mạo và các yêu cầu sai dự án, sai thư mục hoặc có trường dữ liệu cấm. Hai dự án thật trong cơ sở thử nghiệm cho kết quả khác nhau theo đúng phạm vi. |
| **Trung bình trong bộ thử nghiệm** | **Chưa xác minh** | **Chưa xác minh** | **4,8/5** | (5 + 4 + 5 + 5 + 5) / 5. Không tính trung bình khi thiếu bằng chứng. |

Điểm này chỉ áp dụng cho các phép đo trên, không xác nhận sẵn sàng triển khai. Chưa có điểm tổng thể cho bản phát hành trên tài khoản thật của máy ảo. Không đánh giá khả năng truy hồi tự do, tiết kiệm token hay chất lượng công việc của tác nhân. V9 và Blood mặc định có luồng truy hồi cũ, nhưng không có giao thức ghi và bộ dữ liệu được phê duyệt tương đương. Không chuyển điểm từ bộ nhớ mới sang hai cấu hình đó.
