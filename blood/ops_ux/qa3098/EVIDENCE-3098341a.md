# Kiểm tra cài đặt và phục hồi trên MiniMac, 01/01/2027

**56 tình huống đạt, 2 chưa đạt, 0 bị chặn.** Có rủi ro hỏng sổ JSONL khi trở lại Python main. Nên tạm dừng việc chuyển người dùng về bản này nếu dòng cuối thiếu ký tự xuống dòng. Các kiểm tra bên dưới dùng dữ liệu giả, chưa chứng minh khả năng chạy trên tài khoản thật. Không đo hiệu năng, không đọc bộ câu hỏi dành riêng và chưa chấm sao.

## Hai điểm cần xử lý

1. **Python main nối hai bản ghi thành một dòng nhưng trả mã 0.** Chạy `python3 -IBu blood/ops_ux/qa3098/verify.py newline`. Tạo một dự án mới bằng đúng bản main, ghi một dòng bằng wrapper, bỏ duy nhất byte LF cuối trên bản thử. Dòng vẫn là một đối tượng JSON hợp lệ. Nâng cấp bằng `--upgrade-from`, kiểm tra một bản ghi đã được máy chủ xác nhận, sau đó chạy `plan` và `install` với `--rollback-to` rồi `verify` bằng Python cũ. Cả ba lệnh cuối đều trả 0, không có cảnh báo và nội dung sổ vẫn nguyên vẹn. Trên bản sao riêng ở đúng đường dẫn, lần ghi kế tiếp bằng `.conductor-orca/bin/ledger-append` của main trả 0 nhưng tạo `}{` giữa hai đối tượng. Không thể đọc lại thành hai dòng JSON. Lặp lại với hai tiêu đề khác nhau cũng gặp lỗi. Main có LF và v9 có hoặc không có LF đều tạo đúng hai dòng. Khi vẫn dùng Blood, thao tác ghi tự tách dòng đúng. Bộ cài từ chối dòng bị cắt mất dấu đóng JSON.

   **Tác động và đề xuất.** Lỗi xuất hiện ở thao tác ghi của Python main sau khi bàn giao. Trước khi đổi wrapper, cả kế hoạch và lệnh rollback về main nên kiểm tra ranh giới dòng dưới khóa, từ chối trường hợp không an toàn và hướng dẫn giữ nguyên các bản sao, dừng ghi, đối chiếu bản sao lưu, nhờ chủ dự án xác nhận quy trình xử lý. Không tự sửa sổ hoặc ghi thêm sự kiện giả. Không áp dụng nhầm giới hạn này cho v9.

2. **Thiếu hướng dẫn khi lỗi xảy ra ở bước xóa manifest cuối cùng.** Chạy `python3 -IBu blood/ops_ux/qa3098/verify.py boundaries`. Trên bản sao dự án đã nâng cấp từ main, sandbox chỉ chặn thao tác unlink của `.conductor-orca/manifest.json`. Khi đó `.blood-removing` đã được chuyển thành một thư mục `.blood-retired-*`. Lệnh gỡ trả 2, yêu cầu giữ lại bản sao và trao đổi với chủ dự án. `plan --status` trả 1 `attention` và nói về một lần cài mới bị gián đoạn. Không có thông báo sẵn sàng sai. Theo hướng dẫn đi kèm, người dùng phải dừng để xác minh thủ công vì chưa nhận được xác nhận đang gỡ. Trên bản sao phòng thử nghiệm khác, bỏ lỗi quyền rồi gọi lại `uninstall` bằng đúng checkout trả 0 và giữ nguyên state. Đây chỉ là bằng chứng về khả năng hoàn tất. Nên duy trì bằng chứng đang gỡ đến sau khi xóa manifest hoặc ghi rõ trường hợp muộn này trong hướng dẫn kiểm tra thủ công. Không khuyên thử lại khi chưa xác nhận được ý định gỡ.

