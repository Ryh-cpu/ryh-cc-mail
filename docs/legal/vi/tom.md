---
doc_key: tom
version: 1.0.0
language: vi
status: published
title: "Biện pháp kỹ thuật và tổ chức (Điều 32 GDPR) – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

> Bản tiếng Việt này là bản dịch của bản tiếng Đức. Trong trường hợp có sự khác biệt, bản tiếng Đức được ưu tiên áp dụng.

Tài liệu này là Phụ lục 2 của Hợp đồng xử lý dữ liệu cá nhân (AVV). Hiện không có chứng nhận nào.

## 1. Phạm vi áp dụng

Các biện pháp áp dụng cho Nền tảng RyhCC Mail (API, Worker, cơ sở dữ liệu, quét vi-rút, máy chủ web, dịch vụ đăng nhập Ryh
Identity) trên máy chủ ryh-ccmail-01 cũng như cho hoạt động vận hành của Keyperion Germany GmbH. Đối với các bên xử lý phụ, áp
dụng các biện pháp riêng của họ (Phụ lục 3).

## 2. Bảo mật

### 2.1 Kiểm soát ra vào vật lý
Máy chủ được vận hành tại trung tâm dữ liệu Nuremberg (Nürnberg, Cộng hòa Liên bang Đức) của Hetzner Online GmbH. Việc kiểm
soát ra vào vật lý do nhà cung cấp dịch vụ lưu trữ máy chủ thực hiện theo các biện pháp của nhà cung cấp đó.

### 2.2 Kiểm soát truy cập hệ thống
- Chỉ HTTP/HTTPS (cổng 80/443) có thể truy cập công khai; tất cả các dịch vụ khác chỉ truy cập nội bộ hoặc trên 127.0.0.1.
- Truy cập quản trị (SSH) chỉ qua mạng riêng Tailscale; không có truy cập SSH công khai.
- Người dùng chỉ đăng nhập qua Ryh Identity (dịch vụ đăng nhập riêng trên cùng máy chủ; OpenID Connect, Authorization Code với
  PKCE, client bảo mật); xác thực đa yếu tố được bắt buộc đối với tất cả các tổ chức khách hàng.
- Bảng điều khiển của Bên vận hành chỉ dành cho người vận hành đã được đăng ký và chỉ khi có MFA; mọi truy cập đọc đều được
  ghi nhật ký.
- Token phiên: 32 byte ngẫu nhiên, trong cơ sở dữ liệu chỉ lưu dưới dạng giá trị băm SHA-256; phiên tối đa 12 giờ.
- Các thông tin bí mật được tiếp nhận qua một trang nhập một lần (chỉ nhập, có hiệu lực 30 phút) và không được hiển thị.

### 2.3 Kiểm soát quyền truy cập dữ liệu
- Phân tách dữ liệu giữa các khách hàng (mandant) trong cơ sở dữ liệu bằng Row Level Security bắt buộc trên tất cả các bảng
  theo khách hàng; khách hàng chỉ được xác định từ phiên làm việc.
- Các vai trò cơ sở dữ liệu riêng biệt cho API và Worker với quyền tối thiểu; các chức năng liên khách hàng chỉ dưới dạng các
  hàm cơ sở dữ liệu đã được kiểm tra, có kiểm tra khách hàng bổ sung.
- Khái niệm vai trò và quyền hạn theo từng tổ chức (owner, admin, sender, viewer, vai trò tự định nghĩa không mở rộng quyền;
  được bảo đảm bằng trigger cơ sở dữ liệu).
- Các kiểm thử tự động kiểm tra theo từng phạm vi chức năng rằng không thể truy cập các mã định danh của bên khác.

### 2.4 Kiểm soát phân tách
Lưu trữ dữ liệu đa khách hàng với RLS (xem 2.3); các lần chạy kiểm thử và phát triển được thực hiện trên cơ sở dữ liệu dùng
một lần, không trên dữ liệu thực tế.

### 2.5 Bút danh hóa và tối thiểu hóa dữ liệu
- Danh sách chặn chỉ lưu dưới dạng giá trị băm SHA-256 của tổ chức và địa chỉ.
- Chức năng „Quên liên hệ“ thay thế địa chỉ trong lịch sử gửi thư bằng bút danh.
- Địa chỉ IP chỉ được lưu rút gọn (/24, /48) trong nhật ký; khi đo lường lượt mở/nhấp, không lưu IP và User-Agent trong cơ sở
  dữ liệu.
- Không có nhật ký truy cập của máy chủ web và máy chủ ứng dụng.
- AI (chỉ khi một tổ chức tự bật): che địa chỉ thư điện tử, số điện thoại, mã định danh tương tự IBAN và các dãy số dài trước
  khi chuyển dữ liệu (tối thiểu hóa, không phải ẩn danh hóa).

## 3. Tính toàn vẹn

- Mã hóa đường truyền: HTTPS với chứng chỉ được quản lý tự động, HSTS (1 năm, bao gồm tên miền phụ); kết nối máy chủ thư và
  IMAP có kiểm tra TLS qua mạng riêng.
