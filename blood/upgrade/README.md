# Conductor trên Blood và NanoBrain bắt buộc · 01/01/2027

## Cập nhật kiểm tra bản f1ef88b9 · 01/01/2027

**Giữ phát hành.** [Kết quả truy xuất, lịch sử và quyền truy cập](evidence/retrieval/report-vi.md) · [Cách tái lập](evidence/retrieval/reproduce.md) · [Mã băm bản dựng](evidence/retrieval/candidate-build.json). So với 3098341a, CLI và context-pack trên 18 truy vấn công khai tăng từ 12 lên 16 trường hợp đúng. Hai câu có đáp án vẫn chưa tìm được. Mỗi bản đạt 11/13 ở bước xếp hạng gốc. Kiểm tra này chỉ dùng dự án giả lập, chưa thay thế đánh giá độc lập, kiểm tra UID macOS hay điểm vận hành thực tế. Các mục bên dưới ghi lại từng giai đoạn cũ.

## Bổ sung kiểm tra khôi phục và phân tách dự án · 4a277742

**Tạm giữ phát hành.** Bốn commit cục bộ sau `133c1399` là `d9456ad3`, `98bc35ef`, `b76b15eb` và `c3d0f20e`. [Bản dựng và mã băm](evidence/review/build.json) · [22 tệp sửa](evidence/review/delta.txt) · [167 tệp so với v9](evidence/review/sources.txt) · [Lệnh tái lập](evidence/review/reproduce.md). Dựng từ main sạch `844e5a04` cộng phần chênh lệch của nhánh này, ops từ `61b118af` và 4 tệp khôi phục từ `fc63d82e`, giữ riêng nhánh status của tôi. Chưa ghép thay đổi quota và đóng gói của các nhóm khác. Blood 0.0.29 check đạt, test 7/7, lint trả 0 với 235 khuyến nghị, liên kết có 52 cảnh báo nhắm macOS 15. Tất cả trên macOS 27.2.1 arm64, đầu vào tổng hợp, tiến trình Blood bị chặn Python. Không có bằng chứng phát hành trên phiên bản khác.

