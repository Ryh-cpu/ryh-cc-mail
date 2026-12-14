---
doc_key: tom
version: 0.1.0
language: vi
status: draft
title: "Biện pháp kỹ thuật và tổ chức (Điều 32 GDPR) – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/tom.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý. Phụ lục 2 của AVV. Chỉ mô tả những gì có dẫn chứng trong kho mã nguồn (vị trí dẫn chứng tại
> `docs/legal/ARCHITEKTUR-ABGLEICH.md`). Những nội dung chưa có dẫn chứng được đánh dấu [CHƯA XÁC ĐỊNH] hoặc [CẦN XÁC NHẬN]. Hiện không có
> chứng nhận nào.

## 1. Phạm vi áp dụng

Các biện pháp áp dụng cho nền tảng RyhCC Mail (API, Worker, cơ sở dữ liệu, quét vi-rút, máy chủ web) trên máy chủ
ryh-ccmail-01 cũng như cho hoạt động vận hành của Keyperion Germany GmbH. Đối với các bên xử lý phụ, áp dụng các biện pháp
riêng của họ (Phụ lục 3).

## 2. Bảo mật

### 2.1 Kiểm soát ra vào vật lý
Trung tâm dữ liệu của nhà cung cấp dịch vụ lưu trữ máy chủ. [CẦN XÁC NHẬN: nhà cung cấp, địa điểm và các biện pháp kiểm soát ra vào của họ; kho mã nguồn nêu
các bản sao lưu Hetzner của máy chủ nhưng không nêu địa điểm.]

### 2.2 Kiểm soát truy cập hệ thống
- Chỉ HTTP/HTTPS (cổng 80/443) có thể truy cập công khai; tất cả các dịch vụ khác chỉ truy cập nội bộ hoặc trên 127.0.0.1.
- Truy cập quản trị (SSH) chỉ qua mạng riêng Tailscale; không có truy cập SSH công khai.
- Người dùng chỉ đăng nhập qua Ryh Identity (OpenID Connect, Authorization Code với PKCE,
  client bảo mật); xác thực đa yếu tố được bắt buộc đối với tất cả các tổ chức khách hàng.
- Bảng điều khiển của Bên vận hành chỉ dành cho người vận hành đã đăng ký và chỉ khi có MFA; mọi truy cập đọc đều được ghi nhật ký.
- Token phiên: 32 byte ngẫu nhiên, trong cơ sở dữ liệu chỉ lưu dưới dạng giá trị băm SHA-256; phiên tối đa 12 giờ.
- Các thông tin bí mật được tiếp nhận qua một trang nhập một lần (chỉ nhập, có hiệu lực 30 phút) và không được hiển thị.

### 2.3 Kiểm soát quyền truy cập dữ liệu
- Phân tách khách hàng (mandant) trong cơ sở dữ liệu bằng Row Level Security (bắt buộc, `FORCE`) trên tất cả các bảng theo khách hàng; khách hàng chỉ được xác định từ
  phiên làm việc.
- Các vai trò cơ sở dữ liệu riêng biệt cho API và Worker với quyền tối thiểu; các chức năng liên khách hàng chỉ dưới dạng các hàm
  `SECURITY DEFINER` đã được kiểm tra, có kiểm tra khách hàng bổ sung (`org_guard`).
- Khái niệm vai trò và quyền hạn theo từng tổ chức (owner, admin, sender, viewer, vai trò tự định nghĩa không mở rộng quyền; được
  bảo đảm bằng trigger cơ sở dữ liệu).
- Các kiểm thử tự động kiểm tra theo từng phạm vi chức năng rằng không thể truy cập các mã định danh của bên khác.

### 2.4 Kiểm soát phân tách
Lưu trữ dữ liệu đa khách hàng với RLS (xem 2.3); các lần chạy kiểm thử và phát triển trên cơ sở dữ liệu dùng một lần, không trên
dữ liệu thực tế.

### 2.5 Bút danh hóa và tối thiểu hóa dữ liệu
- Danh sách chặn chỉ lưu dưới dạng giá trị băm SHA-256 của tổ chức và địa chỉ.
- “Quên liên hệ” thay thế địa chỉ trong lịch sử gửi thư bằng bút danh.
- Địa chỉ IP chỉ được lưu rút gọn (/24, /48) trong nhật ký; khi đo lường lượt mở/nhấp, không lưu IP và User-Agent trong cơ sở dữ liệu.
- Không có nhật ký truy cập của máy chủ web và máy chủ ứng dụng.
- AI: che địa chỉ email, số điện thoại, mã định danh tương tự IBAN và các dãy số dài trước khi chuyển dữ liệu
  (tối thiểu hóa, không phải ẩn danh hóa).

## 3. Tính toàn vẹn

- Mã hóa đường truyền: HTTPS với chứng chỉ được quản lý tự động, HSTS (1 năm, bao gồm tên miền phụ); kết nối máy chủ thư
  và IMAP có kiểm tra TLS qua mạng riêng.
- Mã hóa các thông tin bí mật được lưu trữ (khóa của nhà cung cấp, hộp thư đi cho việc thu hồi/gửi theo lịch) bằng AES-256-GCM,
  gắn với bản ghi dữ liệu.
