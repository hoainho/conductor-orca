# Kết quả kiểm tra vận hành trên MiniMac · 9d712b80

**257/260 lượt kiểm tra vận hành đạt, 3 lỗi, 0 bị chặn.** Ba lỗi cùng liên quan đến một câu hỏi đã từng tìm được tài liệu. **14/14 kịch bản phục hồi đạt**, bao gồm khôi phục PostgreSQL thật. Hai điểm ngắt ở cuối quá trình gỡ đều có hướng dẫn chính xác và tiếp tục được trên chính dự án đang gỡ. Nếu dòng cuối thiếu LF, Python main vẫn có thể làm hỏng JSONL sau rollback. Cảnh báo mới chỉ hiện khi stderr là terminal.

## Kết quả theo đúng mẫu ban đầu

| Nhóm | Đạt | Lỗi | Chặn | Cách đếm |
|---|---:|---:|---:|---|
| Giao thức với dịch vụ giả | 131 | 2 | 0 | 132 lần gọi đóng stdin và 1 lần kiểm tra terminal |
| Hàng đợi thật | 56 | 1 | 0 | 56 lần gọi đóng stdin và 1 lần kiểm tra terminal |
| NanoBrain tắt hàng đợi | 2 | 0 | 0 | Từ chối plan và install, mã 3 |
| Hướng dẫn | 49 | 0 | 0 | Khám phá trợ giúp, cài mới, phục hồi và nâng cấp từ hai bản cũ |
| Trợ giúp và dự án đang bận | 19 | 0 | 0 | 18 lần gọi và 1 lần kiểm tra terminal |

Giữ nguyên tiêu chí cũ, kể cả yêu cầu trả về tài liệu. Lần chạy nguyên bản dừng ở lỗi đầu tiên của mỗi bộ. Hai lần chạy có hậu tố `-continue` vẫn gọi đúng câu hỏi gốc, đánh dấu lỗi khi `nearest=null` rồi gọi thêm một câu đối chứng để tiếp tục các kiểm tra còn lại. Mỗi lần phát hiện lỗi vẫn dẫn đến mã thoát 1 của bộ thử. Nhật ký lệnh có thêm 2 lần gọi ở dịch vụ giả và 1 lần ở dịch vụ thật. Không tính ba lần đối chứng vào 260, không cộng dồn các lần thử lại. Các dòng PASS của bộ chạy cũ đếm số lệnh đã chạy hết, phải đọc cùng dòng FAIL original recall và mã thoát cuối.

### Truy vấn công khai bị mất kết quả

Nguồn đầu vào là [communication.py](../communication.py), dòng 20–21, SHA-256 `1a5f342e91689466e668f15f334752b980f2700691ce036b51cfea03b628b466`. Trong dự án thử đã cài đặt, chỉ cần một dòng trong `.conductor-orca/state/documents.jsonl`.

```json
{"kind":"document","topic":"storage","fact":"requirements","approved":true}
```

Sau plan và install để cập nhật, cả phía dự án và máy chủ xác nhận một tài liệu. `plan --target "$P" --recall "How should storage work"` trả mã 0, verdict ready, `memory.recall_status=no_informative_match`, `nearest=null`. Kết quả lặp lại trong bộ giao thức sau khi khôi phục chứng cứ máy chủ. Trên cùng dịch vụ thật, “Storage requirements” cũng không khớp, còn “Storage”, “Document storage requirements” và “Storage hard drive capacity and filesystem usage” khớp. Giữ nguyên điều kiện cài đặt, mô hình, dữ liệu và assertion của phép so sánh gốc. Nên xem lại bước chọn danh từ trong bộ lọc truy vấn với chính tài liệu có kiểu này. Không suy ra có tài liệu phù hợp chỉ từ mã 0 và trạng thái ready. Kiểm tra `recall_status` và nguồn trước khi sử dụng.

Chạy lại tuần tự với khóa ngoài riêng, cả bảy kết quả truy vấn công khai trong topics-serial trùng hoàn toàn lần đầu. queue-serial trên dịch vụ mới cũng dừng tại lệnh thứ 9 với cùng no_informative_match. Không thay đổi bộ thử gốc hay điều kiện dịch vụ. Hai đợt này không cộng vào tổng.

### 58 kịch bản tập trung, có tính 14 trường hợp khôi phục ở trên