## Phạm vi và số lượng

Mỗi dòng đếm kịch bản chức năng, kể cả trường hợp phải từ chối. Không cộng số lần gọi CLI, vòng chờ hoặc lần chạy xác nhận lại vào tổng.

| Bộ chạy | Đạt | Lỗi | Kết quả |
|---|---:|---:|---|
| restore | 14 | 0 | Cùng [14 kịch bản gốc](../RESTORE-4363bb3d.md), 65 quan sát CLI. Dùng pg_dump và pg_restore thật. Phiên bản tài liệu cũ hoặc thiếu bản ghi bị từ chối. Khôi phục đúng được 2 bản ghi, sau khi ghi và khởi động lại là 3. Dự án khác vẫn chỉ có 1. Kiểm tra truy xuất bằng CLI, get và vsearch. |
| bare | 9 | 0 | Chạy nguyên hai đoạn shell của hướng dẫn đóng gói. Sao lưu nguội và khôi phục cả dự án, dữ liệu PostgreSQL, cấu hình và công cụ tại đường dẫn cũ, so sánh mtree và quyền. SQL và trạng thái cùng xác nhận 9 rồi 10 sau khi ghi. Tám bản sao bị mất riêng lẻ hoặc kết hợp sổ, chỉ mục, biên nhận, chứng thực đều cho mã 2/2/1/2/2 với status, recall, verify, plan và install. |
| upgraded | 2 | 0 | Mất đồng thời sổ, chỉ mục và biên nhận sau nâng cấp v9 bị từ chối, kể cả qua upgrade. Thử ngắt gỡ rồi hoàn tất và kiểm tra bản lưu. |
| origins | 7 | 0 | Main, v9 và main thật chưa từng có state, mỗi loại thử hai đường gỡ. Thêm một lần chuyển từ lịch sử main sang v9, đọc được dữ liệu cũ nhưng từ chối ghi theo schema mở. |
| faults | 13 | 0 | Biên nhận tiến lên sau ghi và được tái lập từ thế hệ trước khi sổ còn đủ. 11 trường hợp sao chép hoặc sai bằng chứng cho mã 2/1/2/2 với status, verify, plan và install. TTY khớp pipe. Không đổi cây dự án hay số đếm SQL. |
| controls | 4 | 0 | Dự án Blood hoàn toàn mới gỡ rồi cài lại, hai sự kiện cùng tiêu đề, từ chối dòng cuối hỏng, ghi bằng Blood khi thiếu LF. |
| newline | 3 | 1 | Ma trận main và v9, mỗi bản có và không có LF. |
| boundaries | 4 | 1 | Thiếu config hoặc manifest khi còn snapshot, lỗi ở bước lưu bản rollback rồi tiếp tục, thử gỡ lại trên bản sao, và hạn chế hướng dẫn ở bước cuối. |

Ngoài tổng này, `queue` đạt 56 lệnh đóng stdin và 1 kiểm tra terminal, `check` đạt 3 × (5 bước thiết lập + 11 tác vụ chung), status và recall riêng cho Blood, 7 bước chuyển đổi cho mỗi bản cũ và gỡ bằng Python. Năm kiểm tra bộ chấm điểm đều đạt. Đây là kiểm tra tập trung theo thay đổi, chưa chạy lại toàn bộ 260 kiểm tra của các đợt trước.

**Thao tác đã xác nhận.** Sau khi chuẩn bị dịch vụ riêng, cài mới cần plan, install sau phê duyệt và verify. Nâng cấp tại hai checkout tách biệt cần thêm verify cũ trước plan. Khi chặn xóa `bin/pick`, lỗi đầu tiên và status cùng yêu cầu dừng ghi, giữ bản sao, xử lý nguyên nhân và dùng lại đúng checkout cùng target. Checkout khác không thể tiếp tục. Sau xác nhận của chủ dự án, gỡ tiếp bằng checkout gốc thành công. Đường còn lại cần plan rollback, install rollback, verify Python, rồi uninstall Python. Lặp lại rollback trên kho lưu hợp lệ trả unchanged. Cài lại tại đường dẫn Blood khác bằng cùng cấu hình, dự án và dịch vụ, kiểm tra status và verify. Dòng đầu tiên của lịch sử main trống vẫn được nhận. Máy chủ xác nhận các bản ghi mới sau khi biên nhận thay đổi.

