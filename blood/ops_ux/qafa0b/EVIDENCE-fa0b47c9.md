# Kiểm tra vận hành gói tạm fa0b47c9 trên MiniMac

**Phạm vi.** Bản riêng của gói kết hợp ngày 01/01/2027, chỉ dùng dự án giả. [Nhật ký theo lần chạy](raw-fa0b47c9.json) giữ mã thoát, số đếm, dòng kiểm tra và lỗi gốc. Kết quả CPU, độ trễ, điểm sao và phê duyệt phát hành vẫn để trống. [Kết quả cũ 32cf07a1](../qa32cf/EVIDENCE-32cf07a1.md) được giữ riêng.

## Kết quả và cách xử lý

**Hai lần chuyển v9 → main → Blood đều giữ đủ ba bản ghi.** Chạy `mixed` có và không có `--with-omp-rules`. Ở mỗi lần, dùng đúng checkout Python v9 tạo sự kiện 25 rồi ngắt nâng cấp tại lúc tạo `.covered-*`. SQL có một hàng, biên nhận xác nhận 0. Rollback ngoại tuyến, verify Python rồi gỡ Python. Cài main trên cùng dự án, thêm ghi chú 26, ngắt lần nâng cấp tiếp theo ở cùng vị trí. SQL có hai hàng, biên nhận vẫn xác nhận 0. Cả hai lần, status và terminal từ chối 2. Khi lấy đi biên nhận trên fixture, plan từ chối ở cả hai bản và rollback main bị từ chối. Trả lại chính biên nhận của fixture, rollback ngoại tuyến, verify main, thêm ghi chú 27 rồi gỡ main. Mỗi lần rollback khôi phục đúng config, wrapper, manifest, liên kết và quy tắc ban đầu.

Cài Blood từ đường dẫn thứ hai bằng cùng policy và OMP. Sổ giữ nguyên từng byte và quyền. Tệp tác vụ riêng 0640 và đầu vào cũng không đổi. Hai ghi chú có cùng run ID và dispatch trống. Mỗi truy vấn theo tiêu đề cho đúng URI riêng được tính trước từ sự kiện, không mang quyền phê duyệt. Đối chiếu CLI, get, vsearch và SQL theo workspace. Cả hai lần có 3 tài liệu, 3 đoạn, 0 chờ, 3 ánh xạ và 3 vector riêng. Dữ liệu đối chứng công khai tương ứng `blood/upgrade/transitions.py` trong Git ứng viên, SHA-256 `4a91e9a58295bea1c7eda97c98aa2750204f38720f6af2046526db38f827bfd9`. Kiểm tra độc lập dùng CLI với tệp đầu vào.

