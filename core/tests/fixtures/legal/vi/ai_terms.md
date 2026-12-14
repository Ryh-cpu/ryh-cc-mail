---
doc_key: ai_terms
version: 0.1.0
language: vi
status: draft
title: "Điều kiện bổ sung về trí tuệ nhân tạo (AI) và thông tin về xử lý dữ liệu bằng trí tuệ nhân tạo (AI) – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/ai_terms.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý; không thay thế việc rà soát của luật sư. Tài liệu này được dự kiến là văn bản ràng buộc để
> xác nhận về mặt kỹ thuật (`/legal/ai-data-processing`, phiên bản {{ai_dpa_version}}; hiện tại trong mã nguồn là
> `2026-12-ai-1`). Nếu văn bản thay đổi, phiên bản trong mã nguồn phải được nâng lên để các chủ sở hữu xác nhận lại.

## 1. Phạm vi áp dụng

Các điều kiện này bổ sung cho Điều kiện giao dịch chung và Hợp đồng xử lý dữ liệu cá nhân khi một tổ chức sử dụng các chức năng trí tuệ nhân tạo (AI) của RyhCC Mail.

## 2. Kích hoạt

Các chức năng trí tuệ nhân tạo (AI) mặc định ở trạng thái tắt. Các chức năng này chỉ khả dụng khi (1) Bên vận hành đã kích hoạt chúng trên toàn hệ thống,
(2) gói dịch vụ bao gồm chúng và (3) chủ sở hữu của tổ chức bật chúng và xác nhận văn bản này ở phiên bản hiện hành.
Người xác nhận, thời điểm và phiên bản được lưu trữ. Chủ sở hữu quyết định những chức năng nào được phép,
liệu nội dung thư hiện có có được sử dụng hay không (mặc định: không) và liệu chức năng che dữ liệu có được bật hay không (mặc định: có).

## 3. Chức năng

Soạn thảo từ các ý chính, cải thiện văn bản, đề xuất chủ đề, dự thảo bản tin, hỗ trợ tìm kiếm (không dùng nội dung thư); đề xuất trả lời,
tóm tắt và dịch thư đến (chỉ khi nội dung thư được cho phép sử dụng).

## 4. Xử lý dữ liệu

4.1 Mỗi lần gọi chỉ được thực hiện theo thao tác rõ ràng của một người dùng đã đăng nhập. Không có việc xử lý tự động
chạy ngầm.

4.2 Chỉ văn bản nhiệm vụ (chỉ dẫn, bản nháp, nội dung thư đã được cho phép nếu có) được truyền đi. Trước khi truyền,
địa chỉ thư điện tử, các mã định danh tương tự IBAN, số điện thoại từ 8 chữ số và dãy số từ 6 chữ số trở lên được thay thế bằng ký tự giữ chỗ
và được khôi phục trong câu trả lời. Tên, địa chỉ và văn bản tự do không được nhận diện; việc che dữ liệu là một biện pháp
giảm thiểu dữ liệu, không phải ẩn danh hóa.

4.3 Không truyền mã định danh người dùng, tổ chức hoặc liên hệ.

4.4 Bên xử lý dữ liệu cá nhân phụ: Anthropic PBC (Hoa Kỳ), Messages API. Việc xử lý diễn ra tại Hoa Kỳ. [CHƯA XÁC ĐỊNH: Hợp đồng xử lý dữ liệu (DPA) với Anthropic,
căn cứ chuyển dữ liệu (Khung bảo vệ quyền riêng tư dữ liệu EU-Hoa Kỳ hoặc Điều khoản hợp đồng mẫu), các tùy chọn lưu trú dữ liệu.]

