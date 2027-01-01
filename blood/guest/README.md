# e16707 · Kiểm tra máy ảo trên MiniMac, 01/01/2027

**Giữ v9. Chưa thể nghiệm thu bản phát hành.** Tài nguyên CPU và RAM đủ cho cấu hình thử. Dung lượng trống thấp hơn mức dự trù an toàn. Ngoài ra trình thiết lập macOS tạo tài khoản quản trị đầu tiên, trong khi quyền được cấp chỉ cho phép tạo người dùng thường conductorfixture trong máy khách. Không tải toàn bộ IPSW, không cấp phát đĩa hay khởi động VM, không tạo tài khoản hoặc chấp nhận điều khoản. Không có VM cần tắt. **Chưa có kết quả ghi thành công trong máy khách.**

## Tài nguyên và chi phí

[Đo trên MiniMac](host.json) bằng `python3 -IB blood/guest/preflight.py` với [trình đọc danh mục](catalog.m). M5 Pro arm64, macOS 27.2.1, 15 CPU logic, tải 1 phút 1,85, CPU nhàn rỗi 92,23–97,86%. RAM 64 GiB, 19 GiB chưa dùng trong ba mẫu cuối, áp lực bộ nhớ mức 1, swap 0. Cả kern.hv_support và VZVirtualMachine.supported đều xác nhận hỗ trợ. [Danh mục Apple](https://developer.apple.com/documentation/virtualization/vzmacosrestoreimage) trả macOS 27.3.1 build 26C91 phù hợp, tối thiểu 2 vCPU và 4 GiB RAM.

| Hạng mục | GiB | Cơ sở |
|---|---:|---|
| IPSW trên đĩa trong lúc cài | 23,96 | HTTPS HEAD trên updates.cdn-apple.com, 25.731.481.818 byte |
| Dữ liệu máy khách | 32 | Dự trù cho hệ điều hành, recovery, ghi trong lúc khởi động và chênh lệch khi trở về snapshot |
| Thư mục tạm của trình cài | 6 | Dự phòng xử lý ảnh và lưu trữ phụ, không nhân đôi toàn bộ IPSW |
| Chuẩn bị công cụ và dữ liệu thử | 2 | Phần tạm cho Git, Python, fixture và các bản sao khi chạy |
| Phần để trống cho máy chủ | 12 | Dự trù xấp xỉ một lần RAM khách và 8 GiB cho ghi tạm của máy chủ đang chạy |
| **Tổng dự trù** | **75,96** | **Trống 54,87 GiB, thiếu 21,10 GiB** |

Đây là ước lượng an toàn, chưa đo đỉnh thực tế, không phải giới hạn bắt buộc của Apple. [Mẫu Apple](https://developer.apple.com/documentation/virtualization/running-macos-in-a-virtual-machine-on-apple-silicon) đặt độ dài logic 128 GiB bằng ftruncate. Đĩa thưa có thể dùng ít hơn nhưng tăng khi ghi. Ngay cả nếu giảm dự trù máy khách xuống 24 GiB và tạm cài xuống 2 GiB thì tổng vẫn 63,96 GiB. [Metadata](image.json) ghi lại 2.006.612 byte đọc theo vùng từ IPSW để xác minh CRC của hai plist và bản dựng, không xác minh toàn ảnh. Các trường kích thước partition không đo được đỉnh cài. [Trình cài Apple](https://developer.apple.com/documentation/virtualization/vzmacosinstaller) cần ảnh cục bộ. Di chuyển sang /private/tmp vẫn dùng cùng vùng APFS. Không tính dung lượng có thể giải phóng, không xóa bản dựng trước và không dùng ổ hay máy ảo khác.

**Chi phí phát sinh 0.** Dùng Virtualization.framework của macOS và Apple CLI sẵn có, chỉ ký cục bộ trình đọc metadata với quyền virtualization thông thường. Không mua giấy phép, đăng ký, dùng dịch vụ đám mây hay kích hoạt dùng thử. [Apple Developer](https://developer.apple.com/help/account/membership/programs-overview/) cho phép phát triển và kiểm thử cục bộ không cần tham gia gói trả phí. [Điều khoản macOS 27 §2B(iii)](https://images.apple.com/legal/sla/docs/macOS27.pdf) đề cập bản ảo cho kiểm thử phát triển có điều kiện. Chủ máy cần xác nhận quyền áp dụng và hạn mức còn lại, không kiểm kê máy ảo của họ.

## Kết quả trên máy chủ

* [Kiểm tra lại](host-control.json) 83 blob v9 tại `39f3e3b432c0abaca352bc638798f39101717fdb`, 24 launcher và 24 nhị phân Blood khớp [mã băm gốc](../faults/manifest.json). SHA-256 dispatch là `81028f77a4a8880a4b66e4c57e56cc83b4ee3b88b11e01c412e28c885c28c84f`. [26 ca giới hạn](denied.json) khớp cả v9, công khai và trực tiếp. Chạy lại bằng `zsh blood/guest/recheck.sh` ở gốc worktree với bộ phát hành cũ trong .scratch/faults/paths. Kịch bản chỉ chạy trên MiniMac và chặn /Users trong các tiến trình thử.
* [So sánh gốc](../faults/release.json) 1.555 phương thức, v9 qua 1.550, bỏ 1, FAIL 3, ERROR 1. Blood qua 1.166, bỏ 1, FAIL 383, ERROR 5. Có 385 trạng thái khác, gồm 2 ca đóng gói daily đã qua khi cấp đủ bộ cài và 383 ca UID. Không chạy lại cả 1.555 trong đợt này.
* Khi chặn đường dẫn UID và bỏ đúng phép thay pwd.getpwuid trong bản sao fixture v9, **mỗi bên qua 25/408, FAIL 380, ERROR 3**. Khớp đúng 383 ID cũ, gồm 382 dispatch và 1 quota. Có 801 sự kiện con mỗi bên. V9 có 350 phương thức hiện lỗi lịch sử, 11 lỗi phục hồi, 22 chỉ hiện hệ quả. Blood có 350, 11, 20 và 2 lỗi mở thư mục biên nhận. Hai ca schema 1 đều từ chối bằng mã 9, v9 báo thiếu tệp, Blood báo EPERM ở thư mục cha. Không hạ quyền bảo vệ để đổi thông báo.
* [408/408 qua](../faults/approved.json) là bản thay tài khoản và dịch vụ trong thử nghiệm trước. Không dùng để kết luận bản phát hành có thể ghi. Các sai khác stdout, stderr, thứ tự đường dẫn và guard vẫn theo [biên bản trước](../faults/details.md). [Điểm ba cấu hình](../faults/README.md) chỉ phản ánh bộ dữ liệu tổng hợp.

## Bước cần chủ máy thực hiện

1. Nếu cài mới, chuẩn bị **ít nhất 76 GiB trống** trên vùng tạm đã cho phép của MiniMac, tương đương thêm khoảng 22 GiB theo lần đo này. Đo lại trước khi cấp phát. Không xóa dữ liệu máy chủ để đạt mức này trong tác vụ hiện tại.
2. [Apple xác nhận tài khoản đầu tiên là quản trị viên](https://support.apple.com/guide/mac-help/add-a-user-or-group-mchl3e281fc9/mac). Chủ máy cần tự xử lý điều khoản và bước thiết lập quản trị ban đầu trong máy khách, sau đó cung cấp tài khoản **Standard** conductorfixture. Phương án gọn hơn là cấp riêng một snapshot dùng một lần đã thiết lập và cấp phép sẵn trên MiniMac, không có dữ liệu thật. Khi đó đo lại dung lượng cần cho bản sao ghi thay đổi, không cần tính lại IPSW nếu không cài mới. Không dùng VM có sẵn của người khác.
3. Dùng [quy trình ba lượt](../faults/reproduce.md#bằng-chứng-dương-tính-còn-thiếu) và [tập lệnh UID](../vm_account.py) với Git, Python 3.12 và các phụ thuộc v9 ngoài /Users. Không có mạng ra ngoài, thư mục chia sẻ, Orca hay thông tin đăng nhập. Chỉ đưa vào checkout v9 sạch đã ghim, bộ C đúng hash và fixture cần thiết. Xác minh `id -un` là conductorfixture và `id -Gn` không chứa admin. Mỗi bên v9, public, native bắt đầu từ cùng snapshot trắng. Xác nhận sổ, tệp lịch sử theo UID, scratch 0700, HOME giả không đổi, từ chối lịch sử hỏng và so sánh ba JSON. Tắt máy khách khi xong. Đây là bước kiểm chứng quyền ghi, không tự động chứng minh lại toàn bộ 383 ca.

## Chi tiết chạy lại

[Đối chứng khác umask](umask077.json) ghi nhận thêm một FAIL chung khi đặt umask 0077 cho cả tiến trình thử. Mỗi bên còn 24 qua, 381 FAIL, 3 ERROR. Trong test_handoff_storage_preflight_refuses_a_foreign_owner, mkdir yêu cầu 0755 nhưng tạo 0700 trước khi gọi Conductor. Test kiểm tra 0755. Lượt chuẩn giữ umask sẵn có 0022 của tiến trình gọi, với thư mục tạm ngoài cùng 0700. Không sửa mã nguồn kiểm thử, không đổi quyền của bản phát hành. So sánh này giải thích vì sao không dùng umask 0077 của hướng dẫn dựng làm điều kiện chạy nhóm 408.

Không thay mã thực thi. Các bước xác minh độc lập gồm `git diff --exit-code 39f3e3b432c0abaca352bc638798f39101717fdb`, `python3 -IB blood/faults/verify.py` và [đối chiếu ID, mã băm, quyền chạy](verify.py). Không có CLI hay marker Harness trong checkout. Tổng quan [tệp bàn giao](files.txt).

[Hai lượt chuẩn](verification.txt) trùng nhau. VM và đĩa VM chiếm **0 byte**. Ba thư mục tạm của lần e16707 trong .scratch là guest-VCDTYros, guest-denied-FQWGurqB và guest-denied-dr6Beokl, tổng khoảng 65,2 MiB cho cache, metadata và log dùng một lần. Đã bỏ các tệp tạm này sau khi đối chiếu và giữ bằng chứng đã lọc trong blood/guest. Không đụng tới bộ dựng trước, VM khác hay dữ liệu người dùng.