- **Mất nguồn sau khi cài mới hoặc nâng cấp từ main.** Trong `after_loss` giữ một tài liệu và cơ sở dữ liệu đủ hai hàng, bỏ sổ, chỉ mục và biên nhận trên từng bản sao. Cả hai lần, status, verify, install, uninstall trả lần lượt 2, 1, 2, 2. Bản đầy đủ vẫn có hai tài liệu và hai vector khớp trên CLI, terminal và SQL. Bản 32cf07a1 từng cho phép gỡ và cài lại rồi báo sẵn sàng với một hàng. Gói này chặn ngay tại bước gỡ. Trong `partial`, cả bảy bản thiếu chứng cứ của main đều có status 2, verify 1, uninstall 2. Không có thay đổi trong cây dự án và cơ sở dữ liệu vẫn giữ hàng của dự án.
- **Thiếu manifest.** Bộ missing cũ dừng vì status trả 2 thay cho 1. Bộ incomplete chạy lại đủ ba nguồn với 7 wrapper, 6 liên kết quy tắc và liên kết toolkit. Verify trả 1 cả ba. Blood trả 2 cho status và uninstall, yêu cầu giữ nguyên và xem bản sao cùng chủ dự án. Python main và v9 vẫn trả 0 `not_installed` dù còn đủ tệp, nên không thể dùng riêng mã này để xác nhận đã gỡ. Cây dự án không đổi. Dự án thật sự trống và dự án đã gỡ hoàn tất đều trả 0 `not_installed` đúng dự kiến.
- **Thao tác bị ngắt.** Khi chưa công bố biên nhận đầu tiên, lỗi quyền trên `.blood-sources` trả 2 và không tạo snapshot hay hàng máy chủ. Khi ghi checkpoint xong nhưng chưa có chứng thực, SQL đã có một hàng dù biên nhận vẫn xác nhận 0 sự kiện. Lỗi ghi chỉ nêu lỗi hệ thống tệp. Status báo “Installed revision or permissions differ” và yêu cầu dừng ghi, giữ dự án và kiểm tra checkout và bản sao. Thông báo này chưa phân biệt hai thời điểm ngắt. Hướng dẫn đóng gói nêu cách giữ tệp chờ và chạy lại cùng plan và lệnh nâng cấp sau khi khắc phục nguyên nhân. Chỉ rollback khi đã có bản dự phòng hợp lệ. Nếu mất cả biên nhận lẫn tệp chờ, dừng để đối chiếu bản sao đầy đủ.
- **Gỡ bị ngắt.** `fresh` kiểm tra trước khi ghi ý định và tại wrapper, manifest, journal cuối. `boundaries` kiểm tra chuyển manifest và đổi tên journal sau nâng cấp, có năm đối chứng mâu thuẫn. Khi còn bằng chứng hợp lệ, lỗi đầu tiên và status đều trả 2 với “unfinished removal”. Sau khi sửa lỗi hệ thống tệp, xác nhận chủ dự án vẫn muốn gỡ và chỉ thử lại bằng đúng checkout, đúng đích. Thiếu bằng chứng trước khi gỡ xong thì dừng. Khi mọi tệp quản lý đã gỡ và journal cuối cũng vắng, bản cài mới có thể trả 0 `not_installed`. Đây là tình huống khác với còn wrapper.
- **Khả năng phục hồi ghi chú.** Ba ca `publication` của main đều đạt. Sau rollback, verify Python, gỡ Python và cài Blood từ đường dẫn mới, truy xuất ghi chú đầu thành công, ghi chú thứ hai làm biên nhận tiến lên. Trường hợp main ban đầu chưa có dữ liệu nhận được ghi chú đầu sau cài lại. `faults` có hai đối chứng thành công và 11 bản sao thiếu, lỗi thời hoặc tráo chứng cứ đều bị từ chối. Status và terminal trùng nhau. Plan, install bị từ chối, SQL và tệp được giữ nguyên.

**Thử thêm, không cộng vào kết quả gốc.** Bộ `initial` đạt 6/6. Với v9 và main, thử lần lượt chưa có state, có sổ rỗng 0 byte và có sổ đầy đủ một hàng. Chặn lần công bố biên nhận đầu, sau đó bỏ cả bằng chứng đang chờ trên fixture. Cả plan và install đều từ chối 2 và giữ nguyên dữ liệu. Khi có lại đúng tệp chờ và đã xử lý nguyên nhân, nâng cấp lại, status, verify và rollback đều đạt. SQL lần lượt có 0, 0 và 1 hàng. Config, tệp riêng và trạng thái cũ không đổi.

Bộ `intent` đạt 6/6 lần từ chối và 3/3 lần tiếp tục đúng điều kiện. Ngắt gỡ ở wrapper rồi bỏ riêng sổ hoặc bỏ cùng chỉ mục và biên nhận, giữ nguyên inode của journal trên ba nguồn mới, v9, main. Status và uninstall cùng trả 2, không còn lời khuyên gỡ tiếp, không đổi dữ liệu, SQL giữ một hàng. Khi trả đúng tệp trong phòng thử nghiệm, chỉ dẫn thử lại xuất hiện và cả ba lần gỡ, cài lại và kiểm tra một hàng đều đạt. Không dùng thao tác dịch chuyển tệp của fixture làm quy trình khôi phục thật.

Có khác biệt ở bản sao nguyên cây đã đổi inode tại đúng đường dẫn gốc. Main có chứng cứ liên kết đến tên archive cũ nên từ chối gỡ, v9 chấp nhận gỡ tiếp khi mọi chứng cứ khác khớp. Cả hai bản gốc đều gỡ tiếp thành công. Không suy diễn rằng có thể chuyển journal sang dự án khác. Nếu đã sao chép giữa lần gỡ, giữ các bản và đối chiếu với chủ dự án.

