# Kiểm tra vận hành Conductor trên MiniMac · 32cf07a1

**260/260 lượt kiểm tra vận hành đạt. Khôi phục logic đạt 14/14. Bộ 58 tình huống theo đúng tiêu chí cũ có 55 đạt, 3 lỗi, 0 bị chặn.** Không cộng các mẫu này với nhau. Bộ 58 đã bao gồm 14 ca khôi phục. Câu hỏi về lưu trữ từng thất bại nay trả đúng tài liệu. Hai phép thử bổ sung cho thấy người vận hành chưa thể dựa vào mã thoát 0 để xác nhận đã gỡ sạch hoặc khôi phục đủ lịch sử.

## Hai rủi ro cần xử lý

**1. Có thể mất dấu lịch sử thiếu sau khi gỡ rồi cài lại.** Chạy `python3 -IBu blood/ops_ux/qa32cf/verify.py after_loss` trên máy lab. Dự án Blood mới và dự án nâng cấp từ main đều có một sự kiện và một tài liệu được duyệt. Trên bản sao riêng tại đúng đường dẫn, bỏ sổ, chỉ mục và biên nhận nguồn, giữ tài liệu và cơ sở dữ liệu. Status, verify và install lần lượt trả 2, 1, 2, đúng như mong đợi. **Người dùng phải dừng tại đây**, giữ các bản sao và đối chiếu bản kê độc lập.

Để kiểm tra khả năng phát hiện sai sót, chỉ trên hai bản sao giả đã cố ý đi ngược cảnh báo. Gỡ trả 0 `uninstalled`. Plan và install mới thành công. Status trả 0 `ready`, verify trả 0 `pass`. CLI chỉ còn 1 tài liệu nhúng, SQL theo đúng workspace vẫn ghi nhận 2 tài liệu, 2 đoạn đã có vector và 0 chờ. Sổ vẫn thiếu. TTY khớp pipe. Hai bản gốc riêng vẫn có đầy đủ 2 bản ghi. Đây là **2/2 ca bất lợi tái hiện được**, tách riêng khỏi đường phục hồi được hỗ trợ. Không có biểu hiện bộ gỡ tự xóa sổ.

Bộ `partial` kiểm tra thêm bảy bản sao main thiếu lần lượt biên nhận, chỉ mục, chứng thực, bản dự phòng, sổ, cặp chỉ mục và biên nhận, hoặc cả ba thành phần. Status từ chối 2 và verify lỗi 1 trong cả bảy. Uninstall vẫn gỡ các tệp quản lý và trả 0 trong cả bảy. Với bốn trường hợp thiếu riêng biên nhận, chỉ mục, chứng thực hoặc bản dự phòng, kế hoạch cài lại đã bị từ chối. Trường hợp mất cả ba thành phần được kiểm tra tiếp trong `after_loss`. Nên từ chối gỡ khi đã phát hiện bản phục hồi thiếu, hoặc giữ dấu hiệu cần phục hồi độc lập qua lần gỡ. Không dùng gỡ rồi cài lại để khôi phục lịch sử.

**2. Thiếu manifest nhưng vẫn còn wrapper.** Chạy `python3 -IBu blood/ops_ux/qa32cf/verify.py missing`. Tạo cài đặt thật trên fixture với `--with-omp-rules`, verify đạt, bỏ riêng manifest trên bản sao rồi gọi verify và uninstall. Blood, main và v9 đều trả verify 1 nhưng uninstall 0 `not_installed`, danh sách removed và kept đều trống. Vẫn còn **7 wrapper, 6 liên kết quy tắc và liên kết toolkit**. Cây dự án không thay đổi. Bộ `fresh` cũng tái hiện khi thiếu cả config. Status Blood báo 1 `attention`. Dự án thật sự chưa cài và dự án đã gỡ xong trả `not_installed` đúng. Nên báo xung đột và hướng dẫn đối chiếu sao lưu khi còn các tệp quản lý nhận diện được mà mất manifest. Giữ nguyên tệp thiếu bằng chứng sở hữu.

## Kết quả gốc và đối chứng mới

