---
doc_key: pilot_agreement
version: 0.1.0
language: vi
status: draft
title: "Thỏa thuận thí điểm RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/pilot_agreement.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý; không thay thế việc rà soát của luật sư. Mẫu dành cho khách hàng thí điểm SheSlays, có thể sử dụng
> cho các khách hàng thí điểm khác. **[DỰ THẢO – thời hạn 90 ngày, chờ xác nhận]**

**giữa** {{org_name}} ({{org_legal_form}}), {{org_address}}, {{org_country}}, mã định danh {{org_register}}, do
{{org_representative}} đại diện (“Khách hàng thí điểm”)

**và** Keyperion Germany GmbH, Große Gallusstraße 14, 60311 Frankfurt am Main, HRB 143014 (AG Frankfurt am Main), do
Giám đốc điều hành Lars Kurjo đại diện (“Bên vận hành”).

## 1. Đối tượng

1.1 Bên vận hành cung cấp RyhCC Mail cho Khách hàng thí điểm trong một giai đoạn thí điểm nhằm thử nghiệm nền tảng trong hoạt động
kinh doanh (tổ chức `{{org_id}}`, gói dịch vụ {{plan_name}}).

1.2 Giai đoạn thí điểm nhằm mục đích thử nghiệm. Các chức năng có thể thay đổi; không có cam kết nào về tính sẵn sàng hoặc hiệu năng
được đưa ra.

## 2. Thời hạn

2.1 Giai đoạn thí điểm bắt đầu vào ngày {{pilot_start}} và kết thúc vào ngày {{pilot_end}} ({{pilot_duration_days}} ngày).
**[DỰ THẢO – thời hạn 90 ngày, chờ xác nhận]**

2.2 Việc gia hạn hoặc chuyển sang thuê bao cần có thỏa thuận dưới dạng văn bản. Nếu không có thỏa thuận, giai đoạn
thí điểm tự động kết thúc; không phát sinh nghĩa vụ thanh toán.

2.3 Mỗi bên có thể chấm dứt giai đoạn thí điểm bằng văn bản với thời hạn báo trước 14 ngày; quyền chấm dứt ngay lập tức vì
lý do quan trọng không bị ảnh hưởng. [CHƯA XÁC ĐỊNH: xác nhận thời hạn.]

## 3. Thù lao

Giai đoạn thí điểm là {{pilot_fee}}. [CHƯA XÁC ĐỊNH: miễn phí hoặc thù lao riêng; trường hợp có thù lao, áp dụng tương ứng
Điều kiện thuê bao.] Chi phí của bên thứ ba do Khách hàng thí điểm tự thuê (ví dụ tên miền riêng, dịch vụ
email riêng) do Khách hàng thí điểm tự chịu.

## 4. Kích hoạt theo từng giai đoạn

4.1 **Giai đoạn 0 – Thiết lập:** tổ chức đã được tạo, việc gửi thư bị khóa (`locked`). Không có dữ liệu liên hệ thật.

4.2 **Giai đoạn 1 – Thử nghiệm nội bộ:** chỉ gửi thư cho tối đa ba người nhận thử nghiệm do Khách hàng thí điểm chỉ định ({{test_recipients}})
(`internal_only`). Chỉ sử dụng dữ liệu thử nghiệm hoặc dữ liệu của chính mình. Tên miền gửi thư: {{sending_domain}}; địa chỉ trả lời:
{{reply_to}}.

4.3 **Giai đoạn 2 – Dữ liệu thật và gửi thư ra bên ngoài:** chỉ khi đáp ứng tất cả các điều kiện sau:
1. Hợp đồng xử lý dữ liệu cá nhân (`avv`) kèm các phụ lục đã được ký kết;
2. Thông tin pháp lý/thông tin người gửi của Khách hàng thí điểm (tên doanh nghiệp, địa chỉ) đã được lưu trên nền tảng;
3. Việc rà soát theo pháp luật bảo vệ dữ liệu cá nhân của Việt Nam đã hoàn tất (đặc biệt là hồ sơ đánh giá tác động chuyển dữ liệu cá nhân ra
   nước ngoài do Khách hàng thí điểm lập, xem `docs/legal/VIETNAM-SHESLAYS.md`);