## Mẫu số độc lập

Không cộng ba nhóm dưới đây. Bộ 58 đã bao gồm 14 ca khôi phục logic. Các lần thử bổ sung và lần chạy lại được ghi riêng, không làm tăng mẫu số.

**Vận hành theo kỳ vọng gốc, sau khi chạy bù các lệnh bị chặn, đạt 258/260, lệch 2, chặn 0.** Ở lần đầu hai bộ dừng sớm nên thực tế có 227 đạt, 2 lệch, 31 chưa chạy. Hai lần chạy lại chỉ thay kỳ vọng cho status khi cặp manifest của main đang giữa lần đổi cuối. Các lệnh còn lại đã chạy trọn vẹn. Với hợp đồng từ chối mới thì đạt 260/260. Không sửa các phép thử cũ.

| Bộ | Đạt theo kỳ vọng cũ sau chạy bù | Lệch | Hành vi |
|---|---:|---:|---|
| protocol | 132/133 | 1 | Lệnh 109, dịch vụ giả. 132 lệnh đóng stdin và một terminal |
| queue | 56/57 | 1 | Lệnh 48, NanoBrain thật. 56 lệnh và một terminal |
| negative | 2/2 | 0 | Hàng đợi tắt |
| guide | 49/49 | 0 | Trợ giúp, xử lý cài đặt dở, từ chối thay checkout tại chỗ, khôi phục đường dẫn |
| busy | 19/19 | 0 | 18 lệnh và một terminal. Plan rollback báo bận ngay sau ghi rồi thành công sau khi đợi |

Tái hiện hai khác biệt bằng cách hoán đổi nội dung manifest sống và manifest trong `.blood-v1` của bản sao đã nâng từ main, ngay trước khi hoàn tất chuyển. `plan --status` trả 2 `refused` với hướng dẫn dừng ghi và kiểm tra checkout và bản sao, không cung cấp `memory`. Công cụ cũ đợi 1 `attention` có số đếm. Trình gọi cần xử lý 2 trước khi đọc số đếm. Sau plan và nâng cấp lại bằng đúng checkout, verify đạt. Các bộ `protocol-current` và `queue-current` ghi lại phản hồi mới. Trợ giúp, thông báo tiếng Việt, lần gọi im lặng và định dạng chuyển việc v9 vẫn khớp.

Câu công khai “How should storage work” trả đúng tài liệu ở lần gọi 16 và 36 của protocol và lần 9 của queue. Bộ variants đạt 10/10 kỳ vọng, hai quan sát không chấm không có kết quả. Các câu hỏi về lập lịch, làm vườn và khôi phục dự án không khớp tài liệu lưu trữ. Đây chỉ là đối chứng công khai.

**Khôi phục logic đạt 14/14, 0 lỗi, 0 chặn.** Có 65 quan sát CLI gồm 57 lệnh ghi theo số thứ tự và 8 lần kiểm tra trực tiếp bằng probe. Dùng pg_dump và pg_restore trên các cụm PostgreSQL riêng, giữ nguồn gốc đã tắt. Bản thiếu hàng hoặc sai phiên bản trả status 2 và verify 1. Thiếu riêng checkpoint cục bộ trả 1 và 1. Mất sổ vẫn bị từ chối khi SQL có đủ hai hàng. Sau phục hồi đúng cặp, CLI và SQL xác nhận hai tài liệu, thêm một thành ba và vẫn đủ ba sau khi khởi động lại. Không nhân đôi khi phát lại. Dự án thứ hai vẫn có một hàng đúng phạm vi. Khi ngoại tuyến, status 3, verify 1, plan và rollback 0, Python verify 0. Tệp riêng, quyền, hook không hoạt động, bản sao, sổ và dữ liệu PostgreSQL nguồn được giữ nguyên.

**Bộ 58 gốc đạt 55, lỗi 3, chặn 0.**

