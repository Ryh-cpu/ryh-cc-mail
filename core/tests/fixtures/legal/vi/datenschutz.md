---
doc_key: datenschutz
version: 0.1.0
language: vi
status: draft
title: "Thông báo về bảo vệ dữ liệu cá nhân của RyhCC Mail (Trang web và Nền tảng)"
valid_from: null
replaces: null
review_required: true
---

> **DỰ THẢO – cần rà soát pháp lý, chưa có hiệu lực.**
> **Bản dịch chưa được kiểm tra.** Bản tiếng Đức (`docs/legal/de/datenschutz.md`) là bản tham chiếu; nếu có khác biệt, bản tiếng Đức được ưu tiên [CHƯA XÁC ĐỊNH: điều khoản ưu tiên ngôn ngữ cần rà soát].
> Bản dự thảo làm việc, không phải tư vấn pháp lý; không thay thế việc rà soát của luật sư. Mỗi nội dung kỹ thuật đều được dẫn chứng trong
> `docs/legal/ARCHITEKTUR-ABGLEICH.md`.

## 1. Bên kiểm soát dữ liệu cá nhân

Keyperion Germany GmbH, Große Gallusstraße 14, 60311 Frankfurt am Main, Cộng hòa Liên bang Đức; do Giám đốc điều hành
Lars Kurjo đại diện; điện thoại +49 69 94323281; email support@ryh.de. (Nguồn: legal.beryh.com)

## 2. Cán bộ bảo vệ dữ liệu

HeyData GmbH, Schützenstraße 5, 10117 Berlin, datenschutz@heydata.eu (cán bộ bảo vệ dữ liệu bên ngoài).

## 3. Phạm vi áp dụng và vai trò

3.1 Thông báo này áp dụng cho nền tảng RyhCC Mail tại https://ccmail.beryh.com và các trang công khai liên quan.

3.2 Bên vận hành là **Bên kiểm soát dữ liệu cá nhân** đối với: tài khoản người dùng và đăng nhập, phiên làm việc, nhật ký bảo mật và
nhật ký vận hành, hỗ trợ, thanh toán và liên lạc với khách hàng.

3.3 Bên vận hành là **Bên xử lý dữ liệu cá nhân** đối với mọi nội dung mà khách hàng xử lý trên nền tảng (liên hệ,
sự đồng ý, email, chiến dịch, sự kiện, biểu mẫu, thống kê). Khách hàng tương ứng là bên chịu trách nhiệm đối với các nội dung này. Người nhận
các email đó vui lòng gửi câu hỏi trước tiên cho người gửi được nêu trong phần thông tin pháp lý của email (xem Mục 9).

## 4. Truy cập nền tảng

4.1 Khi truy cập, máy chủ xử lý địa chỉ IP của Quý vị vì lý do kỹ thuật cần thiết để thiết lập kết nối. **Không lưu
nhật ký truy cập** (máy chủ web không ghi nhật ký truy cập, máy chủ ứng dụng chạy với `--no-access-log`).

4.2 Ở những nơi lưu trữ địa chỉ IP (nhật ký bảo mật, bằng chứng về sự đồng ý), địa chỉ IP chỉ được lưu ở dạng rút gọn (/24 đối với IPv4, /48 đối với IPv6).

4.3 Cookie: Sau khi đăng nhập, một cookie phiên cần thiết về mặt kỹ thuật (`__Host-ccm`) được thiết lập (§ 25 khoản 2 số 2 TDDDG).
Không có cookie phân tích, quảng cáo hoặc của bên thứ ba và không nhúng tập lệnh, phông chữ hoặc CDN từ bên ngoài
(Content-Security-Policy không cho phép nguồn bên ngoài).

4.4 Cơ sở pháp lý: Điều 6 khoản 1 điểm b GDPR (cung cấp dịch vụ) và điểm f (an ninh vận hành).

## 5. Đăng nhập qua Ryh Identity