| Phép thử | Trước | Sau |
| --- | --- | --- |
| [Thiếu sổ](evidence/review/before.json) | Trả sẵn sàng với 1/2 bản ghi, verify 0 | [11 lỗi](evidence/review/restore.json) × 5 lệnh. Plan 2, status 2, verify 1, install 2 và nâng cấp lại 2. Không thay đổi cây dự án ngoài Git, định danh hoặc nội dung tài liệu và số ánh xạ. Hai trường hợp mất đồng thời sổ, chỉ mục và biên nhận cũng chặn refresh 3, chỉ dẫn dùng bản sao riêng. [Bản trung gian 1f1ed3a0](evidence/review/double-loss.json) còn tạo chỉ mục rỗng. |
| [Bản sao nguội](guide.md) | Hai nguồn và hai ánh xạ | Dừng dịch vụ thử, kiểm tra mtree và SHA-256 cho dự án, PostgreSQL và hồ sơ, khôi phục bản sao biệt lập đúng đường dẫn, khởi động lại. Đủ 2/2, ghi mới 3/3, cập nhật tài liệu hợp lệ và quay lui giữ cả 2 dòng sổ. Không chứng minh được đầy đủ nếu mọi thành phần cùng quay về mốc cũ. |
| [Checkpoint hỏng vị trí 1, 2, 3](evidence/review/pre-before.json) | Ghi lại 0, 1, 2 tài liệu và số vector tương ứng trước khi từ chối | [Sau](evidence/review/preflight.json) đều 0 thay đổi. Khôi phục tệp đúng rồi cập nhật 3/3 ở cả ba vị trí. Worker lỗi 3 rồi qua 0, không bỏ kiểm tra quyền. |
| [Cài đặt và ghi](evidence/review/portability.json) | Bản main và v9 thực trong dự án giả | 24 lệnh. Mỗi bản nâng cấp từ 1 dòng, 5/5 tài liệu, hoàn tất việc cũ và thêm việc mới thành 3 dòng, 7/7, quay lui giữ 3, ghi bằng bản cũ thành 4. [Cài trống](evidence/review/controls.json) 0 tài liệu, verify 0. Ngắt cưỡng bức sau 2 vector, tiếp tục đủ 24/24. |
| [Tách dự án](evidence/review/ledger-before.json) | Lẫn kết quả dự án khác ở cả 2 bản, ghi trực tiếp còn 1 chờ | [Sau](evidence/review/ledger_checks.json) nhận 6/7 main, 2/3 v9 kể cả worktree cùng repo, loại đúng 1 dòng ngoài phạm vi mỗi bản. Ghi trực tiếp và qua wrapper thành 8/8 và 4/4, không chờ. |
| [Lịch sử lớn](evidence/review/large-before.json) | 1.050.207 byte, 3 dòng từ trình main, plan/install 2 | [Sau](evidence/review/large_history.json) 3/3, quay lui rồi ghi cũ và nâng cấp lại 4/4, ghi mới 5/5, không chờ, truy hồi đúng. Giữ inode, quyền và toàn bộ tiền tố, cuối có 1.050.963 byte. Đuôi JSON hỏng bị từ chối 2/2. Giới hạn riêng 16 MiB, 8.192 dòng và 512 bản tóm tắt. Cần cả thay đổi khóa của nhóm khôi phục. |
| [Context pack](evidence/review/pack-before2.json) | Báo 1 nhưng xuất 0. Mất chỉ mục làm gọi nhầm 10 lần mỗi lượt | [Sau](evidence/review/pack_checks.json) 4/4 hai thứ tự trên hai bản xuất đủ 1 kèm nguồn, 0 gọi nhầm. Một sự kiện pending trả đúng, hai sự kiện cùng trạng thái từ chối chọn. “project recovery” thiếu thông tin phục hồi nên cố ý không trả. Xem sổ theo item, dispatch, run và kết quả sau cùng. |
| [Dispatch](evidence/review/dispatch_scope.json) | Nguy cơ dùng ngữ cảnh tài khoản | Bản thử riêng gọi thẳng hàm chọn chứng cứ, 2 lần đúng dự án và 6 trường hợp từ chối. Chưa thử toàn lệnh với tài khoản hệ điều hành thật. |
| [Mất kết nối](evidence/review/outage-first.json) | Lần đầu có vector mới và verify qua nhưng kiểm tra đầu tiên thiếu trường memory, bộ thử lỗi | [Lặp có ghi trạng thái](evidence/review/outage-repeat.json) sau mất 55,003 giây, tự khôi phục trong 0,213 giây từ lúc yêu cầu khởi động lại. [Khóa dự án](evidence/review/busy.json) cho thấy có thể nhận status 2 không có memory. Chưa xác định chính xác nguyên nhân lần đầu. Chỉ lặp plan khi hết bận. |
| [Tìm kiếm 512 dòng](evidence/review/cost-before.json) | 1.029 yêu cầu mỗi lần, p50/p95 2.738,80/2.806,32 ms | [Sau](evidence/review/recall_cost.json) 7 yêu cầu, 118,29/122,18 ms. Kiểm toàn bộ tại máy, kiểm phía máy chủ cho kết quả chọn, tổng phía máy chủ để null. Che một tài liệu khác, truy vấn vẫn 0, status/verify/install 2/1/2. Che tài liệu được chọn, truy vấn 2. Verify toàn bộ vẫn 1.029 yêu cầu. |