| Bộ kiểm tra | Đạt | Lỗi | Bị chặn | Bằng chứng |
|---|---:|---:|---:|---|
| protocol | 133 | 0 | 0 | 132 lệnh đóng stdin và 1 terminal. So sánh JSON, mã thoát, tiếng Việt, thông báo im lặng và tình trạng cục bộ khác máy chủ |
| queue | 57 | 0 | 0 | 56 lệnh và 1 terminal. NanoBrain thật, kiểm tra get và vsearch |
| negative | 2 | 0 | 0 | Tắt hàng đợi, plan và install trả 3 |
| guide | 49 | 0 | 0 | Trợ giúp, cài mới bị ngắt, khôi phục, nâng cấp riêng, thay nhầm checkout và phục hồi đúng đường dẫn |
| busy | 19 | 0 | 0 | 18 lệnh và 1 terminal. Sau ghi, kế hoạch rollback trả 2 project busy rồi thành công sau khi công việc nền xong |

[Đợt 9d712b80](../qa9d71/EVIDENCE-9d712b80.md) có 3 lần không khớp trên 260. Dùng nguyên [đầu vào cũ](../communication.py) với một dòng `{"kind":"document","topic":"storage","fact":"requirements","approved":true}`. Câu “How should storage work” khớp ở lần gọi 16 và 36 của dịch vụ giả, lần 9 của hàng đợi thật. Không thay câu hỏi và không cần thêm điều kiện dịch vụ.

Bộ `topics` lặp lại bảy câu công khai. “Storage requirements” cũng đã khớp. Bộ `variants` có 10/10 kỳ vọng đạt, thêm hai quan sát không chấm điểm. Câu có dấu hỏi và “What are the storage requirements?” trả đúng tài liệu. Câu hỏi về làm vườn, lập lịch hoặc phục hồi dự án không trả tài liệu. “Storage policy” và “How should storage quotas work” không khớp. Cùng một nguồn có kiểu và một vector máy chủ đã xác nhận. Kết quả này không đại diện cho F1@5 của tập độc lập.

| 58 tình huống gốc | Đạt | Lỗi | Bị chặn | Quan sát |
|---|---:|---:|---:|---|
| restore | 14 | 0 | 0 | 65 quan sát CLI. Khôi phục PostgreSQL thật, kiểm tra sau khởi động lại và khi ngoại tuyến |
| bare | 9 | 0 | 0 | Một khôi phục nguội toàn bộ cùng 8 tổ hợp mất dữ liệu |
| upgraded-original | 1 | 1 | 0 | Từ chối mất cả ba thành phần. Bản lưu mới thêm removed-manifest |
| origins | 7 | 0 | 0 | Main, v9, main rỗng qua hai đường gỡ, rồi v9 đọc lịch sử main nhưng giữ quy tắc ghi v9 |
| faults | 13 | 0 | 0 | Hai đối chứng hợp lệ, 11 trường hợp thiếu, sai hoặc tráo chứng cứ |
| controls | 4 | 0 | 0 | Blood mới rỗng, cùng tiêu đề, đứt dòng cuối, Blood tự tách dòng đúng |
| boundaries-original | 4 | 1 | 0 | Gỡ tiếp trên bản sao main sau khi inode journal thay đổi bị từ chối an toàn |
| newline-original | 3 | 1 | 0 | Trình ghi Python main cũ ghép hai dòng khi thiếu LF |

### Hai vấn đề từng thấy trên 3098341a

- **Gián đoạn ở manifest cuối.** Trên chính dự án được nâng cấp, chặn chuyển manifest vào journal, rồi thử riêng lỗi đổi tên journal sau khi chuyển. Cả hai trường hợp lỗi ban đầu và status đều trả 2 với “unfinished removal”, giữ bản sao, dừng ghi, xử lý nguyên nhân rồi xác nhận lại ý định. Đúng checkout gỡ tiếp thành công, checkout khác bị từ chối. Năm tình huống mâu thuẫn ở journal đều bị từ chối. Bộ `upgraded` xác minh toàn bộ snapshot cũ cùng đúng một mục thêm là `removed-manifest` khớp nội dung, chủ, nhóm và quyền của manifest trước gỡ. Giữ nguyên kết quả so sánh cũ. Bộ `copied` xác nhận bản sao main thay inode không đủ bằng chứng, còn bản gốc tiếp tục được. Khi chưa tạo journal và không thay tệp quản lý, cả main và v9 vẫn verify đạt. Nếu thiếu config hay manifest khi còn snapshot, không được suy đoán rằng đang gỡ.
- **Rollback với sổ thiếu LF.** Bộ `newline` đạt 4/4 tổ hợp terminal và pipe. Plan và rollback đều trả 0 và giữ nguyên từng byte. Chỉ khi về main với dòng cuối thiếu LF và stderr là terminal, cả hai lệnh cảnh báo dừng ghi và đối chiếu bản sao. Khi stderr qua pipe không có cảnh báo và JSON giữ nguyên. Python verify vẫn trả 0. Trên bản sao thử riêng, append bằng main cũ trả 0 nhưng nối `}{` thành JSONL sai. Main có LF và v9 cả hai trường hợp tạo hai dòng hợp lệ. Trước khi cho main ghi lại, script phải kiểm tra độc lập tệp thường không rỗng bằng `tail -c 1 "$P/.conductor-orca/state/orca-ledger.jsonl" | od -An -tx1`. Chỉ chấp nhận `0a`. Fixture thiếu LF trả `7d`. Khi không chắc chắn, dừng ghi và đối chiếu với chủ dự án. Không tự sửa sổ hoặc ghi thử.