- Token dùng một lần (lời mời, Double-Opt-in, hủy đăng ký, đo lường) được lưu dưới dạng HMAC hoặc chỉ dưới dạng giá trị băm.
- Nhật ký (`ccm.audit`) chỉ cho phép bổ sung và được bảo vệ bằng chuỗi băm SHA-256; các lần chạy lưu trữ không thay đổi nhật ký này.
- Dữ liệu đầu vào được kiểm tra; HTML được làm sạch; Content-Security-Policy nghiêm ngặt không cho phép nguồn bên ngoài; webmail không tải
  hình ảnh bên ngoài.
- Tệp đính kèm được quét vi-rút (dịch vụ ClamAV cục bộ).
- Các lệnh gọi API có thao tác ghi yêu cầu một tiêu đề yêu cầu riêng (bảo vệ CSRF).

## 4. Tính sẵn sàng và khả năng chống chịu

- Sao lưu cơ sở dữ liệu hằng ngày (03:17 UTC), lưu giữ 14 ngày; sao lưu trước mỗi lần cập nhật, 30 ngày; tổng kiểm tra cho từng tệp;
  thư mục sao lưu chỉ root mới đọc được.
- Kiểm tra khôi phục tự động hằng tuần trên một cơ sở dữ liệu dùng một lần.
- Bản sao bên ngoài được mã hóa (AES-256, dẫn xuất khóa PBKDF2) **đã được chuẩn bị**, nhưng chỉ hoạt động khi có
  đích được cấu hình. [CẦN XÁC NHẬN: đích sao lưu bên ngoài có đang hoạt động không? Khuyến nghị INBETRIEBNAHME E6: Hetzner Storage Box.]
- Các bản sao lưu bổ sung toàn bộ máy chủ tại nhà cung cấp dịch vụ lưu trữ máy chủ. [CẦN XÁC NHẬN: đã kích hoạt chưa, thời gian lưu giữ.]
- Kiểm tra tình trạng các dịch vụ, tín hiệu hoạt động của Worker, sự kiện vận hành không chứa nội dung.
- Khôi phục về trạng thái trước đó theo từng commit (rollback), di chuyển cơ sở dữ liệu theo hướng bổ sung, kiểm thử trước mỗi lần triển khai.
- Bảo vệ gửi thư: giới hạn theo ngày, tháng, giờ và giới hạn khởi động, cơ chế dừng khẩn cấp tự động khi tỷ lệ thư bị trả lại hoặc
  khiếu nại cao, phân bổ công bằng giữa các tổ chức.
- Không cam kết số liệu về tính sẵn sàng (xem `sla`). Đối với máy chủ thư riêng dự kiến, áp dụng các giá trị mục tiêu
  RPO 24 h / RTO 4 h (chưa đi vào hoạt động).

## 5. Quy trình kiểm tra định kỳ

- Tích hợp liên tục ở mỗi lần push (kiểm thử với cơ sở dữ liệu, Shellcheck, kiểm tra cấu hình, tìm kiếm thông tin bí mật).
- Kiểm thử tự động trước mỗi lần triển khai (hiện có 426 kiểm thử, bao phủ toàn bộ 527 thao tác API) và kiểm tra hợp đồng.
- Các bản di chuyển cơ sở dữ liệu mới được kiểm tra trước trên một bản sao của trạng thái đang vận hành.
- Kiểm tra bảo mật nội bộ đối với toàn bộ hệ thống với các chỉnh sửa được lập hồ sơ. [CHƯA XÁC ĐỊNH: kiểm thử xâm nhập bên ngoài – chưa
  thực hiện.]

## 6. Thiết lập mặc định thân thiện với quyền riêng tư

Gửi thư ra bên ngoài bị khóa cho đến khi được phê duyệt; tiếp thị tắt; AI tắt ở ba cấp (Bên vận hành, gói dịch vụ, chủ sở hữu); đo lường lượt mở/nhấp
tắt; đăng ký đóng; chuyển tiếp ra bên ngoài tắt; hình ảnh bên ngoài bị chặn; không có nhật ký truy cập.

## 7. Xóa dữ liệu

Xem Phương án lưu trữ và xóa dữ liệu (`retention`): thời hạn tự động đối với phiên làm việc, token, tệp đính kèm bản nháp, thùng rác, dữ liệu đo lường thô,
đăng ký; chính sách lưu trữ theo từng tổ chức; Legal Hold.

## 8. Biện pháp tổ chức

- Các vai trò của Bên vận hành (`operator_admin`, `operator_support` và các vai trò khác) với quyền hạn tách biệt; các hành động của Bên vận hành được ghi nhật ký.
- Các phê duyệt gắn với cá nhân (ví dụ gửi thư thực tế, tiếp thị) được lưu kèm họ tên và thời điểm.
- [CHƯA XÁC ĐỊNH: lập hồ sơ bằng văn bản về cam kết bảo mật, đào tạo, quy trình khẩn cấp và xử lý sự cố,
  rà soát quyền hạn.]

## 9. Không cam kết / chưa xác định

- [CHƯA XÁC ĐỊNH: mã hóa ổ lưu trữ hoặc cơ sở dữ liệu ở trạng thái lưu trữ – chưa có dẫn chứng trong kho mã nguồn.]
- [CHƯA XÁC ĐỊNH: địa điểm và chứng nhận của trung tâm dữ liệu.]
- Bên vận hành không có chứng nhận nào (ISO 27001, SOC 2 hoặc tương tự).