5.1 Việc đăng nhập được thực hiện qua Ryh Identity (https://identity.beryh.com), một dịch vụ đăng nhập của Bên vận hành dựa trên
Zitadel (OpenID Connect). Nền tảng nhận một ID-Token đã được xác minh chứa mã định danh, địa chỉ email và trạng thái xác nhận; trình
duyệt không nhận token. Ryh Identity bắt buộc xác thực đa yếu tố đối với tất cả các tổ chức khách hàng.

5.2 Phiên làm việc hết hạn chậm nhất sau 12 giờ và bị xóa sau 2 giờ không hoạt động. Các quy trình đăng nhập được
xóa sau khi hết hạn.

5.3 Cơ sở pháp lý: Điều 6 khoản 1 điểm b và f GDPR.

## 6. Tài khoản người dùng, vai trò và nhật ký bảo mật

6.1 Chúng tôi lưu trữ tư cách thành viên, vai trò và thiết lập của người dùng thuộc một tổ chức.

6.2 Các hành động liên quan đến bảo mật được ghi lại trong một nhật ký chỉ cho phép bổ sung, được bảo vệ bằng chuỗi băm
(người thực hiện, hành động, thời điểm, IP rút gọn). Nội dung email, địa chỉ email và khóa không được lưu trữ tại đó.

6.3 Cơ sở pháp lý: Điều 6 khoản 1 điểm b, c và f GDPR (chứng minh, phòng chống lạm dụng, Điều 5 khoản 2 và Điều 32 GDPR).

## 7. Hỗ trợ

Các yêu cầu hỗ trợ (tiêu đề, nội dung, bối cảnh kỹ thuật, không có tệp) được lưu trữ để xử lý; cơ sở pháp lý
Điều 6 khoản 1 điểm b GDPR. [CHƯA XÁC ĐỊNH: thời hạn xóa yêu cầu hỗ trợ – hệ thống hiện không tự động xóa.]

## 8. Thanh toán

Để thanh toán, dữ liệu về tổ chức và hợp đồng cũng như số liệu sử dụng (ví dụ số email đã gửi mỗi tháng) được
xử lý. Việc kết nối với dịch vụ thanh toán RyhPay đã được chuẩn bị nhưng chưa hoạt động. Cơ sở pháp lý Điều 6
khoản 1 điểm b và c GDPR (lưu trữ theo pháp luật thương mại và thuế).

## 9. Thông tin dành cho người nhận email của khách hàng chúng tôi

9.1 Khách hàng của chúng tôi gửi email và bản tin bằng RyhCC Mail. Khách hàng tương ứng là Bên kiểm soát dữ liệu cá nhân; chúng tôi xử lý
dữ liệu thay mặt khách hàng.

9.2 Hủy đăng ký: Mỗi bản tin đều chứa một đường dẫn hủy đăng ký hiển thị rõ ràng và tiêu đề `List-Unsubscribe` với One-Click (RFC
8058). Việc hủy đăng ký được lưu dưới dạng chặn (chỉ lưu giá trị băm của địa chỉ), có hiệu lực cả sau khi liên hệ bị xóa.

9.3 Xác nhận sự đồng ý (Double-Opt-in): Việc xác nhận được thực hiện trên một trang bằng một cú nhấp chuột rõ ràng (POST), để
các công cụ quét đường dẫn tự động không kích hoạt sự đồng ý.

9.4 Việc đo lường lượt mở/nhấp được tắt theo mặc định. Nếu khách hàng bật chức năng này, sẽ có việc đếm ẩn danh
(`aggregate`) hoặc – chỉ khi có sự đồng ý của người nhận – việc đo lường theo từng người nhận (`per_recipient`). Không lưu
địa chỉ IP và User-Agent. Việc đo lường có thể được chấm dứt tại trang hủy đăng ký.

9.5 Hình ảnh bên ngoài trong giao diện webmail bị chặn.

## 10. Chức năng AI

Các công cụ hỗ trợ AI tùy chọn được tắt theo mặc định và chỉ được thực hiện khi người dùng thao tác rõ ràng. Nếu AI
được kích hoạt, nội dung tác vụ (sau khi che địa chỉ email, số điện thoại, mã định danh tương tự IBAN và các dãy
số dài) được chuyển cho Anthropic PBC (Hoa Kỳ). Chi tiết: Điều kiện bổ sung về AI (`ai_terms`).

## 11. Bên nhận và bên xử lý phụ

Chúng tôi sử dụng các nhà cung cấp dịch vụ lưu trữ máy chủ, gửi email và – nếu được kích hoạt – AI. Danh mục hiện hành có trong tài liệu
`subprocessors`. [CHƯA XÁC ĐỊNH: nhà cung cấp lưu trữ máy chủ và địa điểm cần được Bên vận hành xác nhận.]

## 12. Chuyển dữ liệu sang nước thứ ba

12.1 Gửi email: Resend (trụ sở tại Hoa Kỳ; tên miền gửi thư được thiết lập tại khu vực EU). [CHƯA XÁC ĐỊNH: cơ sở hợp đồng –
xác nhận chứng nhận DPF hoặc Điều khoản hợp đồng tiêu chuẩn.]

12.2 AI (chỉ khi được kích hoạt): Anthropic PBC, Hoa Kỳ. [CHƯA XÁC ĐỊNH: DPA và cơ sở pháp lý cho việc chuyển dữ liệu.]

12.3 Đối với khách hàng ngoài EU (ví dụ Việt Nam), dữ liệu được chuyển cho chính khách hàng; về cơ sở pháp lý, xem AVV.

## 13. Thời hạn lưu trữ

Xem Phương án lưu trữ và xóa dữ liệu (`retention`). Tóm tắt: phiên làm việc tối đa 12 giờ; bản sao lưu 14 ngày (hằng ngày) hoặc
30 ngày (trước khi cập nhật); nhật ký bảo mật hiện không tự động xóa [CHƯA XÁC ĐỊNH: xác định thời hạn].

## 14. Quyền của Quý vị

Quý vị có quyền được biết/truy cập (Điều 15), chỉnh sửa (Điều 16), xóa (Điều 17), hạn chế xử lý (Điều 18),
chuyển dữ liệu (Điều 20) và phản đối (Điều 21 GDPR). Quý vị có thể rút lại sự đồng ý đã đưa ra bất cứ lúc nào, có hiệu lực đối với
tương lai.

## 15. Quyền khiếu nại

Quý vị có thể khiếu nại tới một cơ quan giám sát bảo vệ dữ liệu (Điều 77 GDPR). [CHƯA XÁC ĐỊNH: cơ quan có thẩm quyền chủ trì.]

## 16. Thay đổi

Chúng tôi điều chỉnh thông báo này khi nền tảng thay đổi; mỗi thay đổi sẽ có một phiên bản mới.