### Gỡ trên dự án mới và phục hồi ghi chú main

- `fresh` đạt 13/15 kiểm tra bổ sung. Hai lỗi là mất manifest khi còn wrapper, có hoặc không còn config. Chặn công bố journal trước khi gỡ giữ nguyên cài đặt. Ở ba điểm chặn gồm wrapper, xóa manifest và xóa journal cuối cùng, lỗi ban đầu và status đều chỉ cách gỡ tiếp đúng checkout. Cả ba gỡ tiếp và cài lại thành công, giữ sổ, quyền tệp riêng, chỉ mục và biên nhận. Trong chín biến thể journal bị sao chép, cắt hoặc bỏ, tám trường hợp trả 2. Khi tệp quản lý và manifest đều đã mất ở bước cuối, bỏ nốt journal khiến status trả 1 và uninstall trả `not_installed`. Không báo đã thực hiện thao tác gỡ mới.
- `publication` đạt 3/3. Chặn lần chuyển biên nhận rỗng đầu tiên ở main có ghi chú và main chưa có dữ liệu. Lỗi 2, chỉ có service và `.initial-main` trong chỉ mục, chưa có snapshot và SQL chưa có hàng. Plan và install rollback đều từ chối 2 do chưa có bản dự phòng. Verify Python gốc đạt. Khi làm hỏng bằng chứng đang chờ trên bản sao, cả hai lệnh nâng cấp bị từ chối. Giữ nguyên tệp chờ trên bản gốc, khắc phục lỗi quyền rồi dùng lại đúng checkout và lệnh nâng cấp đã thành công. Thông báo lỗi đầu chỉ nêu quyền tệp. Khi có ghi chú, status còn hướng dẫn kiểm tra hàng đợi dù SQL chưa có hàng. Nên chỉ đích danh việc tiếp tục nâng cấp với bản main gốc như tài liệu.
- Trường hợp thứ ba chặn công bố chứng thực sau checkpoint đầu tiên. Đã có snapshot và biên nhận xác nhận 0 sự kiện, dù SQL có 1 tài liệu và 1 vector. Status từ chối 2 và yêu cầu tiếp tục xác nhận nguồn. Rollback về main thành công. Trong cả ba trường hợp, sau rollback, verify và gỡ Python rồi cài Blood ở đường dẫn khác, ghi chú có `event_type=note` và run ID ngắn được giữ hoặc được ghi lần đầu trên dự án trống. Truy xuất “garden plants” khớp. Ghi chú thứ hai làm biên nhận tiến lên và cả hai bản ghi đều được xác nhận trong SQL.

## Thực hành theo hướng dẫn đóng gói

Trợ giúp terminal dẫn tới `--help-management` và tài liệu, qua pipe giữ nguyên v9. Dùng hai checkout độc lập, đầu vào chỉ đọc, PostgreSQL 16 riêng và NanoBrain v2026.12.1504 có hàng đợi, provider cùng bản. Chỉ dùng fixture được phép. Sau chuẩn bị, cài mới cần plan, install đã được duyệt và verify. Nâng cấp cần thêm verify bản cũ trước khi plan và install với `--upgrade-from`. Không cập nhật đè checkout Python. Khi dự án bận sau ghi, chỉ thử lại kế hoạch đọc sau khi tác vụ nền xong. Dùng `plan --status`, `plan --recall` và verify cho cùng target, đọc cả recall_status. Không dùng truy xuất để phê duyệt thao tác. Khi rollback, cần plan, install với `--rollback-to`, verify Python và kiểm tra LF. Chỉ gỡ Python từ checkout gốc sau khi rollback hoàn tất. Mã 5 khi cài mới cần gỡ đến mã 0, plan, install và verify lại nếu đúng lỗi pending đã xác nhận. Mã 4 cần giữ các xung đột, không xóa thư mục chia sẻ.

