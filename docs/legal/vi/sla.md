---
doc_key: sla
version: 1.0.0
language: vi
status: published
title: "Mô tả dịch vụ và giá trị mục tiêu – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

> Bản tiếng Việt này là bản dịch của bản tiếng Đức. Trong trường hợp có sự khác biệt, bản tiếng Đức được ưu tiên áp dụng.

**Tất cả các giá trị mục tiêu đều là giá trị hướng tới và không được cam kết.** Mức độ sẵn sàng được bảo đảm chỉ được thỏa
thuận khi đã được chứng minh bằng số liệu đo lường.

## 1. Phạm vi dịch vụ

Cung cấp Nền tảng RyhCC Mail tại https://ccmail.beryh.com (giao diện, API, xử lý chạy ngầm, các trang công khai để hủy đăng
ký nhận, đồng ý, biểu mẫu, trung tâm tùy chọn, lưu trữ) cho tổ chức của Khách hàng theo gói dịch vụ đã thỏa thuận.

## 2. Môi trường vận hành

Một máy chủ (ryh-ccmail-01) của Hetzner Online GmbH tại trung tâm dữ liệu Nuremberg (Nürnberg), Cộng hòa Liên bang Đức, gồm cơ
sở dữ liệu, ứng dụng, tiến trình xử lý (worker) và dịch vụ đăng nhập Ryh Identity; gửi thư điện tử qua Resend. Nền tảng hiện
không được thiết kế dự phòng trên nhiều địa điểm.

## 3. Tính sẵn sàng

3.1 Mục tiêu về tính sẵn sàng: Không có mức độ sẵn sàng nào được cam kết; không xác định giá trị phần trăm.

3.2 Các yếu tố phụ thuộc nằm ngoài tầm kiểm soát của Bên vận hành (nhà cung cấp dịch vụ gửi thư, Internet, máy chủ thư của
người nhận) không thuộc phạm vi của mục tiêu.

## 4. Bảo trì

Các bản cập nhật được triển khai sau khi kiểm thử tự động; dữ liệu được sao lưu trước mỗi lần thay đổi cơ sở dữ liệu. Bên vận
hành hướng tới các lần gián đoạn ngắn ngoài giờ làm việc thông thường của Khách hàng; múi giờ của tổ chức là căn cứ xác định
(mặc định Asia/Ho_Chi_Minh). Các đợt bảo trì dài hơn theo kế hoạch được thông báo trước dưới dạng thông báo hệ thống.

## 5. Sao lưu và khôi phục dữ liệu

| Chỉ số | Giá trị mục tiêu (hướng tới) | Cơ sở |
|---|---|---|
| Chu kỳ sao lưu cơ sở dữ liệu | hằng ngày (03:17 UTC) và trước mỗi lần cập nhật | sao lưu tự động, được mã hóa |
| Mất dữ liệu khi có sự cố (RPO) | tối đa 24 giờ | sao lưu hằng ngày |
| Thời gian khôi phục (RTO) | không xác định giá trị mục tiêu | kiểm thử khôi phục hằng tuần chứng minh tính khả thi, không chứng minh thời lượng |
| Thời hạn lưu giữ bản sao lưu | 14 ngày (hằng ngày), 30 ngày (trước khi cập nhật) | nơi lưu trữ hiện là chính máy chủ đó; nơi lưu trữ sao lưu bên ngoài chưa được đưa vào hoạt động |

## 6. Hỗ trợ

| Chủ đề | Giá trị mục tiêu (hướng tới) |
|---|---|
| Kênh | chức năng hỗ trợ trên Nền tảng; thư điện tử support@ryh.de; điện thoại +49 69 94323281; trung tâm trợ giúp https://help.ryh.de |
| Thời gian hỗ trợ | ngày làm việc; không cam kết khung giờ hỗ trợ cố định |
| Xác nhận đã nhận yêu cầu hỗ trợ | 1 ngày làm việc |
| Mục tiêu giải quyết | 3 ngày làm việc |

## 7. Thông tin về sự cố

Sự cố và bảo trì được hiển thị dưới dạng thông báo hệ thống trên Nền tảng; đối với vi phạm dữ liệu cá nhân, áp dụng mục 8
của Hợp đồng xử lý dữ liệu cá nhân (AVV).

## 8. Không có khoản bù trừ dịch vụ

Chừng nào chưa có cam kết về tính sẵn sàng, không phát sinh khoản bù trừ dịch vụ (service credit). Các quyền theo luật định
không bị ảnh hưởng. Các cam kết khác biệt chỉ được đưa ra trong Điều kiện riêng (`special_terms`).