| Bộ chạy | Đạt theo tiêu chí cũ | Lỗi | Chặn | Quan sát |
|---|---:|---:|---:|---|
| restore | 14 | 0 | 0 | 65 quan sát CLI. Khôi phục logic, lặp, cập nhật, khởi động lại, ngoại tuyến và rollback |
| bare | 9 | 0 | 0 | Khôi phục nguội đầy đủ và 8 biến thể thiếu dữ liệu |
| upgraded-original | 1 | 1 | 0 | Từ chối mất cả ba thành phần. Kho lưu nay thêm đúng một manifest theo tài liệu mới |
| origins | 7 | 0 | 0 | Nâng cấp, gỡ, cài lại từ main, v9 và main rỗng, rồi v9 đọc lại lịch sử main |
| faults | 13 | 0 | 0 | Hai đối chứng hợp lệ và 11 trường hợp bằng chứng thiếu, cũ hoặc tráo |
| controls | 4 | 0 | 0 | Cài mới thực sự rỗng, hai sự kiện cùng tên, dòng bị cắt, ghi bằng Blood khi thiếu LF |
| newline-original | 3 | 1 | 0 | Chỉ Python main thiếu LF ghi sai |
| boundaries-original | 4 | 1 | 0 | Lỗi cuối đã có hướng dẫn. Thử tiếp tục trên **bản sao** main bị từ chối an toàn |
| **Tổng gốc** | **55** | **3** | **0** | Không cộng vào mẫu 260 |

**Giải thích ba khác biệt.** Giữ lại kết quả cũ và đối chiếu riêng với hướng dẫn hiện tại. Không đổi ba kết quả trên thành điểm đạt.

1. Sau khi gỡ, `.blood-retired-*` lưu toàn bộ nội dung cũ và thêm `removed-manifest`. Bộ `upgraded` xác nhận mục thêm duy nhất có đúng byte, chủ, nhóm và quyền của manifest đang hoạt động trước khi gỡ. Mọi mục cũ cùng state, chỉ mục và biên nhận đều giữ nguyên. Bản chạy lại thành công nằm trong `upgraded2`. Lần chuyển bộ thử đầu tiên thiếu tiền tố `bare.` cho hàm inspect, dừng ở harness và được lưu riêng.
2. Main thiếu LF vẫn làm hai đối tượng dính thành `}{` trong một dòng khi gọi wrapper Python cũ trên bản sao thử. Thao tác trả 0 dù không đọc được hai dòng JSON độc lập. Rollback giữ từng byte. Tình huống này cần biện pháp vận hành bên dưới. Main có LF và cả hai trường hợp v9 giữ hai dòng hợp lệ.
3. Thử ban đầu tạo một bản sao mới tại cùng đường dẫn để thử gỡ tiếp. Khi lỗi xảy ra ở bước chuyển manifest sau khi xuất bản `.blood-main-origin`, tên kho lưu trong chứng cứ main gắn với inode của journal ban đầu. Sau sao chép, byte, quyền và liên kết vẫn khớp nhưng inode thay đổi. `plan --status` và `uninstall` trả 2, yêu cầu dừng ghi và đối chiếu với chủ dự án. Bộ `copied` tái hiện riêng điều này. Bản gốc tiếp tục thành công sau khi khắc phục lỗi. v9 không có chứng cứ main và hoàn tất trong cả hai trường hợp thử. Tài liệu nên nhắc rằng một bản sao giữa chừng có thể cần khôi phục từ bản sao lưu trước thao tác. Không đổi tên marker bằng tay.

## Hai lỗi của 3098341a và kiểm tra bổ sung

