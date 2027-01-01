# Kiểm tra Conductor Blood trên dữ liệu giả lập

**Giữ phát hành.** Đã dựng sạch bằng Blood 0.0.29 trên macOS arm64. Bản so sánh là `3098341a`. Bản đề nghị kiểm tra độc lập là [f1ef88b9](candidate-build.json), chỉ có cha `05d5c174`. [Bản vá độc lập](final.patch) sửa [10 tệp](paths.txt). Không áp dụng kèm hai commit thử nghiệm đã tạm giữ. Kiểm tra Blood và 9/9 bài thử nội bộ thành công, còn 235 gợi ý lint và 52 cảnh báo liên kết. Chưa chuyển môi trường thật.

## Lịch sử và quyền truy cập

| Đối chiếu | Quan sát trước | Kết quả sau |
| --- | --- | --- |
| [Phạm vi dự án](project_cases-candidate.json) | Gọi nhầm dịch vụ 10 lần, trả dữ liệu khi biên nhận chưa khớp | 0 lần gọi sai. Lệnh trực tiếp và qua wrapper đều từ chối dữ liệu chưa xác nhận. Gỡ worktree vẫn giữ 3/3 sự kiện đã xác nhận. Tái sử dụng đường dẫn không cấp quyền đọc thêm. |
| [Ghi chú trên main](note_cases-candidate.json) và [cài lại](origin_cases-candidate.json) | Ghi chú thứ ba cùng mã chạy bị từ chối | Giữ ba sự kiện khác nhau. Bản ghi phát lại, lần chạy trùng và ghi chú không hợp lệ dưới v9 đều trả 2. Qua hai lần gỡ và cài lại, dự án trống tăng 0→1→2 và dự án có dữ liệu tăng 2→3→4. |
| [Tăng trưởng](../growth/release-scale.json) | Trên cả hai bản cũ, ghi dòng 513 thành công nhưng hỏi trạng thái, tìm kiếm và cài lại đều trả 2 | Bản ghép thử `b3730557` tự xác nhận đủ 513, tiếp tục đến 640. Mất dòng cuối khiến cài lại, verify và tìm kiếm từ chối. [Nâng cấp 640 dòng](../growth/release-batch.json) lưu 512, báo 128 chờ, tiếp tục đủ 640/640 rồi quay lui ngoại tuyến và nâng cấp lại. Có 640 ánh xạ dùng chung hai vector do tiêu đề lặp. |
| [Giới hạn](../growth/release-capacity.json) | Tài liệu ghi 8.192 dòng và 512 tóm tắt. Bộ đọc đếm LF nên vẫn nhận 8.193 dòng lặp nếu thiếu LF cuối. | Hỗ trợ 16 MiB, 8.193 bản ghi không trống kể cả trùng và 48 tóm tắt theo chủ đề. Kế hoạch thử 8.241 mục đủ điều kiện. Từ chối 8.194 dòng hoặc dư một byte ở cả hai kiểu kết thúc. [40/40 kiểm tra](../growth/release-limits.json) giữ nguyên dữ liệu và chỉ dẫn đúng. Biên nhận có 644 phần, 41.755 byte ở 640 mục. Giới hạn lý thuyết 8.249 phần, 535.905 byte. Chưa thử tạo đủ 8.241 ánh xạ. |
| [Xác minh](recall_cost-candidate.json) | Kiểm tra toàn bộ tốn nhiều lượt mạng | 512 mục, tìm kiếm kiểm tra cục bộ và đối chiếu riêng tài liệu đã chọn với máy chủ, 7 lượt gọi, p50/p95 141,65/149,90 ms, n=5. Verify toàn bộ 1.029 lượt, 4.867,75 ms, n=1. Thiếu tài liệu khác vẫn cho tìm mục hợp lệ nhưng status, verify, install trả 2/1/2. Thiếu tài liệu được chọn trả 2. |

[Thử hàm lấy ngữ cảnh cho dispatch](dispatch_scope.json) dùng bản dựng chỉ dành cho kiểm thử. Ba lượt hợp lệ, sáu tình huống không có quyền hoặc dịch vụ, biên nhận cũ và sự kiện chưa xác nhận đều cho kết quả dự kiến. Không gọi tác tử thật. Không dùng dữ liệu tài khoản. [Cách dựng và chạy thử tăng trưởng](../growth/reproduce.md).

## Tìm kiếm

| 18 trường hợp công khai | 3098341a | f1ef88b9 |
| --- | ---: | ---: |
| Máy chủ xếp đúng đầu tiên | 11/13 | 11/13 |
| CLI và context-pack đúng | 12/18 | 16/18 |
| Diễn đạt khác cùng nghĩa | 3/5 | 3/5 |
| Trực tiếp | 1/1 | 1/1 |
| Điều kiện loại trừ có chứng cứ | 7/7 | 7/7 |
| Chọn sai trên câu có đáp án | 2 | 0 |
| Không trả lời trên câu có đáp án | 0 | 2 |
| Trả nhầm khi không có căn cứ | 4 | 0 |
| Từ chối khi nhiều kết quả như nhau | 1/1 | 1/1 |

[Đối chứng](public-control.json) và [bản mới](public-candidate.json) đều lặp hai thứ tự khi có thể, trước và sau khởi động lại. Không đổi lựa chọn theo thứ tự. CLI và gói ngữ cảnh trùng 60/60 lượt ở mỗi bản. Trên 46 lượt có đáp án, cả hai chọn đúng 38. Tám lần chọn sai trở thành không trả lời. Trên 14 lượt không có đáp án, số lần trả sai giảm từ 10 xuống 0. Hai trường hợp chưa xử lý là khôi phục dữ liệu bằng tiếng Việt và sửa thiết bị gia dụng bằng tiếng Anh. Cả hai có kết quả máy chủ xếp đầu sai. Không ép chọn kết quả khác khi bằng chứng yếu.

