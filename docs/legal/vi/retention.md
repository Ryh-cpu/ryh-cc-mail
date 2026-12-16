---
doc_key: retention
version: 1.0.0
language: vi
status: published
title: "Phương án lưu trữ và xóa dữ liệu – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

> Bản tiếng Việt này là bản dịch của bản tiếng Đức. Trong trường hợp có sự khác biệt, bản tiếng Đức được ưu tiên áp dụng.

## 1. Nguyên tắc

1. Dữ liệu chỉ được lưu trữ trong thời gian cần thiết cho mục đích xử lý hoặc để thực hiện nghĩa vụ theo luật định.
2. Với tư cách là Bên kiểm soát dữ liệu cá nhân, khách hàng quyết định việc lưu trữ nội dung của mình thông qua chính sách lưu
   trữ của tổ chức.
3. Chế độ tạm giữ pháp lý (Legal Hold) của tổ chức ngăn chặn mọi việc xóa vĩnh viễn trong cơ sở dữ liệu cho đến khi được gỡ
   bỏ.
4. Nhật ký bảo mật (chuỗi băm) không bao giờ bị thay đổi bởi các lần chạy chính sách lưu trữ.

## 2. Thời hạn tự động của Nền tảng

| Dữ liệu | Thời hạn | Cơ chế |
|---|---|---|
| Phiên làm việc | tối đa 12 giờ kể từ khi đăng nhập (có thể thiết lập ngắn hơn theo từng tổ chức); xóa khi hết hạn hoặc sau 2 giờ không hoạt động | dọn dẹp tự động |
| Quy trình đăng nhập (OIDC) | đến khi hết hạn | dọn dẹp tự động |
| Dữ liệu thô của các lần nhập dữ liệu | đến thời điểm hết hạn của lần nhập, sau đó được làm trống | dọn dẹp tự động |
| Tệp đính kèm không được sử dụng của các tin nhắn chưa gửi | 7 ngày | dọn dẹp tự động |
| Thùng rác (cuộc hội thoại, tin nhắn của chính mình) | 30 ngày (mặc định; có thể thiết lập theo từng tổ chức từ 1–90 ngày), sau đó bị xóa vĩnh viễn | dọn dẹp tự động theo từng tổ chức |
| Tin nhắn đã gửi khi xóa vĩnh viễn | sớm nhất 7 ngày sau lần gửi cuối cùng; nội dung, danh sách địa chỉ, tệp đính kèm bị xóa; dữ liệu vận hành đã được bút danh hóa (tác vụ gửi, sự kiện chuyển phát) được giữ lại | chức năng xóa của cơ sở dữ liệu |
| Token xác nhận sự đồng ý (Double-Opt-in) | 90 ngày sau khi sử dụng hoặc hết hạn | dọn dẹp tự động |
| Thư hệ thống (ví dụ thư xác nhận) | 180 ngày sau khi hoàn tất | dọn dẹp tự động |
| Sự kiện thô của việc đo lường theo từng người nhận | 90 ngày; bộ đếm tổng hợp được giữ lại | dọn dẹp tự động |
| Đăng ký tài khoản (hiện đang đóng) | thông tin cá nhân bị xóa sau khi xác nhận, các mục bị xóa sau 30 ngày | dọn dẹp tự động |
| Dữ liệu đầu vào và đầu ra của AI | không được lưu trữ; chỉ lưu bộ đếm (số lần gọi, token) theo tháng | – |
| Bản sao lưu cơ sở dữ liệu (được mã hóa; nơi lưu trữ hiện là chính máy chủ đó) | hằng ngày: 14 ngày; trước khi cập nhật: 30 ngày | sao lưu tự động |

## 3. Chính sách lưu trữ của tổ chức

| Thiết lập | Tác dụng |
|---|---|
| `mail_years` | Độ tuổi dữ liệu mà từ đó cuộc hội thoại được lưu trữ hoặc bị xóa |
| `campaign_years` | Độ tuổi dữ liệu mà từ đó nội dung của các chiến dịch đã gửi được làm trống (tên, số liệu, bằng chứng gửi được giữ lại) |
| `delete_after` | `never` (mặc định), `archive` hoặc `delete` (vào thùng rác, sau đó xóa vĩnh viễn khi hết thời hạn thùng rác) |
| `legal_hold` | không xóa vĩnh viễn |

Chính sách chạy tối đa một lần mỗi 20 giờ cho mỗi tổ chức; một lần chạy thử cho thấy trước tác dụng. Chỉ chủ sở hữu tổ chức
mới được thay đổi chính sách.

## 4. Xóa dữ liệu theo yêu cầu của chủ thể dữ liệu

Chức năng „Quên liên hệ“ xóa liên hệ bao gồm sự đồng ý, nhóm và token, thay thế địa chỉ trong lịch sử gửi thư và trong danh
sách địa chỉ bằng bút danh, xóa dữ liệu đo lường thô của người nhận và hủy các tác vụ gửi chưa được phân bổ. Nội dung (tiêu
đề/nội dung) của các tin nhắn đã gửi được giữ nguyên.

## 5. Dữ liệu được lưu trữ lâu dài

| Dữ liệu | Hiện tại | Lý do |
|---|---|---|
| Danh sách chặn (giá trị băm) | không thời hạn | cần thiết để tôn trọng lâu dài việc hủy đăng ký nhận, thư bị trả lại và khiếu nại |
| Nhật ký bảo mật | hiện tại không thời hạn | chứng minh và phòng chống lạm dụng; hiện chưa xác định thời hạn xóa |
| Bằng chứng về sự đồng ý | trong thời gian liên hệ còn tồn tại; bị xóa cùng với liên hệ | chứng minh sự đồng ý |
| Yêu cầu hỗ trợ | không tự động xóa; xóa theo yêu cầu | xử lý và bảo đảm khả năng truy vết các yêu cầu |
| Dữ liệu thanh toán, hóa đơn | theo thời hạn luật định của HGB/AO (tối đa 10 năm) | nghĩa vụ lưu trữ theo pháp luật thương mại và thuế |
| Dữ liệu gửi và chuyển phát đã được bút danh hóa | không thời hạn | phòng chống lạm dụng, cơ chế dừng khẩn cấp, giới hạn gửi thư |

## 6. Chấm dứt hợp đồng

Sau khi hợp đồng chấm dứt, tổ chức bị kết thúc (trạng thái `ended`, việc gửi thư bị khóa, phiên làm việc và lời mời bị kết
thúc). Việc xóa vĩnh viễn dữ liệu là một bước công việc riêng, được lập hồ sơ, do Bên vận hành thực hiện 30 ngày sau khi hợp
đồng chấm dứt.
