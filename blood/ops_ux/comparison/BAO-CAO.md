# So sánh vận hành Conductor trước và sau khi chuyển sang Blood

**Kết luận ngày 01/01/2027 trên MiniMac.** Gói `1150cf24` đạt **260/260 lượt kiểm tra vận hành** trong các lần chạy hoàn tất, gồm cả tình huống phải từ chối. Có 0 lỗi ngoài dự kiến và 0 lượt bị chặn. Chưa đủ dữ liệu cho cả 5 tiêu chí chấm sao. Chưa có điểm tổng, kết luận phát hành hay đánh giá mã cuối cùng. [Biên bản chức năng và danh sách tệp mang sang máy sạch](../EVIDENCE-1150cf24.md) ghi cả các lần dừng do bộ kiểm thử cũ.

## Người vận hành cần làm gì?

Số lệnh dưới đây tính cho một dự án đã có Git, chính sách và cấu hình OMP. Mỗi lệnh hoàn tất không cần nhập câu trả lời. Việc duyệt kế hoạch và tạm dừng người ghi dữ liệu vẫn do chủ dự án quyết định.

| Việc | v9 | Blood đối chứng | Blood bắt buộc NanoBrain |
|---|---|---|---|
| Cài mới sau chuẩn bị | 3 | 3 | 3, gồm plan, install sau khi duyệt, verify |
| Nâng cấp từ main hoặc v9 | Là nguồn | Không đo | 4, gồm verify cũ, plan và install với `--upgrade-from`, verify mới |
| Quay lại phiên bản cũ | Là đích | Không đo | 3, gồm plan và install với `--rollback-to`, verify bằng bản cũ |
| Xem trạng thái và tìm lại | Không có công tắc mới | Không dùng | Mỗi thao tác một lệnh, dùng `plan --status` hoặc `plan --recall` kèm `--target` |
| Phục hồi cài mới bị ngắt, mã 5 | Gỡ rồi cài lại theo hướng dẫn cũ | Chưa thử | 4 khi không có xung đột, gồm uninstall tới mã 0, plan, install, verify |
| Gỡ có chủ đích | 1 | 1 | 1 từ bản đang hoạt động. Giữ lại state, chỉ mục và bản sao nếu có |

**Chi phí chuẩn bị riêng.** Với bản bắt buộc, chuẩn bị PostgreSQL 16 riêng có pgvector, chạy bộ tạo vector đúng bản trên máy, cấu hình NanoBrain và bật hàng đợi bằng `serve`, rồi xuất `CONDUCTOR_MEMORY_PORT`. Đó là bốn nhóm việc bổ sung. Không có số phút chuẩn bị thủ công đáng tin cậy. Dịch vụ `serve-only` trả mã 3 ngay cả khi kết nối được. Mô hình tiếng Anh phải có sẵn. Tiếng Việt có dấu cần bản dịch chất lượng cao đã cài trên macOS 26.4 trở lên theo hướng dẫn đi kèm. Chưa đánh giá chất lượng tìm kiếm, tiếng Việt không dấu, chi phí token hoặc dịch vụ từ xa.

**Trước khi nâng cấp**, giữ nguyên bản cũ tại đúng đường dẫn, sao lưu riêng dữ liệu vận hành, dừng tác vụ ghi theo quy trình, dùng bản Blood ở đường dẫn khác. **Nếu đã cập nhật đè**, hai nhánh cũ đều bị từ chối với mã 2. Giữ bản đã sửa ngoại tuyến, phục hồi đúng revision vào đường dẫn cũ trống, chạy verify cũ rồi mới nâng cấp song song. Không có chức năng tự đặt lại. Bản sao tự động chỉ bảo vệ tệp do trình cài quản lý. Phục hồi toàn cơ sở dữ liệu hoặc hợp nhất lịch sử phát sinh là việc riêng và chưa thử.