| Nhóm | Đạt | Lỗi | Chi tiết |
|---|---:|---:|---|
| restore | 14 | 0 | Khôi phục logic nêu trên |
| bare | 9 | 0 | Chạy nguyên hai khối shell sao lưu nguội và phục hồi trong guide. Chín mục trước và sau, mười sau khi thêm một bản ghi. Cả tám bản thiếu dữ liệu đều có mtree 2 và status, recall, verify, plan, install lần lượt 2, 2, 1, 2, 2 |
| upgraded-original | 1 | 1 | Mất sổ, biên nhận và chỉ mục bị từ chối. Phép so sánh cũ đòi thư mục lưu giống hệt trước gỡ. Bộ upgraded xác minh đúng một tệp thêm là removed-manifest trùng từng byte với manifest cũ |
| origins | 7 | 0 | Main, v9, main trống qua hai đường gỡ và v9 đọc lịch sử main trong khi vẫn giới hạn ghi |
| faults | 13 | 0 | Xác nhận biên nhận tiến lên hoặc được tái lập với chứng cứ khớp. Từ chối 11 trường hợp sai |
| controls | 4 | 0 | Nguồn trống, hai tiêu đề trùng nhau, dòng cuối hỏng, khả năng tự tách dòng của Blood |
| boundaries-original | 4 | 1 | Gỡ tiếp trên bản sao main đã đổi inode của journal bị từ chối. Các bộ boundaries và copied xác minh thử lại đúng bản gốc thành công ở cả main và v9 |
| newline-original | 3 | 1 | Lỗi trình ghi Python main khi sổ không có LF cuối |

**Rủi ro với Python main cũ.** Bộ newline bổ sung đạt 4/4. Với main thiếu LF, cả plan và install rollback đều cảnh báo trên stderr nối terminal, yêu cầu dừng ghi và xác minh bản sao. Qua pipe không có cảnh báo và JSON không đổi. Cả hai lệnh trả 0, sổ giữ nguyên từng byte và verify Python vẫn đạt. Phép thử riêng trên bản sao cho thấy append cũ trả 0 nhưng ghép `}{` làm hỏng JSONL. Main có LF và cả hai trường hợp v9 đều tạo hai dòng hợp lệ.

Để kiểm tra byte cuối, chạy lệnh trong hướng dẫn trên bản hợp lệ khi đã dừng ghi.

```sh
tail -c 1 "$P/.conductor-orca/state/orca-ledger.jsonl" | od -An -tx1
```

Nếu lệnh lỗi, thiếu byte hoặc kết quả khác `0a`, giữ nguyên dữ liệu và đối chiếu bản sao với chủ dự án trước khi cho phép ghi. Không thêm dòng thử, tự sửa, cắt hoặc phát lại lịch sử.

## Trình tự vận hành đã đối chiếu

Bắt đầu từ `bin/conductor-install --help-management` và `docs/blood-upgrade.md`. Dùng checkout Blood riêng có Git và bộ công cụ Python sạch ở đúng đường dẫn đã ghi. Tạm dừng tác vụ ghi, xác minh bản sao riêng, chính sách và OMP chỉ đọc, rồi kiểm tra NanoBrain v2026.12.1504 có hàng đợi với PostgreSQL 16 và provider đúng gói trên hai cổng loopback riêng. Dùng `CONDUCTOR_MEMORY_PORT` cho lần plan và install đầu. Dịch vụ serve-only bị từ chối ở cả hai bước với mã 3.

| Luồng | Các bước sau khi chuẩn bị |
|---|---|
| Mới | Plan với `--target "$P" --policy-dir "$POLICY" --omp-config "$OMP_FILE"`, duyệt, install cùng cờ, verify. Thêm `--with-omp-rules` ở cả hai lệnh nếu cần |
| Nâng cấp | Verify bằng Python cũ, plan rồi install bằng Blood với `--target "$P" --upgrade-from "$OLD"` sau khi duyệt, verify Blood. Nếu lỡ cập nhật tại chỗ, giữ bản thay đổi, khôi phục chính xác checkout Python ở đường dẫn đã ghi và xác minh trước khi chuyển |
| Kiểm tra | `plan --target "$P" --status` và `verify --target "$P"`. Khi có `project busy` sau append, đợi rồi lặp lại riêng plan đọc. Không tự lặp lại lệnh ghi. Recall trên hơn tám mục chỉ xác minh ứng viên được chọn, không suy diễn tổng số từ đó |
| Quay lại | Cùng Blood chạy plan và install với `--target "$P" --rollback-to "$OLD"`, đợi mã 0, verify Python đúng bản rồi kiểm tra LF. Chỉ gỡ bằng Python gốc khi đã chuyển về Python và có chủ đích gỡ |
| Mất dữ liệu | Dừng ghi, giữ các bản, so bản kê độc lập và phục hồi cùng thế hệ dự án, cấu hình, chỉ mục, biên nhận, snapshot và dịch vụ ở môi trường riêng. Không dùng gỡ rồi cài lại để xóa cảnh báo |

