---
doc_key: security_policy
version: 1.0.0
language: vi
status: published
title: "Chính sách an ninh và báo cáo lỗ hổng bảo mật – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

> Bản tiếng Việt này là bản dịch của bản tiếng Đức. Trong trường hợp có sự khác biệt, bản tiếng Đức được ưu tiên áp dụng.

## 1. Mục đích

Chính sách này mô tả các nguyên tắc an ninh của RyhCC Mail, nghĩa vụ của khách hàng và cách thức báo cáo lỗ hổng bảo mật.
Các biện pháp cụ thể được nêu trong tài liệu các biện pháp kỹ thuật và tổ chức (`tom`).

## 2. Nguyên tắc an ninh

1. Truy cập công khai ở mức tối thiểu: chỉ HTTPS; việc quản trị chỉ được thực hiện qua mạng riêng.
2. Xác thực mạnh: Ryh Identity với cơ chế xác thực đa yếu tố bắt buộc; không lưu token trong trình duyệt.
3. Phân tách dữ liệu giữa các khách hàng trong cơ sở dữ liệu (Row Level Security) và cấp quyền ở mức tối thiểu.
4. Mã hóa khi truyền tải (TLS, HSTS), mã hóa các thông tin bí mật và dữ liệu đăng nhập được lưu trữ (AES-256-GCM) cũng như
   mã hóa các bản sao lưu.
5. Khả năng truy vết: nhật ký được bảo vệ chống chỉnh sửa, không chứa nội dung.
6. Cấu hình mặc định an toàn: gửi thư, tiếp thị, trí tuệ nhân tạo (AI) và đo lường mặc định ở trạng thái tắt.
7. Kiểm thử trước mỗi lần triển khai, khả năng khôi phục về trạng thái trước đó, sao lưu hằng ngày kèm kiểm thử khôi phục
   hằng tuần.

## 3. Nghĩa vụ của khách hàng

1. Phân quyền theo nguyên tắc đặc quyền tối thiểu; loại bỏ ngay các thành viên đã nghỉ việc.
2. Thiết lập các tên miền được phép mời và thời lượng phiên đăng nhập trong phần cài đặt an ninh.
3. Sử dụng chính sách tệp đính kèm (`block_risky`) nếu không cần các loại tệp có rủi ro.
4. Báo cáo ngay cho Bên vận hành khi nghi ngờ tài khoản bị chiếm quyền hoặc dữ liệu bị rò rỉ (support@keyperion.de, tiêu đề
   „Security“).

## 4. Báo cáo lỗ hổng bảo mật

4.1 Kênh báo cáo: thư điện tử gửi đến support@keyperion.de với tiêu đề „Security“.

4.2 Vui lòng báo cáo: địa chỉ/chức năng bị ảnh hưởng, các bước tái hiện, tác động có thể xảy ra, thông tin liên hệ của bạn.

4.3 Vui lòng không: truy cập dữ liệu của người khác, thay đổi hoặc xóa dữ liệu, tấn công từ chối dịch vụ, tấn công phi kỹ
thuật (social engineering), gửi thư rác, quét hàng loạt tự động.

4.4 Thời gian phản hồi hướng tới (không được cam kết): xác nhận đã nhận trong vòng 3 ngày làm việc, đánh giá ban đầu trong
vòng 10 ngày làm việc.

4.5 Người tuân thủ các quy tắc này và báo cáo lỗ hổng bảo mật một cách bảo mật sẽ không bị Bên vận hành truy cứu về mặt
pháp lý.

## 5. Sự cố an ninh

Đối với các sự cố liên quan đến dữ liệu cá nhân, Bên vận hành thông báo cho khách hàng bị ảnh hưởng theo mục 8 của Hợp đồng
xử lý dữ liệu cá nhân (AVV). Các thông báo áp dụng cho toàn tổ chức được hiển thị dưới dạng thông báo hệ thống trên Nền tảng.

## 6. Chứng nhận

Hiện tại Bên vận hành chưa có chứng nhận an ninh nào và chưa thực hiện kiểm thử xâm nhập độc lập nào.