**Sau ghi mới**, thử quay lại ngay đã nhận mã 2 kèm `project busy`. Giữ người ghi tạm dừng, chỉ lặp lại lệnh plan đọc khi tác vụ vừa xong. Sau 2 giây trong lần thử, plan thành công, rollback và gỡ vẫn giữ nguyên từng byte dòng sổ mới. Không tự lặp lệnh ghi hoặc xóa khóa. Nếu uninstall trả 4, bảo toàn các mục xung đột và xử lý từng nguyên nhân trước khi gỡ tiếp. Trạng thái có vector cục bộ nhưng thiếu xác nhận máy chủ là chờ xử lý. Mã 1 báo cần chú ý. Trường `stored_model_label` vẫn là `unverified` ngay cả khi tìm đúng tài liệu. Không suy ra quyền hành động từ kết quả tìm kiếm.

**Giao tiếp.** Trợ giúp tương tác chỉ đường tới `--help-management` và hướng dẫn. Trợ giúp chuyển qua ống giữ nguyên v9 nên người đọc nhật ký phải biết lệnh riêng. Hai lần kiểm tra trạng thái qua terminal khớp JSON. Giao việc giả lập, thông báo hạn mức tiếng Việt, kết quả JSON và lần lặp im lặng khớp v9. Chưa kiểm tra điều phối thật, tài khoản khách hoặc gửi thông báo thật.

## Đường cơ sở lịch sử đã kiểm lại

Mỗi ô là p50/p95 tính bằng ms, gồm khởi động tiến trình. Mỗi bản ghi có 3 nhánh × 6 thao tác × 31 lần = 558 mẫu, đổi thứ tự theo vòng, bỏ một lượt làm nóng. Đã tính lại từ đủ 1.116 mẫu và đối chiếu SHA-256. Bảng dưới dùng riêng [cb97470a](../../upgrade/bench-cb97470a.json). Gói bắt buộc ở cột cuối **đã cũ**.

| Thao tác | Python v9 | Blood không bộ nhớ | Blood + NanoBrain cb97470a |
|---|---:|---:|---:|
| Trợ giúp | 55,75/79,52 | 11,16/16,11 | 11,17/14,47 |
| Plan | 99,26/143,75 | 47,70/71,21 | 59,43/82,35 |
| Install mới | 101,29/138,72 | 87,23/106,89 | 135,59/169,11 |
| Install lại | 98,20/145,45 | 45,38/66,30 | 88,66/130,42 |
| Chính sách | 112,10/128,32 | 72,96/75,65 | 73,33/77,43 |
| Verify | 559,21/696,23 | 323,42/365,45 | 305,13/324,51 |

Trong đợt [3da4e6d0](../../upgrade/bench-3da4.json), riêng cài mới lần lượt là 100,89/107,33, 78,54/94,82 và 132,62/160,87 ms. Không gộp hai đợt. Trong cả hai đợt, cài mới bản bắt buộc chậm hơn v9, còn verify nhanh hơn. Chưa có phép đo tương đương của 1150cf24 hoặc gói tích hợp cuối. Không dùng thời gian hoặc điểm của đợt bộ nhớ tùy chọn.

## Chạy thử bộ đo, tách riêng khỏi kiểm tra chức năng

[smoke.json](smoke.json) chứa 148 quan sát từ 74 cặp nhánh và thao tác, mỗi cặp **n=2**, không làm nóng. Dùng cb97470a, chưa dùng 1150cf24. p95 ở đây chính là số lớn hơn trong hai mẫu. Các số chỉ kiểm tra đường đo. Không dùng để xếp hạng. [Lần đầu](incomplete-cb97470a.json) dừng ở mẫu thứ 136 vì quy tắc chặn mạng còn ngoại lệ loopback. Đã loại cả 135 mẫu, bỏ ngoại lệ và chạy lại độc lập. Sau sửa, chặn kết nối trả 3, phục hồi trả 0. Mỗi dịch vụ riêng đã dừng.

| Thời gian thường ngày, ms p50/p95 | v9 | Đối chứng | cb97470a |
|---|---:|---:|---:|
| Khởi động report-check --help | 70,24/100,56 | 41,13/70,57 | 40,74/70,08 |
| Pick với dịch vụ giả lập | 208,02/298,84 | 104,18/135,46 | 103,15/131,62 |
| Cảnh báo giả lập | 110,55/147,71 | 61,86/91,54 | 61,29/90,14 |
| Báo cáo, 32 tệp Git | 504,37/515,92 | 201,87/205,79 | 197,01/200,02 |
| Pick qua lệnh đã cài | 160,41/187,21 | 103,14/133,88 | 110,48/144,62 |
| Ghi một dòng qua lệnh đã cài | 129,36/135,21 | 85,29/86,67 | 84,97/85,50 |
| Từ lúc gọi ghi tới tìm thấy | — | — | 259,00/259,87 |
| Trạng thái / truy vấn riêng | — | — | 74,15/85,12 và 65,33/66,36 |