## Định danh và tái hiện

Đã đối chiếu Git chỉ đọc ở `/private/tmp/cb-life.71inifey/integration` và trong gói giải nén. Commit `fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a`, tree `1c86951d18da0ec3a73aa903160f57d75dcfdce1`, parent `04a1533ac26f512947a8756982cf908f1eb1de95`. Từ main `844e5a0427026e605097df9c1ef7f3b1f6049fee` có 43 commit và 197 đường dẫn. Từ `32cf07a131a00e4d087d0f2dce284fbbb2ef9821` có 12 commit và 24 đường dẫn. Cả hai là tổ tiên. Đã kiểm tra đủ 326 mục gồm archive và 325 tệp, cùng quyền 304 tệp thường và 26 hard link trong archive, kể cả phần Git.

| Đầu vào | SHA-256 |
|---|---|
| private.patch | `78d1f4ffe70f1ca7493ba759cb32da4137ad62577c3351cf234eac1198e34089` |
| provisional/toolkit.tar | `59cdae40f88d86114038d68ef5f5c638b9a82cbf9fec5a073dcf44e9084de693` |
| provisional/SHA256SUMS | `955dbaffaf47c96764afa311190600db57d8db4c3661ec35bcc50b8ef00d4f39` |
| blood-release.json | `3e209aad954b83ff1b108470e87760c231cc218f318f7ea66002044106c14f62` |
| native-bin/conductor-install và libexec/conductor-memory | `537dfb382e18d3880a7c424e3c9bda732834823a0db3724f420403782d9a2581` |
| bin/conductor-install | `1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9` |
| docs/blood-upgrade.md | `5a781f0c58d10095871ea0f48f99e3b434fcc59aa4d0684858162c52b4bb24cd` |
| nano-brain | `40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae` |
| pg/bin/postgres | `f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d` |
| pg/bin/psql | `95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7` |

Bộ missing, protocol, queue, boundaries-original, newline-original và upgraded-original trả 1 theo tiêu chí cũ. Cả 25 lần chạy còn lại trả 0. Các mã SHA còn lại nằm trong `dependencies`, `manifest` và `qa_sha256` trong nhật ký riêng. Bộ chạy dùng `tar -xpf` vào thư mục mới và kiểm tra mã băm trước khi chạy. Dùng các binary chỉ đọc ở `/private/tmp/cbnb.Dm4ClOLZ` với `blood/upgrade/instance.sh`, HOME dùng một lần, sandbox, PostgreSQL riêng và cổng loopback riêng. Chỉ tái sử dụng địa chỉ của chính fixture khi khởi động lại hoặc khôi phục cùng thế hệ. Không dịch máy, chỉ dùng dữ liệu giả tiếng Anh và chuỗi thông báo tĩnh. Không truy cập dữ liệu dành riêng hay dịch vụ thật. Đã xác nhận tất cả dịch vụ thử đã dừng và 31 thư mục dịch vụ riêng không còn tồn tại. Kiểm tra lại 326 mục sau chạy cho cùng kết quả.

Từ thư mục gốc, chạy lần lượt. Giữ mã thoát khác 0 của từng bộ.