4. Hợp đồng/DPA với nhà cung cấp dịch vụ gửi thư (Resend) và xác nhận cơ sở pháp lý cho việc chuyển dữ liệu;
5. Đã vượt qua kiểm tra kỹ thuật (chuyển phát, thư bị trả lại, hiển thị trạng thái, kiểm tra khôi phục);
6. Có sự phê duyệt rõ ràng của Bên vận hành (Lars Kurjo), được ghi nhật ký kèm họ tên và thời điểm.

4.4 **Giai đoạn 3 – Bản tin/Tiếp thị:** ngoài ra, sau khi rà soát pháp lý các quy trình thu thập sự đồng ý (GDPR, UWG, Nghị định
91/2020 của Việt Nam và PDPL) và có phê duyệt tiếp thị riêng của Bên vận hành.

4.5 Các chức năng AI và việc đo lường lượt mở/nhấp vẫn tắt trong giai đoạn thí điểm, trừ khi có thỏa thuận khác bằng văn bản;
việc kích hoạt các chức năng này tuân theo `ai_terms` hoặc cơ sở pháp lý theo `anti_spam`.

## 5. Nghĩa vụ của Khách hàng thí điểm

1. Sử dụng theo Điều khoản chung, Chính sách sử dụng và Chính sách chống thư rác.
2. Trong Giai đoạn 0 và 1, không sử dụng dữ liệu cá nhân của bên thứ ba, ngoại trừ những người nhận thử nghiệm đã được chỉ định và biết về việc này.
3. Phản hồi về lỗi và đề xuất cải tiến; Bên vận hành được phép sử dụng các phản hồi không chứa dữ liệu cá nhân để tiếp tục
   phát triển.
4. Chỉ định người liên hệ: {{org_contact}}, {{org_contact_email}}.

## 6. Dịch vụ của Bên vận hành

Thiết lập tổ chức, tạo tài khoản trong Ryh Identity với yêu cầu bắt buộc MFA, thiết lập tên miền gửi thư, hỗ trợ
thiết lập, hỗ trợ qua nền tảng. Không có cam kết về tính sẵn sàng (`sla` chỉ được coi là mô tả mục tiêu).

## 7. Dữ liệu khi kết thúc giai đoạn thí điểm

Khách hàng thí điểm có thể xuất dữ liệu của mình cho đến khi kết thúc. Nếu giai đoạn thí điểm không chuyển sang thuê bao,
tổ chức sẽ bị kết thúc và dữ liệu sẽ bị xóa sau {{post_contract_deletion_days}} ngày (AVV Điều 10). Dữ liệu thử nghiệm có thể
được xóa ngay theo yêu cầu.

## 8. Trách nhiệm bồi thường

Đối với giai đoạn thí điểm miễn phí, Bên vận hành chỉ chịu trách nhiệm đối với lỗi cố ý và lỗi vô ý nghiêm trọng, trường hợp xâm phạm tính mạng, thân thể
hoặc sức khỏe, theo Luật về trách nhiệm sản phẩm (Produkthaftungsgesetz) cũng như theo Điều 82 GDPR. [CHƯA XÁC ĐỊNH: rà soát tính hợp lệ của việc giới hạn trong quan hệ B2B và trong trường hợp
giai đoạn thí điểm có thù lao.]

## 9. Bảo mật thông tin

Hai bên giữ bí mật các thông tin về giai đoạn thí điểm và nền tảng. Bên vận hành chỉ được nêu tên Khách hàng thí điểm
làm khách hàng tham chiếu khi có sự đồng ý của Khách hàng thí điểm.

## 10. Điều khoản cuối cùng

Điều khoản chung được áp dụng bổ sung. Điều kiện riêng: {{special_terms_ref}}. Bản {{governing_language}} là bản có giá trị quyết định
[CHƯA XÁC ĐỊNH: rà soát điều khoản thứ tự ưu tiên]; bản tiếng Việt là bản dịch chưa được kiểm tra. Cơ quan tài phán
{{jurisdiction}} [CHƯA XÁC ĐỊNH].

| Khách hàng thí điểm | Bên vận hành |
|---|---|
| {{org_name}} | Keyperion Germany GmbH |
| {{signatory_name}}, {{signatory_role}} | {{operator_signatory_name}}, {{operator_signatory_role}} |
| {{contract_place}}, {{contract_date}} | {{contract_place}}, {{contract_date}} |