- **Gián đoạn gỡ cài đặt.** Dùng sandbox chặn riêng thao tác chuyển `manifest.json` vào journal, rồi trên bản độc lập chặn đổi tên chính journal sau khi manifest đã chuyển. Trong cả hai trường hợp lỗi đầu, plan và status đều trả 2, có “unfinished removal”, hướng dẫn dừng ghi, giữ bản sao và dùng đúng checkout. TTY trùng pipe. Sau khi khắc phục lỗi và xác nhận chủ dự án vẫn muốn gỡ, chạy lại uninstall từ checkout gốc trả 0. Dùng checkout khác bị từ chối. Nếu chưa kịp tạo journal, chặn đổi tên `.blood-v1` trả 2, chỉ có lỗi hệ thống. Cây dự án vẫn nguyên vẹn và verify đạt. Khi thiếu config hoặc manifest của snapshot đang dùng, phần mềm không suy diễn ý định gỡ.
- **Chứng cứ mâu thuẫn.** Bộ `boundaries` từ chối cả năm trường hợp gồm chỉ còn kho đã lưu kèm manifest sống, hai manifest, tệp được tạo lại, mất cả hai manifest và nội dung bị sửa. Plan, status, install và uninstall đều trả 2, không khuyến nghị gỡ tiếp và không đổi cây dự án.
- **Rollback khi không có LF.** Bộ `newline` kiểm tra đủ bốn tổ hợp main/v9 và có/không có LF. Plan và install rollback đều trả 0. Chỉ khi về main thiếu LF và stderr là terminal, cả hai lệnh in cảnh báo rõ nguy cơ ghép hai đối tượng, dừng ghi và kiểm tra bản sao với chủ dự án. Khi chuyển hướng stderr, không có cảnh báo và JSON giữ nguyên cấu trúc. Python verify vẫn đạt. Trên sổ thường không rỗng, lệnh dưới đây của hướng dẫn trả `0a` khi đủ LF và `7d` khi dòng thử kết thúc bằng dấu đóng đối tượng.

```sh
tail -c 1 "$P/.conductor-orca/state/orca-ledger.jsonl" | od -An -tx1
```

**Người vận hành và script phải tự kiểm tra trước khi cho main ghi lại.** Nếu sổ tồn tại và không rỗng, chỉ chấp nhận `0a`. Nếu không đọc được, thiếu LF hoặc có tệp bất thường, dừng ghi, giữ bản sao và đối chiếu với chủ dự án. Không tự sửa sổ, ghi thử hay phát lại lịch sử. v9 có thể tách dòng bị thiếu. Thử ghi lại bằng Python cũ chỉ diễn ra trên bản sao dữ liệu giả cô lập phục vụ kiểm chứng rủi ro.

## Khôi phục và thao tác hằng ngày

Đã kiểm tra đường dẫn từ trợ giúp terminal qua `--help-management` đến tài liệu trong gói. Trợ giúp qua pipe giữ nguyên v9. Dịch vụ dùng PostgreSQL 16 riêng, NanoBrain v2026.12.1504 với hàng đợi bật và provider cùng binary. Các bước dưới đây giả định đã phê duyệt thao tác ghi và dừng các tác vụ ghi trước chuyển đổi.

- Với dự án mới dùng plan và install cùng `--target`, `--policy-dir`, `--omp-config`, sau đó verify. Thiếu dịch vụ bắt buộc bị chặn. Mã 5 khi cài mới cần uninstall đến mã 0 trước khi plan, install và verify lại. Mã 4 cần kiểm tra xung đột và giữ dữ liệu không thuộc bộ cài.
- Nâng cấp tại hai checkout tách biệt cần verify cũ, plan và install với `--upgrade-from "$OLD"`, rồi verify mới. Không thay bản cũ tại chỗ. Thử checkout bị thay đã bị từ chối và bản phục hồi đúng đường dẫn đã vượt qua verify. Nếu mới ghi và nhận `project busy`, chờ rồi chỉ thử lại kế hoạch. Không xóa khóa.
- Dùng `plan --status`, `plan --recall` và verify cho cùng target. Chỉ có vector cục bộ chưa đủ để xác nhận đã lập chỉ mục trên máy chủ. Không dùng kết quả truy xuất làm phê duyệt. Trên tám bản ghi, kết quả được kiểm tra riêng cho mục được chọn, các tổng chưa xác minh là null.
- Khi muốn quay lại, dùng plan và install với `--rollback-to "$OLD"`, rồi verify cũ và kiểm tra LF. Sau khi lưu bản rollback thành công, chỉ dùng checkout Python gốc để gỡ Python. Cài Blood mới ở vị trí khác sau khi đã gỡ thành công và giữ nguyên đường dẫn dự án, dịch vụ và các đầu vào.
- Đã chạy hai khối shell sao lưu và khôi phục nguyên văn từ tài liệu được ghim. Tắt dịch vụ riêng, sao lưu project, PostgreSQL, cấu hình, kiểm tra mtree, khôi phục vào đường dẫn trống, xác nhận quyền, nội dung, liên kết, Git, kiểm tra SQL và CLI. Trước và sau khôi phục có 9 bản ghi, sau ghi mới có 10. Mất riêng sổ, biên nhận, chỉ mục, chứng thực, mất từng cặp hoặc mất đồng thời cả ba đều cho mã 2/2/1/2/2 lần lượt với status, recall, verify, plan và install. Không có ready sai trong những ca này.
- Khôi phục logic dùng pg_dump và pg_restore trên cụm riêng mới. Dữ liệu quá cũ hoặc thiếu hàng bị từ chối. Đúng bản sao cho 2 tài liệu, sau ghi và khởi động lại có 3, dự án thứ hai vẫn có 1. Kiểm tra cả get và vsearch. Không thể suy ra đã đủ lịch sử nếu mọi bản sao cùng lùi về một mốc cũ và mất bản kê độc lập.