4.5 Lưu trữ: RyhCC Mail không lưu trữ dữ liệu đầu vào cũng như đầu ra, kể cả trong nhật ký; chỉ lưu trữ chức năng,
kết quả, số lượng token, mô hình và số lần che dữ liệu. Tại nhà cung cấp, nếu không có thỏa thuận riêng, áp dụng
thời hạn lưu trữ tiêu chuẩn của nhà cung cấp đó (ví dụ để giám sát lạm dụng). [CHƯA XÁC ĐỊNH: Thỏa thuận không lưu giữ dữ liệu (Zero Data Retention) với Anthropic.]

4.6 Không huấn luyện: Theo các điều kiện thương mại của nhà cung cấp, dữ liệu đầu vào và đầu ra qua API mặc định không được sử dụng để
huấn luyện. [CHƯA XÁC ĐỊNH: yêu cầu xác nhận bằng văn bản.] Bên vận hành không sử dụng dữ liệu khách hàng để huấn luyện.

## 5. Kết quả

5.1 Kết quả do trí tuệ nhân tạo (AI) tạo ra là các đề xuất. Không có gì được tự động gửi, lưu hoặc thay đổi. Người dùng kiểm tra từng
kết quả trước khi sử dụng.

5.2 Kết quả có thể sai sót, không đầy đủ hoặc không phù hợp. Các chỉ dẫn được chèn lén trong nội dung thư được xử lý như
dữ liệu; không thể bảo vệ hoàn toàn.

## 6. Nghĩa vụ của Khách hàng

1. Không đưa các loại dữ liệu cá nhân đặc biệt và dữ liệu bí mật của bên thứ ba vào các lần gọi trí tuệ nhân tạo (AI) khi không có
   căn cứ pháp lý.
2. Kiểm tra kết quả trước khi gửi và chịu trách nhiệm về kết quả đó.
3. Thực hiện các nghĩa vụ thông tin của chính mình (thông báo về bảo vệ dữ liệu cá nhân, thông báo về việc có sự hỗ trợ của trí tuệ nhân tạo (AI) nếu cần).
4. Hướng dẫn nhân viên về việc sử dụng trí tuệ nhân tạo (AI) (xem Điều 4 Đạo luật AI của EU (EU) 2024/1689).

## 7. Phân loại theo Đạo luật AI của EU (EU) 2024/1689

Các chức năng là chức năng hỗ trợ soạn thảo văn bản và không phải là ứng dụng có rủi ro cao. Nghĩa vụ minh bạch theo Điều 50
được áp dụng từ ngày 2 tháng 8 năm 2026. [CHƯA XÁC ĐỊNH: Rà soát liệu Bên vận hành được coi là nhà cung cấp hay bên triển khai theo nghĩa của Điều 50,
liệu có cần gắn nhãn có thể đọc được bằng máy đối với văn bản do trí tuệ nhân tạo (AI) tạo ra (Điều 50 khoản 2) hay không và những sửa đổi nào của
Quy định Omnibus (EU) 2026/1744 được áp dụng.]

## 8. Hạn mức và giới hạn

Hạn mức token hằng tháng cho mỗi tổ chức theo gói dịch vụ (nếu gói dịch vụ không quy định giá trị: 200.000 token), giới hạn tần suất cho mỗi người dùng, giới hạn thời gian
cho mỗi lần gọi. Khi đạt hạn mức, các lần gọi trí tuệ nhân tạo (AI) bị khóa đến hết tháng.

## 9. Tắt chức năng

Chủ sở hữu có thể tắt trí tuệ nhân tạo (AI) bất cứ lúc nào. Bên vận hành có thể tắt ngay trí tuệ nhân tạo (AI) trên toàn hệ thống (ví dụ khi có sự cố an ninh
hoặc khi căn cứ hợp đồng với nhà cung cấp không còn).

## 10. Trách nhiệm bồi thường

Áp dụng các quy định về trách nhiệm trong Điều kiện giao dịch chung. Bên vận hành không bảo đảm tính chính xác hoặc tính phù hợp của kết quả do trí tuệ nhân tạo (AI) tạo ra.