- Mã hóa các thông tin bí mật được lưu trữ (khóa của nhà cung cấp, dữ liệu đăng nhập cho việc di chuyển dữ liệu và hộp thư,
  hộp thư đi cho việc thu hồi/gửi theo lịch) bằng AES-256-GCM, gắn với bản ghi dữ liệu.
- Token dùng một lần (lời mời, Double-Opt-in, hủy đăng ký nhận, đo lường) được lưu dưới dạng HMAC hoặc chỉ dưới dạng giá trị
  băm.
- Nhật ký bảo mật chỉ cho phép bổ sung và được bảo vệ bằng chuỗi băm SHA-256; các lần chạy chính sách lưu trữ không thay đổi
  nhật ký này.
- Dữ liệu đầu vào được kiểm tra; HTML được làm sạch; Content-Security-Policy nghiêm ngặt không cho phép nguồn bên ngoài;
  webmail không tải hình ảnh bên ngoài.
- Tệp đính kèm được quét vi-rút (dịch vụ ClamAV cục bộ).
- Các lệnh gọi API có thao tác ghi yêu cầu một tiêu đề yêu cầu riêng (bảo vệ CSRF).

## 4. Tính sẵn sàng và khả năng chống chịu

- Sao lưu cơ sở dữ liệu hằng ngày, được mã hóa (03:17 UTC, AES-256), lưu giữ 14 ngày; sao lưu trước mỗi lần cập nhật, lưu giữ
  30 ngày; tổng kiểm tra cho từng tệp; thư mục sao lưu chỉ root mới đọc được.
- Nơi lưu trữ bản sao lưu hiện là chính máy chủ đó; nơi lưu trữ sao lưu bên ngoài chưa được đưa vào hoạt động.
- Kiểm thử khôi phục tự động hằng tuần trên một cơ sở dữ liệu dùng một lần.
- Kiểm tra tình trạng các dịch vụ, tín hiệu hoạt động của Worker, sự kiện vận hành không chứa nội dung.
- Khôi phục về phiên bản phần mềm trước đó (rollback), di chuyển cơ sở dữ liệu theo hướng bổ sung, kiểm thử trước mỗi lần
  triển khai.
- Bảo vệ gửi thư: giới hạn theo ngày, tháng, giờ và giới hạn khởi động, cơ chế dừng khẩn cấp tự động khi tỷ lệ thư bị trả lại
  hoặc khiếu nại cao, phân bổ công bằng giữa các tổ chức.
- Không cam kết số liệu về tính sẵn sàng (xem `sla`). Đối với máy chủ thư riêng dự kiến, áp dụng các giá trị mục tiêu RPO 24 giờ
  / RTO 4 giờ (chưa đi vào hoạt động).

## 5. Quy trình kiểm tra định kỳ

- Tích hợp liên tục ở mỗi lần thay đổi (kiểm thử với cơ sở dữ liệu, kiểm tra tập lệnh, kiểm tra cấu hình, tìm kiếm thông tin
  bí mật vô tình bị đưa vào).
- Kiểm thử tự động các giao diện lập trình trước mỗi lần triển khai.
- Các bản di chuyển cơ sở dữ liệu mới được kiểm tra trước trên một bản sao của trạng thái đang vận hành.
- Kiểm tra bảo mật nội bộ đối với toàn bộ hệ thống với các chỉnh sửa được lập hồ sơ. Đến nay chưa thực hiện kiểm thử xâm nhập
  từ bên ngoài.

## 6. Thiết lập mặc định thân thiện với quyền riêng tư

Gửi thư ra bên ngoài bị khóa cho đến khi được phê duyệt; tiếp thị tắt; AI tắt ở ba cấp (Bên vận hành, gói dịch vụ, chủ sở
hữu); đo lường lượt mở/nhấp tắt; đăng ký tài khoản đóng; chuyển tiếp ra bên ngoài tắt; hình ảnh bên ngoài bị chặn; không có
nhật ký truy cập.

## 7. Xóa dữ liệu

Xem Phương án lưu trữ và xóa dữ liệu (`retention`): thời hạn tự động đối với phiên làm việc, token, tệp đính kèm không được sử
dụng, thùng rác, dữ liệu đo lường thô, đăng ký tài khoản; chính sách lưu trữ theo từng tổ chức; chế độ tạm giữ pháp lý (Legal
Hold); xóa dữ liệu 30 ngày sau khi hợp đồng chấm dứt.

## 8. Biện pháp tổ chức

- Các vai trò của Bên vận hành (`operator_admin`, `operator_support` và các vai trò khác) với quyền hạn tách biệt; các hành
  động của Bên vận hành được ghi nhật ký.
- Các phê duyệt gắn với cá nhân (ví dụ gửi thư thực tế, tiếp thị) được lưu kèm họ tên và thời điểm.

## 9. Những nội dung không được cam kết

- Ổ lưu trữ và cơ sở dữ liệu ở trạng thái lưu trữ không được mã hóa bổ sung; dữ liệu đăng nhập, thông tin bí mật và các bản
  sao lưu được lưu trữ ở dạng mã hóa.
- Tài liệu này không cam kết về các chứng nhận của trung tâm dữ liệu.
- Bên vận hành không có chứng nhận nào (ISO 27001, SOC 2 hoặc tương tự).