## Nhận dạng, lệnh và bằng chứng riêng

Bộ thử xác nhận 316/316 mục, gồm 315 tệp đóng gói và archive. Git trong bản giải nén riêng khớp commit `9d712b80add528def0fa15ec51761e6c4a6ab5fb`, tree `4340e99d9fa72405fc4bf10424d97b528fff9273`, parent `55d2f6a3206b2f5c8d9d42f8770c726e143c83a7`. Đã kiểm tra main `844e5a0427026e605097df9c1ef7f3b1f6049fee` là tổ tiên. Thư mục chỉ đọc `/private/tmp/cb-integration.JfDz92MX/frozen`. Các phụ thuộc nhị phân chỉ đọc ở `/private/tmp/cbnb.Dm4ClOLZ`.

| Đầu vào | SHA-256 |
|---|---|
| toolkit.tar | bc377c2c4da59db6fba746a2320b0fbf0aa2ced6e1d0cab5c8c6da99c9fc5a2a |
| SHA256SUMS | 1454e1377ba2a90efb718053dc6e1a851f37b4a8063a1ddc982c39b90867b7f0 |
| blood-release.json | 7ebc74d8078b3fd4402abdc0d3a06e6d5192e21a2f910db597d7d0d81b11e68d |
| native-bin/conductor-install và libexec/conductor-memory | 927b5644da09eb8f9648745e08dde07a34870fdcf9fce757e08e0418e43ac75b |
| bin/conductor-install | 1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9 |
| docs/blood-upgrade.md | cdb0c4c66d1ec8016ef45c5fa9106c25994c94385b70d545dece32f4b301758e |
| ops_status.blood | 9d3cd3954c547440c2917babafde010c5d4b2a5165c583ee0c43a0fbb4f0f8ac |
| nano-brain | 40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae |
| postgres | f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d |
| psql | 95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7 |

Tại thư mục gốc kho, trên máy lab có các đầu vào đã ghim, chạy từng bộ kể cả khi một bộ trả lỗi. Các chế độ `-original` giữ phép kiểm tra lịch sử. `-specific` chỉ đổi câu hỏi đối chứng. Mỗi bộ sử dụng dự án, HOME, cổng loopback và cơ sở dữ liệu riêng. Khi khôi phục, dịch vụ cũ đã dừng trước khi dùng lại cổng đã ghi. Không thực hiện điều phối thật. Các đợt chạy trước được giữ nguyên.

```sh
for suite in protocol queue negative guide busy protocol-specific queue-specific \
    protocol-continue queue-continue restore bare upgraded-original upgraded \
    origins faults controls newline-original newline boundaries-original boundaries copied topics check
do
  python3 -IBu blood/ops_ux/qa9d71/verify.py "$suite"
  echo "$suite exit $?"
done
python3 -IBu blood/ops_ux/comparison/test_score.py
```

Đối chứng tuần tự riêng trên máy QA dùng khóa do điều phối viên cấp. Khóa chỉ ở trình điều khiển ngoài. Không truyền mô tả tệp vào phần mềm.

```sh
python3 -IB - <<'PY'
import fcntl, subprocess, sys
for suite in ("topics", "queue"):
    with open("/private/tmp/aya-502-translation.AbmnnQq8", "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = subprocess.run([sys.executable, "-IBu", "blood/ops_ux/qa9d71/verify.py", suite],
                                stdin=subprocess.DEVNULL, close_fds=True)
    print(suite, result.returncode)
PY
```

[Nhật ký từng lần chạy và SHA-256 các phụ thuộc](raw-9d712b80.json) · `a25b8c9ad666394d89efc266ae3d11197a283d4c431a48316883acacbd218ade`. Đã xác minh dọn 26 thư mục dịch vụ tạm. Các nhật ký chỉ lưu kết quả kiểm tra, mã thoát, bộ đếm và thông báo trên dữ liệu giả. Không mở bộ câu hỏi riêng. Kết quả phục hồi giới hạn ở MiniMac với sandbox và quyền sở hữu cục bộ của các fixture. Chưa kiểm chứng tài khoản khách, chuyển máy, môi trường sản xuất hay chạy điều phối.

