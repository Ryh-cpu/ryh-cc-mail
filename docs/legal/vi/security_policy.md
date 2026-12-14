---
doc_key: security_policy
version: 0.1.0
language: vi
status: draft
title: "Chính sách an ninh và báo cáo lỗ hổng bảo mật – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/security_policy.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý; không thay thế việc rà soát của luật sư.

## 1. Mục đích

Chính sách này mô tả các nguyên tắc an ninh của RyhCC Mail, nghĩa vụ của khách hàng và cách thức báo cáo
lỗ hổng bảo mật. Các biện pháp cụ thể được nêu trong tài liệu các biện pháp kỹ thuật và tổ chức (`tom`).

## 2. Nguyên tắc an ninh

1. Truy cập công khai ở mức tối thiểu: chỉ HTTPS; quản trị chỉ qua mạng riêng.
2. Xác thực mạnh: Ryh Identity với cơ chế xác thực đa yếu tố bắt buộc; không lưu token trong trình duyệt.
3. Phân tách khách hàng trong cơ sở dữ liệu (Row Level Security) và đặc quyền tối thiểu.
4. Mã hóa khi truyền tải (TLS, HSTS) và mã hóa các thông tin bí mật được lưu trữ (AES-256-GCM).
5. Khả năng truy vết: nhật ký được bảo vệ chống chỉnh sửa, không chứa nội dung.
6. Cấu hình mặc định an toàn: gửi thư, tiếp thị, trí tuệ nhân tạo (AI) và đo lường mặc định ở trạng thái tắt.
7. Kiểm thử trước mỗi lần triển khai, khôi phục về trạng thái trước đó, sao lưu hằng ngày kèm kiểm thử khôi phục hằng tuần.

## 3. Nghĩa vụ của khách hàng

1. Phân quyền theo nguyên tắc đặc quyền tối thiểu; loại bỏ ngay các thành viên đã nghỉ việc.
2. Thiết lập các tên miền được phép mời và thời lượng phiên đăng nhập trong phần cài đặt an ninh.
3. Sử dụng chính sách tệp đính kèm (`block_risky`) nếu không cần các loại tệp có rủi ro.
4. Báo cáo ngay khi nghi ngờ tài khoản bị chiếm quyền hoặc dữ liệu bị rò rỉ ({{org_security_contact}} → Bên vận hành).

## 4. Báo cáo lỗ hổng bảo mật

4.1 Kênh báo cáo: [CHƯA XÁC ĐỊNH: Xác định đầu mối liên hệ về an ninh. legal.beryh.com dẫn đến một trang „Sicherheit melden“
(https://legal.beryh.com/sicherheit), nội dung của trang này chưa được xem xét cho bản dự thảo này; chưa công bố địa chỉ
riêng về an ninh.]

4.2 Vui lòng báo cáo: địa chỉ/chức năng bị ảnh hưởng, các bước tái hiện, tác động có thể xảy ra, thông tin liên hệ của bạn.

4.3 Vui lòng không: truy cập dữ liệu của người khác, thay đổi hoặc xóa dữ liệu, tấn công từ chối dịch vụ, tấn công phi kỹ thuật
(social engineering), gửi thư rác, quét hàng loạt tự động.

4.4 Thời gian phản hồi hướng tới (không được cam kết): xác nhận đã nhận trong vòng 3 ngày làm việc, đánh giá ban đầu trong vòng
10 ngày làm việc. [CHƯA XÁC ĐỊNH: Xác nhận các giá trị mục tiêu.]

4.5 Người tuân thủ các quy tắc này và báo cáo lỗ hổng bảo mật một cách bảo mật sẽ không bị Bên vận hành truy cứu về mặt pháp lý.
[CHƯA XÁC ĐỊNH: Rà soát pháp lý cách diễn đạt điều khoản bảo vệ (Safe Harbor).]

## 5. Sự cố an ninh

Đối với các sự cố liên quan đến dữ liệu cá nhân, Bên vận hành thông báo cho khách hàng bị ảnh hưởng theo mục 8 của Hợp đồng xử lý dữ liệu cá nhân. Các thông báo
áp dụng cho toàn tổ chức được hiển thị dưới dạng thông báo hệ thống trên Nền tảng.

## 6. Chứng nhận

Hiện tại Bên vận hành chưa có chứng nhận an ninh nào và chưa có kiểm thử xâm nhập độc lập nào.
