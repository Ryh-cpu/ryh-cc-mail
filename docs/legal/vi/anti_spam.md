---
doc_key: anti_spam
version: 0.1.0
language: vi
status: draft
title: "Chính sách chống thư rác – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/anti_spam.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý; không thay thế việc rà soát của luật sư. Các lưu ý theo quốc gia là bản tóm tắt, không phải
> trình bày đầy đủ (nguồn tại `docs/legal/QUELLEN.md`).

## 1. Nguyên tắc

Khách hàng chỉ gửi thư điện tử quảng cáo (bản tin, chiến dịch, tự động hóa mang tính quảng cáo) đến những người nhận đã đưa ra sự đồng ý rõ ràng
từ trước hoặc những người nhận mà một ngoại lệ theo luật định được chứng minh là áp dụng. Về mặt kỹ thuật, Nền tảng yêu cầu phải có
sự đồng ý đã được đưa ra đối với bản tin; trách nhiệm pháp lý vẫn thuộc về Khách hàng.

## 2. Sự đồng ý và bằng chứng

2.1 Quy trình được khuyến nghị là xác nhận đồng ý hai bước (double opt-in): Nền tảng gửi một thư xác nhận; sự đồng ý chỉ có hiệu lực sau khi
được xác nhận rõ ràng trên trang xác nhận (nhấp chuột, không chỉ đơn thuần truy cập đường liên kết).

2.2 Đối với mỗi sự đồng ý, các thông tin sau được lưu trữ: thời điểm, phương thức (`double_opt_in`, `form`, `imported_evidence`), phiên bản của
văn bản đồng ý, địa chỉ IP rút gọn và bằng chứng. Bản ghi mới nhất của mỗi liên hệ là bản ghi có giá trị quyết định.

2.3 Sự đồng ý được ghi nhận thủ công hoặc được nhập (`form`, `imported_evidence`) chỉ được chấp nhận nếu Khách hàng có
bằng chứng đáng tin cậy (ví dụ biểu mẫu có chữ ký, nhật ký của hệ thống trước đó) và nêu rõ nơi lưu giữ bằng chứng đó.
Sau khi hủy đăng ký nhận, sự đồng ý chỉ có thể được khôi phục thông qua việc chính người đó thực hiện lại xác nhận đồng ý hai bước (double opt-in).

2.4 Nếu địa chỉ của một liên hệ thay đổi, sự đồng ý được coi là đã bị rút lại.

## 3. Thông tin bắt buộc trong mỗi thư điện tử quảng cáo

1. Người gửi có thể nhận biết được và thông tin pháp lý đầy đủ của Khách hàng (tên doanh nghiệp và địa chỉ; nếu thiếu các thông tin này thì không
   chiến dịch nào được khởi chạy).
2. Đường liên kết hủy đăng ký nhận hiển thị rõ bằng ngôn ngữ của thư (en/de/vi) và tiêu đề `List-Unsubscribe` với chức năng một lần nhấp (One-Click, RFC 8058).
3. Không có chủ đề gây nhầm lẫn, không có tiêu đề thư bị che giấu.

## 4. Hủy đăng ký nhận và danh sách chặn

Việc hủy đăng ký nhận có hiệu lực ngay lập tức và vĩnh viễn; được lưu dưới dạng giá trị băm và vẫn tồn tại sau khi liên hệ bị xóa. Thư bị trả lại cứng
(hard bounce) và khiếu nại sẽ chặn địa chỉ; địa chỉ đó không thể được bỏ chặn.

## 5. Vệ sinh danh sách và giá trị giới hạn

1. Không sử dụng danh sách mua hoặc danh sách của bên khác (xem `aup`).
2. Ngưỡng cảnh báo: tỷ lệ thư bị trả lại 2 % (nghiêm trọng 4 %), tỷ lệ khiếu nại 0,05 % (nghiêm trọng 0,08 %).
3. Cơ chế dừng khẩn cấp tự động: Nếu tỷ lệ thư bị trả lại trong 7 ngày gần nhất đạt 4 % hoặc tỷ lệ khiếu nại đạt 0,08 % (từ 50 thư điện tử
   đã gửi), việc gửi thư của tổ chức sẽ bị tạm dừng cho đến khi Bên vận hành cho phép gửi lại.
4. Các tổ chức mới bắt đầu với các cấp độ khởi động (warm-up) (khởi đầu 150 thư điện tử mỗi ngày).

## 6. Lưu ý theo quốc gia (bản tóm tắt)

| Pháp luật | Nghĩa vụ cốt lõi | Thực hiện trên Nền tảng |
|---|---|---|
| Đức – § 7 UWG | sự đồng ý rõ ràng từ trước, kể cả trong quan hệ B2B; ngoại lệ đối với khách hàng hiện hữu chỉ khi đáp ứng tất cả các điều kiện của § 7 khoản 3 UWG (thông báo khi thu thập và trong mỗi thư) | Bắt buộc có sự đồng ý; về mặt kỹ thuật **không** có ngoại lệ dành cho khách hàng hiện hữu |
| EU – GDPR / TDDDG § 25 | căn cứ pháp lý; sự đồng ý đối với việc truy cập thiết bị đầu cuối (ví dụ điểm ảnh theo dõi) | Đo lường mặc định tắt; đo lường theo từng người nhận chỉ khi có sự đồng ý |
| Việt Nam – Nghị định 91/2020/NĐ-CP; PDPL Điều 28 | sự đồng ý trước; gắn nhãn „[QC]“ hoặc „[AD]“ ở đầu chủ đề; tối đa 3 thư điện tử quảng cáo cho mỗi người nhận trong 24 giờ, trừ khi có thỏa thuận khác; thông tin người gửi (tên, điện thoại, thư điện tử, địa chỉ, trang web) đặt trước phần hủy đăng ký nhận; lưu giữ bằng chứng tối thiểu 1 năm | [CHƯA XÁC ĐỊNH: Về mặt kỹ thuật còn thiếu việc gắn nhãn trong chủ đề, giới hạn tần suất và số điện thoại/trang web trong phần thông tin người gửi – xem MARKETING-PRUEFUNG] |
| Hoa Kỳ – CAN-SPAM | không có tiêu đề thư/chủ đề gây nhầm lẫn, gắn nhãn là quảng cáo, địa chỉ bưu chính, thực hiện hủy đăng ký nhận trong vòng 10 ngày làm việc và duy trì chức năng trong 30 ngày | Thông tin pháp lý có địa chỉ, hủy đăng ký nhận ngay lập tức |
| Canada – CASL | sự đồng ý rõ ràng hoặc (có thời hạn) mặc nhiên, nhận diện, hủy đăng ký nhận trong vòng 10 ngày làm việc | Bắt buộc có sự đồng ý, hủy đăng ký nhận ngay lập tức |

[CHƯA XÁC ĐỊNH: Các thông tin về Việt Nam dựa trên nguồn thứ cấp và một bản dịch không chính thức; văn bản thay thế Nghị định
91/2020 đang ở dạng dự thảo.]

## 7. Trách nhiệm

Khách hàng chịu trách nhiệm về tính hợp pháp của việc gửi thư của mình. Vi phạm có thể dẫn đến việc tạm dừng gửi thư và chấm dứt hợp đồng
(`aup` mục 5).