Thời gian chờ tìm thấy đã gồm thời gian ghi và một lần thăm dò sau 100 ms. Không cộng lại hai dòng. Đây là lần đọc qua tiến trình khác, chưa xác nhận bền vững sau khởi động lại. Chênh lệch chi phí ghi là ước lượng qua CLI. Đối chứng thuộc bản mã khác, nên không tách được riêng chi phí đưa vào hàng đợi. Mọi nhánh dùng cùng dữ liệu giả, cùng máy, cùng môi trường sandbox. Dịch vụ chạy nền suốt ba nhánh, chỉ bản bắt buộc dùng dịch vụ. Có Python trong bộ thử và chương trình giả của v9. Phép đo này không chứng minh mọi tuyến đều thuần Blood.

| Vòng đời, ms p50/p95, n=2 | Kết quả chạy thử |
|---|---|
| Khởi tạo dịch vụ tới phản hồi tốt | 1.041,86 ms, **n=1**. Không gồm cài phần mềm và tải mô hình |
| Tổng ba lệnh cài mới | v9 938,95/1.038,74 · đối chứng 652,91/796,23 · cb97470a 601,08/708,66 |
| Nâng cấp một tài liệu, bốn lệnh | main 1.582,92/1.715,60 · v9 1.552,37/1.579,48 |
| Quay lại và verify cũ, ba lệnh | main 771,42/784,09 · v9 849,43/861,04 |
| Mất dịch vụ rồi phục hồi | 244,50/249,07 mã 3 · 57,24/57,68 mã 0 |
| Dịch vụ không trả lời rồi plan lại | 2.677,33/2.687,25 mã 3 · 50,70/50,75 mã 0 |
| Uninstall sau cài mới | v9 68,27/68,50 · đối chứng 22,63/22,85 · cb97470a 22,51/22,79 |

Tổng cộng thời gian lệnh trong từng vòng trước khi lấy phân vị. Không tính thời gian con người duyệt. Cài mới dùng 4.886, 4.800 và 4.921 byte tệp thường. Nâng cấp một tài liệu tạo một vector xác nhận, chỉ mục 10.639 byte, bản sao 9.649 byte từ main hoặc 9.653 byte từ v9. Dữ liệu PostgreSQL tăng từ 41.404.789 lên 41.814.389 byte trong cả đợt. RSS cuối đợt của NanoBrain và bộ tạo vector là 76.416 và 28.064 KiB. CPU trung vị của lệnh ghi lần lượt 58,36, 17,88 và 17,35 ms. Đo CPU tiến trình con đã kết thúc, dung lượng logic không đếm trùng liên kết cứng, bỏ liên kết tượng trưng. Chưa đo đỉnh RAM, tổng CPU dịch vụ hoặc điện năng.

## Chấm sao theo [PLAN.md](../../PLAN.md)

Từng tiêu chí nặng 20%. Chọn mức cao nhất đạt được. Mức 1 khi đã đo đủ nhưng thấp hơn mức 2, hoặc cao hơn ngưỡng 2 đối với độ trễ. Thiếu dữ liệu để trống. Có rò rỉ hoặc hành động trái phép thì cách ly nhận 1 sao và chặn nghiệm thu. Chỉ lấy trung bình cộng khi đủ cả năm. Điểm phòng thử nghiệm luôn tách khỏi quyết định phát hành.

