---
doc_key: subprocessors
version: 1.0.0
language: vi
status: published
title: "Bên xử lý phụ (bên xử lý dữ liệu cá nhân thứ cấp) – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

> Bản tiếng Việt này là bản dịch của bản tiếng Đức. Trong trường hợp có sự khác biệt, bản tiếng Đức được ưu tiên áp dụng.

## 1. Giải thích

Danh mục này là Phụ lục 3 của Hợp đồng xử lý dữ liệu cá nhân (AVV). Danh mục liệt kê các nhà cung cấp dịch vụ xử lý hoặc có
thể xử lý dữ liệu cá nhân của khách hàng thay mặt Keyperion Germany GmbH. Trạng thái: **đang hoạt động** = được sử dụng cho dữ
liệu khách hàng; **có điều kiện** = chỉ khi tổ chức tự bật chức năng tương ứng.

## 2. Danh mục

| STT | Nhà cung cấp dịch vụ | Mục đích | Loại dữ liệu | Địa điểm | Cơ sở chuyển dữ liệu | Trạng thái |
|---|---|---|---|---|---|---|
| 1 | Hetzner Online GmbH, Industriestr. 25, 91710 Gunzenhausen, Cộng hòa Liên bang Đức | Lưu trữ máy chủ ryh-ccmail-01 (cơ sở dữ liệu, ứng dụng, dịch vụ đăng nhập Ryh Identity, bản sao lưu) | toàn bộ dữ liệu khách hàng cũng như dữ liệu người dùng và dữ liệu đăng nhập | trung tâm dữ liệu Nuremberg (Nürnberg), Cộng hòa Liên bang Đức | không chuyển dữ liệu sang nước thứ ba | đang hoạt động |
| 2 | Resend, Inc., Hoa Kỳ | Gửi thư điện tử đi, sự kiện chuyển phát và khiếu nại (Webhook), tùy chọn truy xuất thư điện tử đến | địa chỉ người nhận, người gửi, tiêu đề, nội dung, tệp đính kèm, trạng thái chuyển phát | trụ sở doanh nghiệp tại Hoa Kỳ; thư gửi qua tên miền của khách hàng tại khu vực EU (Ireland); thư hệ thống (thư mời, đăng nhập) qua `system.ccmail.beryh.com` tại khu vực Nhật Bản | Thỏa thuận xử lý dữ liệu của Resend, bao gồm Điều khoản hợp đồng tiêu chuẩn của EU; đối với Nhật Bản: quyết định về mức độ bảo vệ tương xứng | đang hoạt động |
| 3 | OpenAI Ireland Ltd., Dublin, Ireland; việc xử lý cũng được thực hiện bởi OpenAI, L.L.C., Hoa Kỳ | Công cụ hỗ trợ AI (soạn thảo, gợi ý trả lời, tóm tắt, dịch thuật và các chức năng khác) theo thao tác của người dùng | văn bản tác vụ, nếu có thì nội dung thư được cho phép, đã được che; không có mã định danh | Ireland, Hoa Kỳ | Điều 44 và các điều tiếp theo của GDPR | có điều kiện (mặc định tắt; chỉ khi tổ chức tự bật AI; hiện không được kích hoạt trên toàn Nền tảng) |

Máy chủ thư riêng cho hộp thư hiện chưa đi vào hoạt động. Trước khi đưa vào hoạt động, danh mục này sẽ được cập nhật dưới
dạng một phiên bản mới.

## 3. Không phải bên xử lý phụ (để làm rõ)

| Dịch vụ | Lý do |
|---|---|
| Ryh Identity (auth.ccmail.beryh.com) | dịch vụ đăng nhập riêng của Bên vận hành (Zitadel), được vận hành trên cùng máy chủ với Nền tảng; không có bên xử lý phụ bổ sung |
| HeyData GmbH | cán bộ bảo vệ dữ liệu bên ngoài, không phải bên xử lý dữ liệu cá nhân |
| Tailscale | mạng quản trị riêng (mã hóa đầu-cuối); xử lý siêu dữ liệu về thiết bị và kết nối, không xử lý dữ liệu khách hàng ở dạng văn bản rõ |
| Máy chủ phân giải DNS công cộng (1.1.1.1, 9.9.9.9, 8.8.8.8) | kiểm tra bản ghi DNS của tên miền khách hàng; chỉ tên miền |
| GitHub, Lovable | mã nguồn, kiểm thử với dữ liệu tổng hợp, xây dựng giao diện; không có dữ liệu khách hàng |
| ClamAV (cục bộ) | quét vi-rút trên máy chủ riêng; chỉ cập nhật chữ ký từ Internet |
| Zoho (của khách hàng) | dịch vụ thư điện tử của khách hàng cho tên miền chính của khách hàng; do khách hàng tự thuê |
| RyhPay | dịch vụ thanh toán; kết nối đã được chuẩn bị, không có lệnh gọi ra bên ngoài; không có dữ liệu liên hệ |

## 4. Thay đổi

Các thay đổi được thông báo trước ít nhất 30 ngày theo mục 6 của AVV. Mỗi thay đổi của danh mục này là một phiên bản mới.