Đo cả khởi động, 5 mẫu mỗi lượt, p95 là tối đa, qua proxy đếm yêu cầu, cùng SHA-256 đầu vào, NanoBrain thật riêng, 512 ánh xạ dùng chung 2 vector theo nội dung. Thứ tự ngược ở lượt thứ hai [mới](evidence/review/cost-repeat-new.json) 124,89/126,36 ms rồi [cũ](evidence/review/cost-repeat-old.json) 4.856,93/6.723,11 ms. Tạo chỉ mục 512 dòng chậm hơn ở cả hai lượt, từ 8,72 lên 10,42 giây và 11,27 lên 13,27 giây, có thêm kiểm tra toàn lô trước ghi. Chỉ một mẫu cài mỗi lượt, tải máy khác nhau. [Ẩn ánh xạ](evidence/review/missing_proof.json) là giả lập, không tự sửa cơ sở dữ liệu. Nhãn model từng vector chưa xác minh được qua API. [Kiểm tra phủ định](evidence/review/language_controls.json) đúng 12/12 lần cho 3 ví dụ, đảo thứ tự và khởi động lại. Độ đúng truy hồi trên chủ đề hoàn toàn khác cần đánh giá riêng, chưa thể suy từ các kiểm tra trên.

## Báo cáo trước đó · 4363bb3d

**Đề nghị kiểm thử độc lập lại, chưa phát hành.** Gói cục bộ `4363bb3d` đã vượt qua thử nghiệm nâng cấp từ cả hai bản cũ, giữ nguyên sổ khi quay lui và từ chối chọn tùy ý khi hai kết quả ngang nhau. Cài mới tăng 39,26 ms ở trung vị so với v9. Chưa có kết quả bộ truy vấn kín của gói này, nghiệm thu tài khoản macOS thật hoặc hai đánh giá độc lập trên cùng commit tích hợp.

[Hướng dẫn sử dụng và khôi phục](guide.md) · [Dựng gói sạch](../BUILD.md) · [Mã nguồn và mã băm](evidence/build.json) · [159 đường dẫn](evidence/sources.txt) · [13 tệp thay đổi sau cùng](evidence/delta.txt). Đây là báo cáo tại máy thử, tách khỏi commit sản phẩm.

## Những gì đã kiểm tra