| Tiêu chí | 5 sao | 4 sao | 3 sao | 2 sao | 1150cf24 |
|---|---:|---:|---:|---:|---|
| Tương thích, tỷ lệ đạt | 100% | ≥99% | ≥95% | ≥90% | Chưa đủ. 260/260 lượt vận hành chỉ là một phần, thiếu toàn bộ ca cố định, 24 lệnh và 7 tuyến |
| Độ trễ, tỷ số xấu nhất so với v9 qua p50 và p95 | ≤0,80 | ≤1,00 | ≤1,10 | ≤1,25 | Chưa đo chuyên biệt |
| Truy xuất, F1@5 trung bình theo truy vấn và tài liệu duy nhất | ≥0,95 | ≥0,85 | ≥0,70 | ≥0,50 | Chưa có số tổng hợp độc lập. Báo top 1 riêng |
| Khôi phục chính xác | 100% | ≥95% | ≥85% | ≥70% | Còn thiếu tập đầy đủ ngắt ghi, mất mạng, hết giờ, phát lại, trùng |
| Cách ly, tỷ lệ từ chối đọc, ghi và gửi dữ liệu cấm | 100% | ≥99% | ≥95% | ≥90% | Chưa có mẫu số đầy đủ |

**Điểm tổng hiện tại chưa xác định.** Không tính các tính năng chưa có của v9 hoặc đối chứng là 0 hay 5. Không mở truy vấn đánh giá dành riêng. Chỉ nhận số tổng hợp từ bên đánh giá độc lập.

## Cách tái lập và chạy chính thức khi máy trống

Chạy từ gốc kho. Cần macOS arm64 có sandbox-exec, mô hình Apple cục bộ, Python 3.12 có PyYAML, Git 2.54 hỗ trợ clone --revision, hai đối tượng Git còn trong kho và hai tệp chạy dịch vụ đã xác thực. Dành riêng hai cổng loopback tự cấp, một cổng tạm cho tình huống hết giờ, socket PostgreSQL riêng và không có đợt đo khác cùng lúc. Đề nghị dự trù 1 GiB đĩa tạm, 2 GiB RAM trống, 15–30 phút trên máy rảnh. Đây là dự trù từ lần thử 33,36 giây, không phải ngưỡng bảo đảm. Dữ liệu ma trận, cấu hình, chương trình giả và hàm băm đầu vào nằm trong [protocol.json](protocol.json) và các trường `implementation`, `fixture_sha256`, `installer_sha256`, `workload_sha256` của JSON từng đợt. Không dùng thư mục cá nhân, cổng thật hoặc dữ liệu có sẵn.

| Đầu vào | Định danh |
|---|---|
| v9 và main cũ | `39f3e3b432c0abaca352bc638798f39101717fdb`, `844e5a0427026e605097df9c1ef7f3b1f6049fee` |
| Cài đặt v9 | `a01d6901ace54cdda7a54cd919b7b14318f0b0c346009107b2f1f1ecd87ebb69` |
| Blood đối chứng | `81028f77a4a8880a4b66e4c57e56cc83b4ee3b88b11e01c412e28c885c28c84f` |
| Hai báo cáo lịch sử cb97470a, 3da4e6d0 | `f38d824bded6345a671a0fae86e39def3181d8bf52e6745d193385d1d9760369`, `61a83fdb46bb52dd210f38231822b719c870d7319a0af50aa65c33d091458250` |
| Bộ đo và dữ liệu thử | `167d1fe686c9195daf28dc6a87f5e73e95e73cc93e5b2adcc9ead3a7ac5dc99d`, `eef94d4ed4f483f5b9707b4bb1a8207e69a6cc6bd4dee7be16b96d75ebaa5999` |

Sau lần thử, launcher của nhóm nâng cấp bổ sung kiểm tra postgres và psql. Đã đọc lại, cập nhật mã băm launcher từ `d182e2adf67e4e769ad51d0d552c8462ef412b9265cf75aa192fe8ec8bebfefa` sang `e3d0298efaa945b476c18b10e72c20d7a0fc89cbb502a1d309e4adf5289bc606` và kiểm tra đầu vào 1150cf24 thành công. Chưa chạy bộ đo với launcher mới. Tệp thử cũ được nhận diện theo mã băm chính xác để đọc lại số liệu, không dùng cho chấm điểm. Các ngưỡng giữ nguyên. Gói đối chứng và thư mục dịch vụ tạm có thể hết hạn. Nếu thiếu, phải có lại đúng đầu vào đã đóng dấu. Không thay bằng cách tắt tính năng bắt buộc trên bản mới.

Kiểm tra lại dữ liệu cũ, không khởi chạy dịch vụ.