**Giới hạn của bằng chứng.** 11 biến thể trong faults gồm sao chép nguồn gốc kèm kho lưu, tráo kho lưu, sao chép biên nhận cùng chứng thực, tráo chỉ mục, thiếu nguồn gốc, thiếu kho lưu, sai dấu niêm phong, sai chứng thực cũ hoặc mới, sổ cũ, sổ và biên nhận cùng cũ nhưng còn chỉ mục mới. Khi mọi thành phần cùng quay về một mốc cũ, vẫn cần bản kê độc lập để phát hiện dữ liệu mới bị mất. Lần thử origins đầu tiên dùng hai tiêu đề giống nhau và giả định sai về số vector vật lý. Đối chứng riêng đo được 2 tài liệu, 2 đoạn, 0 chờ, 2 liên kết, 1 vector vật lý. Chạy lại với tiêu đề khác nhau cho 2 vector và giữ nguyên kiểm tra SQL ban đầu. Nhật ký giữ cả hai lần.

## Tái lập

Chạy từ thư mục gốc dự án trên máy lab với bộ phụ thuộc đã ghim. Từng lệnh chạy trong thư mục riêng, dùng HOME và cơ sở dữ liệu giả mới, cổng loopback riêng, không gọi dịch vụ bên ngoài. Khi khôi phục, cổng đã ghi trong dự án chỉ được dùng lại sau khi dịch vụ trước dừng. Các lệnh newline và boundaries dự kiến trả 1 trên đúng bản này.

```sh
for suite in upgraded bare restore queue origins faults controls newline boundaries check
do
  python3 -IBu blood/ops_ux/qa3098/verify.py "$suite"
  echo "$suite exit $?"
done
python3 -IBu blood/ops_ux/comparison/test_score.py
```

[Nhật ký và danh sách SHA-256](raw-3098341a.json) có SHA-256 `094c8de17825a052f7fc2df81dacc74f822dfcb9bdb85af03d2c8783dfa64f7b`. Các khóa origins2, newline2 và check2 là lần chạy sau cùng. Tất cả 16 gốc dịch vụ tạm đã được dọn. Các kết quả cũ nằm riêng. Không ghi nội dung sổ hoặc dữ liệu máy thật vào báo cáo.

- Gói gốc chỉ đọc `/private/tmp/cbuninstall.SgDvDvmf/frozen`. Xác minh 312/312 mục, gồm tệp tar và 311 mục trong toolkit, kiểm tra lại sau khi giải nén riêng.
- Commit `3098341a59d2b6a2170088ad27839026aba8deac`, tree `2133add669a9f1e54aa43879b2722523a1aa98ec`, parent `8e93b16ec3e8738db0c1bc6f26a0081738dfcb43`. Đã kiểm tra quan hệ tổ tiên với main `844e5a0427026e605097df9c1ef7f3b1f6049fee`.
- toolkit.tar `f31f9a90d3adcfb2e8f15a79aecd9422094cd0e04b459df5b51969b869e31f4c`, SHA256SUMS `948c1cdf76647764791af745f781a6850a997a48d1812021c5a030f4568707ca`.
- blood-release.json `deef1994f09ceac9c8183588006aa2e23688d8f91d4552b8f3341d2c17065b08`. Native installer và libexec/conductor-memory `6d792a5b10b8d22dba3d781f64bf246581902037e2f18ac2a18fa2160b4abe67`.
- bin/conductor-install `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9`. docs/blood-upgrade.md `0140d8f060f0aadc1131bf24d281a54b87306ff712c42f86446aa9dcff06de4f`.
- NanoBrain `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae`, PostgreSQL `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d`, psql `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` tại `/private/tmp/cbnb.Dm4ClOLZ`. Các công cụ phụ và bộ chạy có trong nhật ký.