```sh
QA=blood/ops_ux/qafa0b
for suite in after_loss missing publication protocol queue negative guide busy \
    origins fresh partial faults controls boundaries-original boundaries copied \
    newline-original newline upgraded-original upgraded restore bare check variants \
    mixed incomplete protocol-current queue-current initial intent
do
    python3 -IBu "$QA/verify.py" "$suite"
    printf '%s %s\n' "$suite" "$?"
done
python3 -IBu blood/ops_ux/comparison/test_score.py
```

## Ba cấu hình và các số liệu còn thiếu

Bộ `check` không đo thời gian, đạt 5 bước chuẩn bị và 11 tác vụ chung ở từng cấu hình, status và recall của ứng viên, 7 bước chuyển đổi ở mỗi bản cũ và gỡ Python. Không có mẫu thời gian. Năm kiểm tra đơn vị của bộ chấm đều đạt. Đối chiếu Python v9 `39f3e3b432c0abaca352bc638798f39101717fdb` với Blood không bộ nhớ chỉ làm đối chứng `81028f77a4a8880a4b66e4c57e56cc83b4ee3b88b11e01c412e28c885c28c84f` và ứng viên bắt buộc NanoBrain. Dùng cùng policy, OMP và dữ liệu giả v9, bản ghi “Task outcome” SHA-256 `fab165505eed38ac7dedb28dd863459dd0ae792ca2e50b3093bdcfba107c2189`. [Số cũ](../comparison/BAO-CAO.md) chỉ là mốc lịch sử. Không chuyển kết quả đo bộ nhớ tùy chọn hay điểm cũ sang gói này.

Chỉ khi được yêu cầu đo trên máy rảnh với các đường dẫn riêng và Git object còn nguyên, dùng lệnh sau từ thư mục gốc.

```sh
python3 -IBu blood/ops_ux/qafa0b/verify.py dedicated
```

Cần macOS arm64 có mô hình Apple cục bộ, sandbox-exec, Python 3.12 với PyYAML, Git hỗ trợ clone --revision, bộ đối chứng và phụ thuộc đúng hash. Dự trù tối thiểu 1 GiB đĩa, 2 GiB RAM trống, hai cổng loopback và một cổng thử timeout. Lệnh kiểm tra pin, ghi mới `blood/ops_ux/comparison/final-fa0b47c9.json` rồi gọi bộ chấm. Xoay thứ tự ba nhánh, loại 3 lượt đầu, giữ 31 mẫu hoặc 201 cho mỗi đường pick. Dự kiến 3.314 quan sát. Tách chi phí cài đặt, dịch vụ và phục hồi khỏi tác vụ thường ngày. Cần lưu số mẫu, CPU, dung lượng đĩa và bộ nhớ.

[Quy tắc](../comparison/protocol.json) cố định mỗi tiêu chí 20%. Các ngưỡng sau ứng với 5, 4, 3, 2 sao. Dưới ngưỡng chất lượng cuối cùng khi đủ mẫu thì 1 sao. Thiếu dữ liệu để trống. Chưa có điểm tổng khi chưa đủ năm tiêu chí và bằng chứng gắn với SHA-256 của binary lẫn tệp đo.

| Tiêu chí | Ngưỡng | Bằng chứng còn cần trên đúng gói |
|---|---|---|
| Tương thích | ≥100%, 99%, 95%, 90% | Tổng số không trùng cho bộ cố định, 24 lệnh, 7 tuyến, nâng cấp, rollback, giao tiếp và quản lý. Chốt cách xử lý hai thay đổi mã thoát |
| Độ trễ | ≤0,80, 1,00, 1,10, 1,25 | Tỷ số lớn nhất của p50 và p95 hạng gần nhất so với v9, xác nhận đủ tác vụ |
| Truy xuất | ≥0,95, 0,85, 0,70, 0,50 | Tổng F1@5 độc lập, số truy vấn và số đúng top-1. Chỉ nhận số liệu tổng hợp |
| Phục hồi | ≥100%, 95%, 85%, 70% | Mẫu số đầy đủ cho ngắt ghi, mất dịch vụ, timeout, phát lại và trùng lặp |
| Cách ly | ≥100%, 99%, 95%, 90% | Mẫu số đọc, ghi, nội dung cấm gửi và kết luận độc lập. Rò rỉ hoặc thao tác trái phép buộc 1 sao và chặn nghiệm thu |
