---
doc_key: sla
version: 0.1.0
language: vi
status: draft
title: "Mô tả dịch vụ và giá trị mục tiêu – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/sla.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý. **Tất cả các giá trị mục tiêu đều là giá trị hướng tới và không được cam kết.** Mức độ sẵn sàng được bảo đảm
> chỉ được thỏa thuận khi đã được chứng minh bằng số liệu đo lường.

## 1. Phạm vi dịch vụ

Cung cấp Nền tảng RyhCC Mail tại https://ccmail.beryh.com (giao diện, API, xử lý chạy ngầm,
các trang công khai để hủy đăng ký nhận, đồng ý, biểu mẫu, trung tâm tùy chọn, lưu trữ) cho {{org_name}} theo gói dịch vụ {{plan_name}}.

## 2. Môi trường vận hành

Một máy chủ (ryh-ccmail-01) gồm cơ sở dữ liệu, ứng dụng và tiến trình xử lý (worker); gửi thư điện tử qua Resend; đăng nhập qua Ryh Identity.
Nền tảng hiện không được thiết kế dự phòng trên nhiều địa điểm. [CẦN XÁC NHẬN: Nhà cung cấp dịch vụ lưu trữ (hosting) và địa điểm.]

## 3. Tính sẵn sàng

3.1 Mục tiêu về tính sẵn sàng: [CHƯA XÁC ĐỊNH: chưa có giá trị cho đến khi có số liệu đo lường. Đề xuất sau ba tháng đo lường.]

3.2 Các yếu tố phụ thuộc nằm ngoài tầm kiểm soát của Bên vận hành (nhà cung cấp dịch vụ gửi thư, dịch vụ đăng nhập khi máy chủ
ryh-identity-01 gặp sự cố, Internet, máy chủ thư của người nhận) không thuộc phạm vi của mục tiêu.

## 4. Bảo trì

Các bản cập nhật được triển khai sau khi kiểm thử tự động; dữ liệu được sao lưu trước mỗi lần thay đổi cơ sở dữ liệu. Hướng tới các lần
gián đoạn ngắn ngoài giờ làm việc chính của Khách hàng ({{support_hours}}); múi giờ của tổ chức (mặc định
Asia/Ho_Chi_Minh). Các đợt bảo trì dài hơn theo kế hoạch được thông báo trước dưới dạng thông báo hệ thống.

## 5. Sao lưu và khôi phục dữ liệu

| Chỉ số | Giá trị mục tiêu (hướng tới) | Cơ sở |
|---|---|---|
| Chu kỳ sao lưu cơ sở dữ liệu | hằng ngày (03:17 UTC) và trước mỗi lần cập nhật | Tập lệnh sao lưu |
| Mất dữ liệu khi có sự cố (RPO) | tối đa 24 giờ | sao lưu hằng ngày |
| Thời gian khôi phục (RTO) | [CHƯA XÁC ĐỊNH] | kiểm thử khôi phục hằng tuần chứng minh tính khả thi, không chứng minh thời lượng |
| Thời hạn lưu giữ bản sao lưu | 14 ngày (hằng ngày), 30 ngày (trước khi cập nhật) | Tập lệnh sao lưu |

## 6. Hỗ trợ

| Chủ đề | Giá trị mục tiêu (hướng tới) |
|---|---|
| Kênh | Chức năng hỗ trợ trên Nền tảng; thư điện tử support@ryh.de ({{support_channel}}) |
| Thời gian hỗ trợ | {{support_hours}} [CHƯA XÁC ĐỊNH] |
| Phản hồi đầu tiên khi có sự cố gửi thư | [CHƯA XÁC ĐỊNH: Đề xuất 1 ngày làm việc] |
| Phản hồi đầu tiên đối với các yêu cầu khác | [CHƯA XÁC ĐỊNH: Đề xuất 3 ngày làm việc] |

## 7. Thông tin về sự cố

Sự cố và bảo trì được hiển thị dưới dạng thông báo hệ thống trên Nền tảng; đối với vi phạm dữ liệu cá nhân, áp dụng mục 8 của Hợp đồng xử lý dữ liệu cá nhân.

## 8. Không có khoản bù trừ dịch vụ

Chừng nào chưa có cam kết về tính sẵn sàng, không phát sinh khoản bù trừ dịch vụ (service credit). Các quyền theo luật định không bị ảnh hưởng.
Các cam kết khác biệt chỉ có trong Điều kiện đặc biệt (`special_terms`).