Phiên bản thử `a5555c2b` loại quá nhiều cụm từ. Bản `872c5c8` khôi phục chủ đề tàu và nước nhưng hiểu “loại trừ” như yêu cầu tìm tài liệu khác. Bản `a84df670` kiểm tra đúng điều kiện nhưng bỏ hai cụm bị rút ngắn, đạt 14/18. Bản `f1ef88b9` cần đồng thời điều kiện rõ ràng và danh từ chỉ chủ đề có trong phần đã duyệt. Điều kiện chỉ tồn tại trong bộ nhớ khi đọc. Không ghi thêm văn bản hoặc đổi phiên bản lưu, mô hình, vector hay biên nhận. Không thể xác nhận nhãn mô hình từng vector qua API. Trong [48 lượt điều kiện bổ sung](constraint-candidate.json), đúng 22/24 lượt có đáp án và không có kết quả sai trong 24 lượt âm. Hai lượt còn lại không được từ điển hỗ trợ.

Các phép thử này chỉ dùng dữ liệu giả và hai bộ đầu vào công khai được phép. Chưa có điểm mới từ bộ kín, thử ghi bằng UID macOS riêng hoặc hai đánh giá độc lập trên cùng commit. Không suy ra tốc độ hay độ an toàn khi chạy thật. [Quy trình và giới hạn](reproduce.md).

## Thời gian đo xen kẽ

[36 cặp](paired.json) trên cùng máy và cùng dịch vụ cục bộ, 18 câu × 2 thứ tự, mỗi bản có dữ liệu độc lập. Đảo thứ tự chạy hai bản sau mỗi câu. Thời gian CLI và context-pack gồm khởi động tiến trình. Tính p50 theo trung vị, p95 theo thứ hạng làm tròn lên. Chênh lệch bằng bản mới trừ bản cũ, đơn vị ms.

| Đường gọi | 3098341a p50 / p95 | f1ef88b9 p50 / p95 | Chênh lệch p50 / p95 |
| --- | ---: | ---: | ---: |
| Truy vấn vector gốc | 6,073 / 410,765 | 6,228 / 388,829 | +0,155 / −21,936 |
| CLI | 88,429 / 1.052,322 | 91,672 / 1.004,087 | +3,243 / −48,235 |
| context-pack đã cài | 98,537 / 1.072,921 | 101,587 / 1.057,141 | +3,050 / −15,780 |

[Tổng hợp kết quả](summary.json). Cả hai lệnh khớp 36/36 với lần chạy độc lập ở mỗi bản. Trong 32 lượt tiếng Anh, p95 CLI đổi từ 104,286 thành 101,683 ms. Chỉ có 4 lượt tiếng Việt mỗi bản, p95 CLI là giá trị cao nhất và tăng từ 1.402,006 lên 2.027,263 ms. Mẫu quá nhỏ để kết luận tốc độ. Lần thử khởi động lại có tải nền khác và thời gian cao hơn. Không trộn hai nhóm mẫu.


## Kiểm tra bổ sung bằng dữ liệu tự tạo

[84 lượt có phủ định và đổi thứ tự mệnh đề](intent-candidate.json), gồm tiếng Anh, tiếng Việt và câu trộn hai ngôn ngữ, lặp sau khi khởi động lại. CLI và context-pack trùng 84/84. Máy chủ xếp đúng đầu tiên 36/56 lượt có đáp án trong cả ba lần dựng. Kết quả chọn sau khi kiểm tra ngữ cảnh như sau.

| Bản | Đúng / 56 | Chọn sai | Không chọn | Trả nhầm / 28 lượt âm |
| --- | ---: | ---: | ---: | ---: |
| [Thử tăng trưởng b3730557](intent-growth.json) | 28 | 16 | 12 | 24 |
| [Bộ lọc tạm giữ a5555c2b](intent-held.json) | 16 | 12 | 28 | 0 |
| [Bản giao kiểm tra 7d1e583e](intent-candidate.json) | 52 | 0 | 4 | 0 |

Các bản thử trong bảng được nhận diện theo tiền tố SHA-256 của tệp thực thi. Đối chứng công khai 3098341a ở trên được nhận diện theo commit. Không cộng lẫn các bộ thử.


[Kiểm tra trùng và mơ hồ](ambiguity-candidate.json) trên bản giao xác nhận 12/12 lượt có đáp án và từ chối đủ 12/12 lượt thiếu căn cứ qua hai thứ tự và khởi động lại. Riêng bài thử bổ sung `relevance.py` trên cùng bản giao bị gián đoạn hai lần ở phần dịch tiếng Việt, trả 3 khi truy vấn sau khởi động lại và khi thử dự án một tài liệu. Không có đủ 84 lượt của bài bổ sung trên bản giao. [Kết quả đầy đủ trước đó](relevance-final.json) chỉ áp dụng cho bản thử a84df670.

Theo số tổng hợp nhóm kiểm thử độc lập gửi, kết quả công khai 16/18 được lặp lại nhưng trên 12 câu có đáp án chưa từng thấy, máy chủ xếp đúng 11, CLI chỉ trả đúng 3 và từ chối 9. Không truy cập bộ kín. **Giữ phát hành** và tách điều tra khả năng nhận diễn đạt mới sang nhánh công việc trên nền 9d712b80.