- Commit cục bộ `133c139932da921e9abb410d108ae6fa21007f18`, cha `ce51af428bfb516d46825248fcf2a3da47bbf8b2`. Áp dụng riêng phần chênh lệch từ v9 lên bản sạch của main `844e5a04` và bổ sung đúng tệp ops_status được duyệt riêng. Không đưa lịch sử v9 hay PR 10 vào main. Blood 0.0.29 check thành công, test 7/7, lint trả 0 với 234 khuyến nghị. Hai lượt liên kết có tổng cộng 52 cảnh báo thư viện dựng trên macOS 27 nhắm phiên bản thấp hơn. Biên dịch lại bằng trình biên dịch đã kiểm tra cho kết quả trùng từng byte với gói. Chưa xác nhận macOS cũ hơn.
- [Cài đặt](evidence/port.json) chạy trên gói riêng ngoài thư mục nguồn, chặn Python cho lệnh Blood. Xác nhận đủ 24 lệnh, cùng mã nhị phân với guard do Conductor quản lý. Sáu kiểm tra mẫu trong verify thành công, kể cả hai lượt pick. Trình dựng, bộ thử, bản Python cũ và chương trình Python do người dùng cấu hình riêng vẫn cần Python. Không gọi dịch vụ thật của người dùng hay khởi chạy tác nhân.
- [Trợ giúp](evidence/help.json) khớp stdout v9 24/24 lệnh trực tiếp và 7/7 qua trình bao đã cài. So với main là 9/11 và 5/7. Hai khác biệt là pick và ledger-append có thêm giao diện v9. Không coi đây là bằng chứng cho mọi hành vi. [Gợi ý quản lý](evidence/tty.json) chỉ thêm khi có terminal, 694 byte so với 595 byte qua pipe.
- Mỗi bản main và v9 do chính trình cài cũ tạo có 14 mục, 5 đủ điều kiện, 4 không hợp lệ hoặc nhạy cảm, 5 tệp riêng hoặc không xác định. Lần đầu 5/5 tài liệu có vector cục bộ và bằng chứng phía máy chủ, 0 chờ, 0 lỗi. Thời gian trọn lệnh lần lượt 464,82 và 440,68 ms, mỗi bản một mẫu. Hoàn tất việc cũ bằng dịch vụ giả và ghi việc mới lên 7/7. Sổ 1 → 3 dòng, sau rollback ngoại tuyến vẫn 3, xác minh bằng trình cũ và ghi tiếp thành 4. Bản sao riêng chỉ bảo vệ tệp cài đặt được quản lý. Cần giữ đúng checkout cũ và sao lưu dữ liệu dự án riêng.
- Cả plan và install từ chối trước khi ghi ở 10/10 phép thử, mã 2, gồm phiên bản PR 10 **mô phỏng bằng trường phiên bản**, manifest hỏng, sai đường dẫn, thiếu và sửa checkout. Xác minh lịch sử trả 0. Sai nhãn cục bộ hoặc phiên bản tiền xử lý đều khiến status/recall/verify/install trả 2/2/1/2. Khôi phục tệp gốc rồi verify trả 0. [Thiếu đĩa](evidence/low.json) chỉ là nhị phân đối chứng báo dung lượng trống bằng 0, cả hai lệnh trả 2, trạng thái giữ nguyên.
- [Gián đoạn](evidence/controls.json) chặn thiếu cổng và thiếu mô hình, khôi phục cài mới theo hướng dẫn uninstall → install → verify. Dừng cưỡng bức sau 2/24 vector, chạy tiếp đủ 24 ánh xạ, 0 chờ. Sau thêm sự kiện, đổi định dạng JSON và phát lại, đủ 28 ánh xạ, 4 vector phân biệt, bỏ qua 1 bản lặp, không ghi lại. Hai tên cùng inode bị từ chối. Chỉ sau khi chủ fixture giữ riêng cả hai tên, ứng dụng mới tạo lại 1 vector và 0 tài liệu. [Mất dịch vụ](evidence/outage.json) 55,01 giây làm verify thất bại đúng dự kiến, tự có vector thứ hai sau 0,273 giây từ lúc yêu cầu khởi động lại, verify qua và trạng thái giữ nguyên. Đây là một mẫu trên bản sao gói thử dùng cùng nhị phân. Hết ngân sách thử lại cần lần ghi hợp lệ tiếp theo hoặc tiếp tục theo hướng dẫn.
- [Đổi hồ sơ](evidence/refresh.json) dùng ba sự kiện cũ từ `566775f0`, tháo trình cài cũ giữ dữ liệu rồi thử bản mới. Dự báo 3 chờ, sau đó 3/3 ánh xạ và vector, giữ cả ba khóa nguồn và bản vector cũ riêng tư. Thử lần hai không ghi thêm. Không suy ra có thể ghi đè checkout đang dùng.
- [Thiếu bằng chứng ánh xạ](evidence/fault.json) dùng proxy thử che phản hồi vsearch, không sửa DB. Recall/verify/install trả 1/1/3, chờ 1, không ghi tài liệu mới. Phục hồi phản hồi rồi verify qua. Nếu mất ánh xạ thật và hàng đợi trống phải phục hồi từ bản sao tương ứng theo hướng dẫn. Chưa chứng minh tự sửa được ánh xạ đã mất.

## Truy hồi

[Trước](evidence/collision-before.json) hai biểu diễn giống nhau có điểm bằng nhau, đảo thứ tự sổ làm đổi tài liệu thắng. [Sau](evidence/ambiguity.json) ba truy vấn tự tạo tiếng Anh, tiếng Việt và hỗn hợp × hai thứ tự × trước và sau khởi động lại đúng 12/12. Ba trường hợp chỉ còn siêu dữ liệu, hòa điểm hoặc không hỗ trợ từ chối chọn 12/12. Đây là sáu trường hợp phát triển, không phải 24 truy vấn độc lập. Mỗi sự kiện còn mã nguồn riêng. Điểm cosine dưới 0,30 hoặc chênh lệch không quá 0,01 không đủ để trả một kết quả. Bộ lọc áp dụng trong Conductor. vsearch thô vẫn có thể xếp hạng kết quả hòa.

