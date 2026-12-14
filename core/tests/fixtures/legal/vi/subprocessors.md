---
doc_key: subprocessors
version: 0.1.0
language: vi
status: draft
title: "Bên xử lý phụ (bên xử lý dữ liệu cá nhân thứ cấp) – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/subprocessors.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý. Phụ lục 3 của AVV. Phân tích chi tiết kèm vị trí dẫn chứng:
> `docs/legal/UNTERAUFTRAGSVERARBEITER.md`.

## 1. Giải thích

Danh mục dưới đây liệt kê các nhà cung cấp dịch vụ xử lý hoặc có thể xử lý dữ liệu cá nhân của khách hàng thay mặt Keyperion
Germany GmbH. Trạng thái: **đang hoạt động** = được sử dụng cho dữ liệu khách hàng; **có điều kiện** = chỉ khi khách hàng kích hoạt chức năng;
**dự kiến** = đã kết nối hoặc đã lên kế hoạch, hiện chưa hoạt động.

## 2. Danh mục

| STT | Nhà cung cấp dịch vụ | Mục đích | Loại dữ liệu | Địa điểm | Cơ sở chuyển dữ liệu | Trạng thái |
|---|---|---|---|---|---|---|
| 1 | [CẦN XÁC NHẬN: Hetzner (tên doanh nghiệp chính xác)] | Lưu trữ máy chủ ryh-ccmail-01 (cơ sở dữ liệu, ứng dụng, bản sao lưu), sao lưu máy chủ | toàn bộ dữ liệu khách hàng | [CẦN XÁC NHẬN: trung tâm dữ liệu, EU] | trong phạm vi EU/EEA [CẦN XÁC NHẬN] | đang hoạt động |
| 2 | Resend [CHƯA XÁC ĐỊNH: tên doanh nghiệp chính xác, có thể là Resend, Inc., Hoa Kỳ] | Gửi email đi, sự kiện chuyển phát và khiếu nại (Webhook), tùy chọn truy xuất email đến | địa chỉ người nhận, người gửi, tiêu đề, nội dung, tệp đính kèm, trạng thái chuyển phát | trụ sở tại Hoa Kỳ; tên miền gửi thư được thiết lập tại khu vực EU | [CHƯA XÁC ĐỊNH: xác nhận chứng nhận EU-US DPF hoặc SCC Mô-đun 3; ký kết DPA] | đang hoạt động (hiện chỉ với người nhận thử nghiệm) |
| 3 | Anthropic PBC, Hoa Kỳ | Công cụ hỗ trợ AI (soạn thảo, gợi ý trả lời, tóm tắt, dịch thuật và các chức năng khác) theo thao tác của người dùng | nội dung tác vụ, nếu có thì nội dung thư được cho phép, đã được che; không có mã định danh | Hoa Kỳ | [CHƯA XÁC ĐỊNH: DPA, DPF/SCC, Zero Data Retention] | có điều kiện (mặc định tắt; vô hiệu hóa trên toàn hệ thống) |
| 4 | [CẦN XÁC NHẬN: Hetzner Storage Box (tên doanh nghiệp chính xác)] | bản sao lưu bên ngoài được mã hóa | bản sao lưu cơ sở dữ liệu được mã hóa | [CẦN XÁC NHẬN] | trong phạm vi EU [CẦN XÁC NHẬN] | dự kiến |
| 5 | [CHƯA XÁC ĐỊNH: nhà cung cấp máy chủ thư riêng] | Hộp thư, webmail, IMAP/SMTP (Mailcow) | nội dung hộp thư | [CHƯA XÁC ĐỊNH] | [CHƯA XÁC ĐỊNH] | dự kiến (chưa đi vào hoạt động) |

## 3. Không phải bên xử lý phụ (để làm rõ)

| Dịch vụ | Lý do |
|---|---|
| Ryh Identity (identity.beryh.com) | dịch vụ đăng nhập riêng của Bên vận hành (Zitadel, máy chủ ryh-identity-01). [CẦN XÁC NHẬN: nhà cung cấp lưu trữ máy chủ này – có thể là một bên xử lý phụ khác đối với dữ liệu người dùng.] |
| HeyData GmbH | cán bộ bảo vệ dữ liệu bên ngoài, không phải bên xử lý dữ liệu cá nhân |
| Tailscale | mạng quản trị riêng (mã hóa đầu-cuối); xử lý siêu dữ liệu về thiết bị và kết nối, không xử lý dữ liệu khách hàng ở dạng văn bản rõ. [CHƯA XÁC ĐỊNH: phân loại về mặt pháp lý] |
| Máy chủ phân giải DNS công cộng (1.1.1.1, 9.9.9.9, 8.8.8.8) | kiểm tra bản ghi DNS của tên miền khách hàng; chỉ tên miền |
| GitHub, Lovable | mã nguồn, kiểm thử với dữ liệu tổng hợp, xây dựng giao diện; không có dữ liệu khách hàng |
| ClamAV (cục bộ) | quét vi-rút trên máy chủ riêng; chỉ cập nhật chữ ký từ Internet |
| Zoho (của khách hàng) | dịch vụ email của khách hàng cho tên miền chính của khách hàng; do khách hàng tự thuê |
| RyhPay | dịch vụ thanh toán; kết nối đã được chuẩn bị, không có lệnh gọi ra bên ngoài; không có dữ liệu liên hệ |

## 4. Thay đổi

Các thay đổi được thông báo theo Điều 6 AVV. Mỗi thay đổi của danh mục này là một phiên bản mới.