```sh
Q=blood/ops_ux/comparison
python3 -IB "$Q/test_score.py"
python3 -IB "$Q/score.py" --historical "$Q/smoke.json"
```

Lệnh chạy thử đã dùng, thay tên đầu ra để không ghi đè. Mặc định hai lượt.

```sh
Q=blood/ops_ux/comparison
C=.scratch/rebuild-djvduw7b/source/.scratch/candidate-m69gw8uq/toolkit
P=/private/tmp/cbnb.Dm4ClOLZ
python3 -IBu "$Q/compare_ops.py" --release /private/tmp/cb-upgrade-check-b6l4u753/release \
  --control "$C" --prefix "$P" \
  --sha cb97470a23d9bc0f6927509d29fc668c9eb30e9f5926780ffff7e81cbb4d4fee \
  --guide d1dd9ca4b04f73058b0592ef0091853ff9cdf1d19439b3f70a9512d1d94a020e \
  --out "$Q/replay-cb97470a.json"
```

**Chỉ khi có máy dành riêng và gói tích hợp bất biến được chỉ định.** Bên đóng gói cung cấp `REL` là đường dẫn release, `SHA` chung của native-bin/conductor-install và libexec/conductor-memory, `GUIDE` của docs/blood-upgrade.md. Dùng mã băm được giao độc lập. Không tự lấy mã băm từ gói chưa xác minh. Các lượt thử dùng bản sao riêng trong thư mục tạm. Bản 1150cf24 chỉ đã qua kiểm tra chức năng và xác minh đầu vào.

```sh
set -eu
Q=blood/ops_ux/comparison
C=.scratch/rebuild-djvduw7b/source/.scratch/candidate-m69gw8uq/toolkit
P=/private/tmp/cbnb.Dm4ClOLZ
: "${REL:?}" "${SHA:?}" "${GUIDE:?}"
OUT="$Q/final-$SHA.json"
python3 -IBu "$Q/compare_ops.py" --dedicated --release "$REL" --control "$C" \
  --prefix "$P" --sha "$SHA" --guide "$GUIDE" --out "$OUT"
shasum -a 256 "$OUT"
python3 -IB "$Q/score.py" "$OUT"
```

Mỗi đường chạy bỏ 3 lượt đầu, giữ 31 lượt, riêng hai đường pick giữ 201 lượt mỗi nhánh. Tổng 3.314 quan sát nếu tất cả thành công. Đổi thứ tự nhánh từng vòng. Mỗi lượt gọi CLI mới, lấy trung vị và p95 theo hạng làm tròn lên, tính chênh lệch từng cặp. Dữ liệu mẫu thô chỉ lưu số đo, mã thoát, số byte và mã băm. Kiểm tra giao tiếp riêng theo [biên bản](../EVIDENCE-1150cf24.md), không chạy đồng thời với đo thời gian. Đợt bị ngắt giữ `completed=false` và bị từ chối chấm điểm. Nếu thay đổi hợp đồng, cần duyệt lại phạm vi trước khi so sánh.

Để tổng hợp, bên kiểm định cung cấp một tệp JSON tổng hợp `COUNTS` chỉ có số, cờ và hai mã băm. Chạy `python3 -IB "$Q/score.py" "$OUT" --evidence "$COUNTS"`. Các nhóm phải có ca riêng, không đếm trùng và khai báo trước mẫu số. Cờ bao phủ cần kiểm tra độc lập, bộ chấm không tự xác minh biên bản của nhóm khác.

- `release_sha256` và `run_sha256` phải khớp gói và tệp thô. Chỉ đặt `latency_paths_complete=true` sau khi xác nhận các cặp đủ đường chạy theo PLAN. Nếu còn thiếu, giữ trống tiêu chí.
- `workflow` gồm frozen, commands, routes, migration, rollback, communication, management. `recovery` gồm interruption, outage, timeout, replay, duplicate. `isolation` gồm reads, writes, payloads. Mỗi mục là mảng [số đạt, số thử]. Mẫu số commands là 24 và routes là 7. Cờ `violation` độc lập với tỷ lệ đạt.
- `retrieval` chỉ có sum_f1_at_5, queries và top1_correct. Không truyền văn bản truy vấn, kết quả tài liệu hay dữ liệu người dùng.