Đã chạy nguyên hai khối lệnh sao lưu và phục hồi nguội trong hướng dẫn sau khi dừng đúng dịch vụ thử. Phục hồi project, profile, PostgreSQL, checkout, quyền, chủ và liên kết tại đường dẫn trống. Kiểm tra mtree, SHA và Git. TTY, CLI và SQL cùng xác nhận 9 tài liệu trước và sau phục hồi, 10 sau ghi mới. Khi có trên tám bản ghi, truy xuất chỉ kiểm tra mục được chọn và giữ các tổng chưa kiểm tra ở null. Mất riêng sổ, chỉ mục, biên nhận, chứng thực, từng cặp hoặc cả ba thành phần cho mã 2/2/1/2/2 tương ứng status, recall, verify, plan, install. Không có ready sai trong đường kiểm tra này.

Khôi phục logic dùng ba bản pg_dump và pg_restore vào cụm riêng mới. Bản quá cũ hoặc thiếu hàng bị từ chối. Bản khớp cho 2 tài liệu, sau ghi và khởi động lại có 3, dự án thứ hai giữ 1. Đã kiểm tra get, vsearch, chống trùng và rollback ngoại tuyến. Khi mất đối chứng độc lập hoặc tất cả thành phần cùng lùi về bản cũ, ứng dụng không thể tự chứng minh đầy đủ lịch sử.

## Định danh và tái lập

MiniMac, 01/01/2027. Thư mục gốc chỉ đọc `/private/tmp/cb-backfill.JKvgQiGj/frozen`. Xác minh 321/321 mục gồm 320 tệp đóng gói và archive trước khi chạy. Bản giải nén riêng bằng `tar -xpf` giữ quyền tệp. Kiểm tra lại 299 tệp thường và 26 hard link, gồm cả 5 tệp Git nằm trong archive. Commit `32cf07a131a00e4d087d0f2dce284fbbb2ef9821`, tree `7507aef50f734c1d3c548a0404d295cb0e07b467`, parent `1204f1a8867b04873090257f215105e8b8a716fb`. Đã kiểm tra tổ tiên main `844e5a0427026e605097df9c1ef7f3b1f6049fee`.

| Đầu vào | SHA-256 |
|---|---|
| toolkit.tar | f2b0a5b4e136ace71c6bc6878848e73f58f4a75d8ab137c5d4adfc7db5a819ea |
| SHA256SUMS | f38babbb6f5ad3abd372248b9e35a45a1c4a3d5f6dc8ec6f2a45db3ca766f4fb |
| blood-release.json | be6036e3dc05802281a60ce799db7b1eb06b228bafe0c25dc57dd583f575554b |
| native-bin/conductor-install và libexec/conductor-memory | 014501c776ffd0e1b8e7fc6092642965309928c83ad01d2ae184e48ec1ec9e3c |
| bin/conductor-install | 1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9 |
| docs/blood-upgrade.md | e8e4bc2a31c7cd175e9dc7205f7466e98380f22c4810acd5d6a0366d2b9555ba |
| ops_status.blood | 9d3cd3954c547440c2917babafde010c5d4b2a5165c583ee0c43a0fbb4f0f8ac |
| nano-brain | 40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae |
| postgres | f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d |
| psql | 95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7 |

[Nhật ký từng bộ và SHA-256 các phụ thuộc](raw-32cf07a1.json) · `de050a5ec270189b940dffe97f1d1f5855c3c4732a0dd39e155fd8d327f4fa0b`. Gồm 27 lần chạy, kể cả bước xác nhận lại check có nhãn preflight-final. Đã dọn cả 28 gốc dịch vụ tạm. Giữ nguyên các báo cáo và assertion trước. Từ thư mục gốc kho chạy từng bộ, tiếp tục cả khi có mã lỗi.

```sh
for suite in protocol queue negative guide busy restore bare upgraded-original upgraded \
    origins faults controls boundaries-original boundaries copied newline-original newline \
    topics variants fresh publication missing partial after_loss check
do
  python3 -IBu blood/ops_ux/qa32cf/verify.py "$suite"
  echo "$suite exit $?"
done
python3 -IBu blood/ops_ux/comparison/test_score.py
```

