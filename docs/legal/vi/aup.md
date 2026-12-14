---
doc_key: aup
version: 0.1.0
language: vi
status: draft
title: "Quy định sử dụng (Acceptable Use Policy) – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/aup.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý; không thay thế việc rà soát của luật sư.

## 1. Mục đích

Quy định này bảo vệ người nhận, các khách hàng khác, khả năng chuyển phát thư của hạ tầng dùng chung và Bên vận hành. Quy định này
là một phần của hợp đồng với {{org_name}}.

## 2. Nội dung bị cấm

Khách hàng không gửi, lưu trữ hoặc công bố bằng RyhCC Mail các nội dung
1. vi phạm pháp luật hiện hành (Đức, EU cũng như quốc gia nơi có trụ sở và quốc gia của người nhận, ví dụ Việt Nam);
2. cấu thành lừa đảo giả mạo (phishing), gian lận, mạo danh hoặc thông tin người gửi gây nhầm lẫn;
3. chứa phần mềm độc hại, tệp đính kèm độc hại hoặc đường liên kết dẫn đến những thứ đó;
4. xâm phạm quyền của bên thứ ba (quyền tác giả, quyền đối với nhãn hiệu, quyền nhân thân);
5. chứa nội dung thù hận, bạo lực, hình ảnh lạm dụng tình dục hoặc nội dung gây nguy hại cho trẻ vị thành niên;
6. quảng cáo cờ bạc, sản phẩm tài chính, dược phẩm hoặc hàng hóa chịu sự quản lý khác mà không đáp ứng các nghĩa vụ
   áp dụng cho những hàng hóa đó.

## 3. Hành vi gửi thư bị cấm

1. Thư điện tử quảng cáo không có sự đồng ý cần thiết hoặc không thuộc ngoại lệ theo luật định (xem `anti_spam`).
2. Danh sách địa chỉ được mua, thuê, trao đổi hoặc thu thập bằng cách quét dữ liệu (scraping).
3. Che giấu người gửi, giả mạo tiêu đề thư, dòng chủ đề gây nhầm lẫn.
4. Gửi thư đến bẫy thư rác (spam trap), địa chỉ chức năng không có liên quan hoặc địa chỉ đoán mò.
5. Lách các giới hạn của Nền tảng (ví dụ phân chia cho nhiều tổ chức, lách danh sách chặn, cơ chế dừng khẩn cấp,
   các cấp độ khởi động (warm-up) hoặc giới hạn hằng ngày).

## 4. Hành vi sử dụng Nền tảng bị cấm

1. Kiểm thử bảo mật, kiểm thử tải hoặc dò tìm lỗ hổng mà không có sự chấp thuận trước (xem `security_policy`).
2. Truy cập hoặc tìm cách truy cập dữ liệu của tổ chức khác.
3. Chia sẻ dữ liệu đăng nhập, lách cơ chế xác thực đa yếu tố.
4. Truy vấn hàng loạt tự động ngoài các giao diện đã được mô tả.
5. Xử lý các loại dữ liệu cá nhân đặc biệt (Điều 9 GDPR) hoặc dữ liệu cá nhân nhạy cảm (Điều 2 PDPL Việt Nam) mà không có
   thỏa thuận riêng.
6. Sử dụng các chức năng trí tuệ nhân tạo (AI) để tạo ra nội dung trái pháp luật hoặc lừa dối.

## 5. Thực thi

1. Thực thi bằng kỹ thuật, bao gồm kiểm tra sự đồng ý trước mỗi lần gửi bản tin, danh sách chặn, giới hạn gửi thư,
   cơ chế dừng khẩn cấp tự động và quét virus.
2. Khi có vi phạm, Bên vận hành có thể khóa nội dung, tạm dừng việc gửi thư (tạm dừng tổ chức), thu hồi chức năng hoặc
   chấm dứt hợp đồng vì lý do quan trọng. Bên vận hành lựa chọn biện pháp phù hợp ít hạn chế nhất và thông báo cho Khách hàng, trong phạm vi được phép.
3. Các nghĩa vụ báo cáo theo luật định của Bên vận hành không bị ảnh hưởng.

## 6. Báo cáo vi phạm

Vi phạm có thể được báo cáo theo tài liệu `abuse_reporting`.