NanoBrain v2026.12.1504, PostgreSQL 16.16 và pgvector 0.8.1 trong môi trường riêng. Apple `apple-en-512-r1`, tiền xử lý `apple-lexical-en1-vi-hf2` dùng tối đa bảy từ khóa đã lọc, dịch Việt → Anh chất lượng cao khi có sẵn trên máy. Không tải mô hình. Tiêu đề tự do có thể bị lược nghĩa. Chưa xác minh tiếng Việt không dấu, mọi dạng dữ liệu nhạy cảm hoặc độ chính xác xuyên ngôn ngữ trên tập độc lập. Xác minh cấu hình dịch vụ, hồ sơ cục bộ và kết quả vsearch đúng nguồn. API không cung cấp nhãn mô hình của từng vector lưu trữ, nên `stored_model_label=unverified`. Truy vấn SQL chỉ đọc trong thử nghiệm trên cơ sở dữ liệu tổng hợp, ứng dụng không cần truy cập DB.

## Chi phí sử dụng và điểm

[Mẫu thô](evidence/bench.json) trên Apple M5 Pro arm64 macOS 27.2.1, cùng dự án Git trống và cấu hình mẫu, đảo thứ tự, một lượt làm nóng rồi 31 mẫu mỗi ô, 558 mẫu. Đơn vị ms, p50 / p95 thứ hạng gần trên, gồm khởi động và sandbox. Dịch vụ đã chạy, verify cho phép chương trình mẫu Python như nhau. Cột Δ bằng gói mới trừ Blood đối chứng. Đối chứng là nhị phân lịch sử, chênh lệch bao gồm các thay đổi khác.

| Lệnh | v9 | Blood đối chứng | Blood + NanoBrain | Δ |
|---|---:|---:|---:|---:|
| Trợ giúp | 54,28 / 60,90 | 10,55 / 12,17 | 13,60 / 16,33 | +3,05 / +4,15 |
| Plan | 90,19 / 93,96 | 37,21 / 44,34 | 55,94 / 60,03 | +18,72 / +15,70 |
| Cài mới | 90,90 / 97,79 | 72,03 / 77,03 | 130,16 / 135,55 | +58,13 / +58,52 |
| Cài lại | 90,25 / 94,88 | 38,28 / 41,87 | 81,59 / 92,41 | +43,32 / +50,54 |
| Policy đã cài | 112,73 / 123,26 | 72,97 / 75,59 | 77,66 / 81,02 | +4,69 / +5,43 |
| Verify | 547,47 / 572,66 | 311,54 / 327,08 | 298,33 / 322,78 | −13,21 / −4,29 |

Vẫn ba lệnh plan, install, verify khi đã đủ điều kiện, không hỏi tương tác. Cần thêm cấu hình dịch vụ cục bộ, mô hình, cổng một lần và giữ dịch vụ chạy. Dùng plan --status để theo dõi. So v9, verify giảm 249,15 / 249,88 ms, cài mới tăng 39,26 / 37,76 ms. Gói khoảng 7,64 MiB trên đĩa, bộ thử dịch vụ có dữ liệu riêng khoảng 124 MiB, chưa tính tài nguyên ngôn ngữ.

[Thang điểm chốt trước](../PLAN.md), mỗi tiêu chí 20%. Dấu — nghĩa là chưa đủ bằng chứng. Chỉ chấm riêng lát cắt sáu đường chạy đã đo, chưa thể tính điểm phát hành.

