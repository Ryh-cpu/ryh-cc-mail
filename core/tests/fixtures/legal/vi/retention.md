---
doc_key: retention
version: 0.1.0
language: vi
status: draft
title: "Phương án lưu trữ và xóa dữ liệu – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/retention.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý. Các thời hạn và cơ chế được rút ra từ mã nguồn (vị trí dẫn chứng tại
> `docs/legal/ARCHITEKTUR-ABGLEICH.md`). Ở những nơi chưa triển khai thời hạn, ghi [CHƯA XÁC ĐỊNH].

## 1. Nguyên tắc

1. Dữ liệu chỉ được lưu trữ trong thời gian cần thiết cho mục đích xử lý hoặc để thực hiện nghĩa vụ theo luật định.
2. Với tư cách là Bên kiểm soát dữ liệu cá nhân, khách hàng quyết định việc lưu trữ nội dung của mình thông qua chính sách lưu trữ của tổ chức.
3. Legal Hold của tổ chức ngăn chặn mọi việc xóa vĩnh viễn trong cơ sở dữ liệu cho đến khi được gỡ bỏ.
4. Nhật ký bảo mật (chuỗi băm) không bao giờ bị thay đổi bởi các lần chạy lưu trữ.

## 2. Thời hạn tự động của nền tảng

| Dữ liệu | Thời hạn | Cơ chế |
|---|---|---|
| Phiên làm việc | tối đa 12 giờ kể từ khi đăng nhập (có thể thiết lập ngắn hơn theo từng tổ chức); xóa khi hết hạn hoặc sau 2 giờ không hoạt động | Worker dọn dẹp |
| Quy trình đăng nhập (OIDC) | đến khi hết hạn | Worker dọn dẹp |
| Dữ liệu thô của các lần nhập | đến thời điểm hết hạn của lần nhập, sau đó được làm trống | Worker dọn dẹp |
| Tệp đính kèm bản nháp không được sử dụng | 7 ngày | Worker dọn dẹp |
| Thùng rác (cuộc hội thoại, tin nhắn của chính mình) | {{retention_trash_days}} ngày (1–90, mặc định 30), sau đó bị xóa vĩnh viễn | Worker theo từng tổ chức |
| Tin nhắn đã gửi khi xóa vĩnh viễn | sớm nhất 7 ngày sau lần gửi cuối cùng; nội dung, danh sách địa chỉ, tệp đính kèm bị xóa; dữ liệu vận hành đã bút danh hóa (tác vụ gửi, sự kiện chuyển phát) được giữ lại | Hàm cơ sở dữ liệu |
| Token sự đồng ý (Double-Opt-in) | 90 ngày sau khi sử dụng hoặc hết hạn | Worker |
| Email hệ thống (ví dụ email xác nhận) | 180 ngày sau khi hoàn tất | Worker |
| Sự kiện thô của việc đo lường theo từng người nhận | 90 ngày; bộ đếm tổng hợp được giữ lại | Worker |
| Đăng ký (hiện đang đóng) | thông tin cá nhân bị xóa sau khi xác nhận, các mục bị xóa sau 30 ngày | Worker |
| Dữ liệu đầu vào và đầu ra của AI | không được lưu trữ; chỉ lưu bộ đếm (số lần gọi, token) theo tháng | – |
| Bản sao lưu cơ sở dữ liệu | hằng ngày: 14 ngày; trước khi cập nhật: 30 ngày | Tập lệnh sao lưu |

## 3. Chính sách lưu trữ của tổ chức

| Thiết lập | Tác dụng |
|---|---|
| `mail_years` ({{retention_mail_years}}) | Độ tuổi dữ liệu mà từ đó cuộc hội thoại được lưu trữ hoặc bị xóa |
| `campaign_years` ({{retention_campaign_years}}) | Độ tuổi dữ liệu mà từ đó nội dung của các chiến dịch đã gửi được làm trống (tên, số liệu, bằng chứng gửi được giữ lại) |
| `delete_after` | `never` (mặc định), `archive` hoặc `delete` (vào thùng rác, sau đó xóa vĩnh viễn khi hết thời hạn thùng rác) |
| `legal_hold` | không xóa vĩnh viễn |

Chính sách chạy tối đa một lần mỗi 20 giờ cho mỗi tổ chức; một lần chạy thử cho thấy tác dụng trước. Chỉ chủ sở hữu mới được
thay đổi.

## 4. Xóa dữ liệu theo yêu cầu của chủ thể dữ liệu

“Quên liên hệ” xóa liên hệ bao gồm sự đồng ý, nhóm và token, thay thế địa chỉ trong lịch sử gửi thư
và trong danh sách địa chỉ bằng bút danh, xóa dữ liệu đo lường thô của người nhận và hủy các tác vụ gửi chưa được phân bổ.
Nội dung (tiêu đề/nội dung) của các tin nhắn đã gửi được giữ nguyên. [CHƯA XÁC ĐỊNH: rà soát xem nội dung của các tin nhắn đã gửi
có nêu tên người đó có cần phải xóa thêm hay không.]

## 5. Dữ liệu được lưu trữ lâu dài (cần có lý do)

| Dữ liệu | Hiện tại | Lý do / chưa xác định |
|---|---|---|
| Danh sách chặn (giá trị băm) | không thời hạn | cần thiết để tôn trọng lâu dài việc hủy đăng ký, thư bị trả lại và khiếu nại. [CHƯA XÁC ĐỊNH: xác nhận thời hạn và cơ sở pháp lý] |
| Nhật ký bảo mật | không thời hạn; thiết lập `audit_retention_days` (365–3650) đã được lưu nhưng chưa có hiệu lực | [CHƯA XÁC ĐỊNH: xác định thời hạn và triển khai về mặt kỹ thuật mà không phá vỡ chuỗi băm] |
| Bằng chứng về sự đồng ý | trong thời gian liên hệ còn tồn tại; bị xóa cùng với liên hệ | [CHƯA XÁC ĐỊNH: bằng chứng sau khi rút lại/xóa có thể cần lưu lâu hơn (nghĩa vụ chứng minh, Nghị định 91/2020: tối thiểu 1 năm)] |
| Yêu cầu hỗ trợ | không tự động xóa | [CHƯA XÁC ĐỊNH: thời hạn] |
| Dữ liệu thanh toán, hóa đơn | không tự động xóa | lưu trữ theo pháp luật thương mại và thuế [CHƯA XÁC ĐỊNH: xác nhận thời hạn theo HGB/AO] |
| Dữ liệu gửi và chuyển phát đã bút danh hóa | không thời hạn | phòng chống lạm dụng, cơ chế dừng khẩn cấp, giới hạn [CHƯA XÁC ĐỊNH: thời hạn] |

## 6. Chấm dứt hợp đồng

Sau khi hợp đồng chấm dứt, tổ chức bị kết thúc (trạng thái `ended`, gửi thư bị khóa, phiên làm việc và lời mời bị kết thúc). Việc
xóa vĩnh viễn dữ liệu là một bước riêng, có lập hồ sơ của Bên vận hành sau {{post_contract_deletion_days}} ngày.
[CHƯA XÁC ĐỊNH: xác định thời hạn; quy trình kỹ thuật để xóa hoàn toàn một tổ chức chưa được triển khai thành
chức năng trong kho mã nguồn.]