## Đợt đo riêng sau này

Khi có máy rảnh và đúng gói trên, chạy duy nhất lệnh sau. Chưa thực hiện trong đợt này.

```sh
python3 -IBu blood/ops_ux/qa3098/verify.py dedicated
```

Lệnh kiểm tra pin, ghi mới `blood/ops_ux/comparison/final-3098341a.json` và chạy bộ chấm. Dùng macOS arm64 có mô hình Apple cục bộ và sandbox-exec, Python 3.12 với PyYAML, Git hỗ trợ clone --revision, hai bản Git cũ và binary đối chứng đã giữ lại. Dự trù 1 GiB đĩa, 2 GiB RAM trống, hai cổng loopback và một cổng thử timeout. Các con số tài nguyên là dự trù. Nếu thay commit cần ghim lại và kiểm tra đầu vào trước khi đo.

Ba nhánh gồm Python v9 `39f3e3b432c0abaca352bc638798f39101717fdb`, Blood tắt bộ nhớ chỉ để đối chứng `81028f77a4a8880a4b66e4c57e56cc83b4ee3b88b11e01c412e28c885c28c84f` và gói bắt buộc NanoBrain ở trên. Dùng chung policy và OMP v9, cùng bản ghi có tiêu đề `fab165505eed38ac7dedb28dd863459dd0ae792ca2e50b3093bdcfba107c2189`. Đầu vào tự kiểm tra bên trong gói có khác biệt phiên bản mô hình. Không gộp số đo [lịch sử](../comparison/BAO-CAO.md). Tách thời gian thiết lập và dịch vụ khỏi tác vụ ổn định. Đổi thứ tự nhánh, bỏ 3 lần đầu, giữ 31 mẫu hoặc 201 cho hai đường pick. Nếu hoàn tất sẽ có 3.314 quan sát. Đợt này có 0 mẫu thời gian.

Theo [quy tắc cố định](../comparison/protocol.json), năm tiêu chí cùng trọng số 20%. Các ngưỡng tương ứng 5, 4, 3, 2 sao, còn lại 1 sao. Thiếu bằng chứng để trống và không tính trung bình khi chưa đủ cả năm.

| Tiêu chí | Ngưỡng | Bằng chứng còn thiếu cho đúng pin |
|---|---|---|
| Tương thích | ≥100%, 99%, 95%, 90% | Kết quả độc lập toàn bộ bộ mẫu, 24 lệnh, 7 đường gọi, nâng cấp, rollback, quản lý và giao tiếp |
| Độ trễ | ≤0,80, 1,00, 1,10, 1,25 | Tỷ lệ lớn nhất giữa p50 hoặc p95 theo thứ hạng gần nhất và v9 của từng cặp tác vụ, xác nhận đủ đường gọi |
| Truy xuất | ≥0,95, 0,85, 0,70, 0,50 | F1@5 trung bình cùng tử và mẫu số top-1 từ đánh giá độc lập |
| Phục hồi | ≥100%, 95%, 85%, 70% | Đủ mẫu ngắt, mất dịch vụ, timeout, phát lại, trùng lặp và xác nhận hai lỗi trên |
| Cách ly | ≥100%, 99%, 95%, 90% | Mẫu số cho đọc, ghi, dữ liệu gửi và kết luận độc lập về vi phạm. Rò rỉ hay hành động trái phép buộc 1 sao và chặn nghiệm thu |

Điểm phòng thử nghiệm vẫn cần gắn bằng chứng với hash của đúng tệp kết quả và binary. Không thể suy ra quyết định phát hành từ các phép thử này.