| Tiêu chí | v9 | Blood | Blood + NanoBrain | Căn cứ |
|---|---:|---:|---:|---|
| Tương thích | — | — | — | 186/186 lượt đo thành công mỗi bên, chưa chạy lại toàn bộ ca cố định trên gói này |
| Độ trễ của sáu lệnh trên | 4/5 | 5/5 | 1/5 | Tỷ số xấu nhất trên 12 chỉ số so v9 là 1,000 / 0,792 / 1,432 |
| Truy hồi | — | — | — | Chưa có F1@5 trên bộ độc lập của gói này |
| Khôi phục | — | — | — | Các thử nghiệm ở trên chưa bao phủ mọi thời hạn và dạng lỗi |
| Cách ly | — | — | — | Chưa đủ ma trận phủ định của bản mới |
| Tổng | — | — | — | Không nội suy |

[Đối chứng cũ](../faults/README.md) dùng bộ nhớ tùy chọn, điểm 4,8 khi đó là (5 + 4 + 5 + 5 + 5)/5. Dispatch giả có truy hồi khi đó, 31 mẫu mỗi bên, lần lượt 384,85 / 398,47, 284,72 / 306,38 và 297,31 / 310,78 ms. Chưa đo lại dispatch, pick 201 mẫu, alert và báo cáo Git trên bản bắt buộc này. Giữ riêng 385 khác biệt gốc trên 1.555 phương thức, gồm 2 ca đóng gói và 383 ca UID (382 dispatch, 1 quota). Chặn cùng quyền đọc thư mục người dùng thì mỗi bên qua 25/408, 380 lỗi kiểm tra và 3 lỗi chạy. Chưa nghiệm thu ghi dưới UID thật.

[Kiểm tra máy](evidence/host.json) hỗ trợ ảo hóa, CPU nhàn 73,73–85,20%, áp lực bộ nhớ mức 1, không swap. Trống 74,42 GiB lúc kiểm tra và 71,64 GiB khi ghi bằng chứng, dưới mức 75,964 GiB cho ảnh Apple, đĩa khách, cài tạm, công cụ và dự phòng. Dự tính thêm ít nhất 0,25 GiB cho bộ thử cục bộ, chưa biết kích thước gói ngôn ngữ khách. Không tạo VM. Chỉ tiếp tục khi đủ dung lượng, chủ máy tự xử lý điều khoản và quản trị viên đầu tiên, sau đó chạy [quy trình tài khoản thường](../guest/README.md).

## Lặp lại trong môi trường riêng

Theo [BUILD](../BUILD.md), dùng hai Git object cũ riêng cho kiểm thử lịch sử. R là gói mới, K là gói đối chứng 566775f0, N là thư mục dịch vụ tổng hợp vừa khởi động, B là thư mục pg chỉ chứa công cụ và CONTROL là nhị phân 81028f77. Không dùng hồ sơ thật. Dừng dịch vụ thử sau khi chạy.

```sh
python3 -IB blood/upgrade/portability.py "$N" "$R" --with-historical-pins
python3 -IB blood/upgrade/ambiguity.py "$B" "$K" --baseline
python3 -IB blood/upgrade/ambiguity.py "$B" "$R"
python3 -IB blood/upgrade/profile_refresh.py "$N" "$R" "$B" "$K"
python3 -IB blood/upgrade/missing_proof.py "$N" "$R"
python3 -IB blood/upgrade/outage.py "$B" "$R/native-bin/conductor-install"
python3 -IB blood/upgrade/bench.py "$N" "$R" "$CONTROL"
python3 -IB - "$N" "$R" "$B" <<'PY'
import sys, json
from pathlib import Path
sys.path.insert(0, 'blood/upgrade')
from controls import Trial, controls
n, r = map(Path, sys.argv[1:3])
print(json.dumps(controls(Trial(n, r, package=r), n), indent=2))
PY
```

Các tệp có hậu tố 1150 và 5667 là đối chứng cũ. Tất cả dịch vụ thử của lượt này đã dừng. Chưa đẩy, ghép mã, cài lên máy người dùng hay triển khai.