Các bộ upgraded-original, boundaries-original, newline-original, fresh, missing và after_loss trả 1. Bộ partial chỉ ghi nhận hành vi, trả 0 khi bảo toàn nguồn còn lại, không xác nhận gỡ được phép trong trạng thái lỗi. Chỉ thử trên dữ liệu giả tiếng Anh. Kiểm tra thông báo tiếng Việt dùng chuỗi tĩnh. Không chạy dịch máy, thử bộ câu hỏi dành riêng, sử dụng tài khoản thật hoặc điều phối thật. Cụm riêng dùng binary chỉ đọc từ `/private/tmp/cbnb.Dm4ClOLZ`, sandbox và HOME riêng. Chỉ tái sử dụng cổng khi phục hồi sau khi dừng dịch vụ trước.

## Đầu vào còn thiếu cho báo cáo tiếng Việt ba cấu hình

**Chưa đo thời gian và chưa có điểm sao cho 32cf07a1.** Bộ kiểm tra không đo thời gian đạt cả ba cấu hình, mỗi cấu hình có 5 bước thiết lập và 11 tác vụ chung. Đã xác nhận status, recall, 7 bước chuyển đổi ở mỗi bản cũ, gỡ Python và 5 kiểm tra bộ chấm điểm. Dùng Python v9 `39f3e3b432c0abaca352bc638798f39101717fdb`, Blood không bộ nhớ chỉ làm đối chứng `81028f77a4a8880a4b66e4c57e56cc83b4ee3b88b11e01c412e28c885c28c84f`, và ứng viên này bắt buộc NanoBrain. Dùng cùng policy, OMP v9 và bản ghi “Task outcome” `fab165505eed38ac7dedb28dd863459dd0ae792ca2e50b3093bdcfba107c2189`. [Số đo trước](../comparison/BAO-CAO.md) chỉ làm lịch sử, không chuyển điểm hoặc số đo bộ nhớ tùy chọn sang gói mới.

Khi có yêu cầu đo riêng trên máy trống với đúng pin và binary đã giữ lại, từ gốc kho chạy một lệnh.

```sh
python3 -IBu blood/ops_ux/qa32cf/verify.py dedicated
```

Lệnh kiểm tra pin, ghi mới `blood/ops_ux/comparison/final-32cf07a1.json` rồi gọi bộ chấm. Cần macOS arm64 có mô hình Apple cục bộ và sandbox-exec, Python 3.12 với PyYAML, Git hỗ trợ clone --revision, hai đối tượng Git cũ, bộ đối chứng và các phụ thuộc đúng hash. Dự trù 1 GiB đĩa, 2 GiB RAM trống, hai cổng loopback và một cổng thử timeout. Xoay thứ tự ba nhánh, bỏ 3 lần đầu, giữ 31 mẫu hoặc 201 trên mỗi đường pick. Nếu hoàn tất có 3.314 quan sát. Cần lưu mẫu thô, chi phí đĩa, CPU, bộ nhớ và tách chi phí chuẩn bị, dịch vụ, phục hồi khỏi vận hành thường ngày.

[Quy tắc cố định](../comparison/protocol.json) cho mỗi tiêu chí 20%. Bảng ghi ngưỡng 5, 4, 3, 2 sao. Nếu có đủ mẫu nhưng không đạt ngưỡng nào thì 1 sao. Thiếu dữ liệu để trống, không tính trung bình trước khi đủ cả năm. Bằng chứng tổng hợp độc lập cần gắn với SHA-256 của binary và tệp đo. Điểm lab không phải quyết định phát hành.

| Tiêu chí | Ngưỡng | Cần bổ sung đúng phiên bản |
|---|---|---|
| Tương thích | ≥100%, 99%, 95%, 90% | Mẫu không trùng cho bộ cố định, 24 lệnh, 7 tuyến, giao tiếp, quản lý, nâng cấp và rollback |
| Độ trễ | ≤0,80, 1,00, 1,10, 1,25 | Tỷ lệ lớn nhất của p50 hoặc p95 hạng gần nhất so với v9 theo từng cặp tác vụ và xác nhận đủ các đường gọi |
| Truy xuất | ≥0,95, 0,85, 0,70, 0,50 | F1@5 trung bình độc lập, số truy vấn và số đúng top-1. Chỉ nhận số liệu tổng hợp |
| Phục hồi | ≥100%, 95%, 85%, 70% | Mẫu số đầy đủ của ngắt ghi, ngoại tuyến, timeout, phát lại, trùng lặp và đánh giá các hạn chế trong báo cáo |
| Cách ly | ≥100%, 99%, 95%, 90% | Mẫu số cho đọc, ghi, dữ liệu cấm gửi và kết luận độc lập về vi phạm. Rò rỉ hoặc thao tác trái phép buộc 1 sao và chặn nghiệm thu |