## So sánh riêng khi máy rảnh

**Chưa đo thời gian hoặc chấm sao cho 9d712b80.** Kiểm tra đầu vào không đo thời gian chạy được cả 3 cấu hình, mỗi cấu hình 5 bước thiết lập và 11 tác vụ chung. Đã kiểm tra thêm trạng thái, truy xuất của Blood và 7 bước chuyển đổi cho mỗi bản cũ cùng thao tác gỡ bằng Python. Năm kiểm tra bộ chấm điểm đạt. Khi có yêu cầu đo trên máy dành riêng, từ gốc kho chạy một lệnh duy nhất.

```sh
python3 -IBu blood/ops_ux/qa9d71/verify.py dedicated
```

Lệnh kiểm tra pin trước khi chạy, ghi mới `blood/ops_ux/comparison/final-9d712b80.json`, sau đó gọi bộ chấm. Cần macOS arm64 có sandbox-exec và mô hình Apple cục bộ, Python 3.12 với PyYAML, Git hỗ trợ clone --revision, cả hai đối tượng Git cũ, bộ binary và archive đang giữ. Dự trù 1 GiB đĩa, 2 GiB RAM trống, hai cổng loopback và một cổng thử timeout. Không đo khi có công việc khác tranh tài nguyên.

- Ba cấu hình là Python v9 `39f3e3b432c0abaca352bc638798f39101717fdb`, Blood tắt bộ nhớ chỉ làm đối chứng `81028f77a4a8880a4b66e4c57e56cc83b4ee3b88b11e01c412e28c885c28c84f`, và gói trên bắt buộc NanoBrain. Dùng chung policy và OMP v9, dữ liệu tiêu đề “Task outcome” có SHA-256 `fab165505eed38ac7dedb28dd863459dd0ae792ca2e50b3093bdcfba107c2189`. Truy vấn cố định “task outcome” vẫn khớp. Không thay bằng câu hỏi đối chứng về lưu trữ.
- [Số đo lịch sử](../comparison/BAO-CAO.md) thuộc các bản cũ. Không áp dụng lại số đo hoặc điểm của cấu hình bộ nhớ tùy chọn. Mỗi tác vụ đổi thứ tự cấu hình, bỏ 3 lần đầu rồi giữ 31 mẫu hoặc 201 cho mỗi đường pick. Nếu hoàn tất sẽ có 3.314 quan sát. Tách thiết lập, dịch vụ và phục hồi khỏi thao tác thường ngày.
- [Quy tắc cố định](../comparison/protocol.json) cho mỗi tiêu chí 20%. Bảng ghi ngưỡng 5, 4, 3, 2 sao. Nếu đủ dữ liệu nhưng không đạt ngưỡng nào thì 1 sao. Thiếu dữ liệu để trống. Chỉ tính trung bình khi đủ năm tiêu chí và bằng chứng độc lập gắn đúng SHA của binary và tệp kết quả. Chưa thể kết luận sẵn sàng phát hành.

| Tiêu chí | Ngưỡng | Bằng chứng còn thiếu |
|---|---|---|
| Tương thích | ≥100%, 99%, 95%, 90% | Mẫu đầy đủ không trùng lặp cho bộ cố định, 24 lệnh, 7 đường gọi, quản lý, giao tiếp, nâng cấp và rollback. Giữ riêng ba lỗi truy xuất |
| Độ trễ | ≤0,80, 1,00, 1,10, 1,25 | Tỷ lệ lớn nhất của p50 hoặc p95 hạng gần nhất chia cho v9 ở từng cặp, xác nhận đủ đường gọi |
| Truy xuất | ≥0,95, 0,85, 0,70, 0,50 | F1@5 trung bình từ đánh giá độc lập và tử số, mẫu số top-1 |
| Phục hồi | ≥100%, 95%, 85%, 70% | Mẫu số đầy đủ cho ngắt ghi, mất dịch vụ, timeout, phát lại, trùng lặp |
| Cách ly | ≥100%, 99%, 95%, 90% | Mẫu số cho đọc, ghi, dữ liệu cấm gửi và kết luận độc lập. Rò rỉ hoặc thao tác trái phép buộc 1 sao và chặn nghiệm thu |
