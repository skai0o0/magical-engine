# Quy tắc làm việc dành cho AI agents

## Clean-room development

Chỉ dùng yêu cầu và tài liệu Nem cung cấp trực tiếp cho Magical Engine. Giữ dự án trong thư mục và Git repository riêng. Không tìm kiếm, đọc, clone hoặc tái sử dụng codebase, lịch sử hội thoại, đặc tả, danh sách agent hay kiến trúc của dự án roleplay tiền nhiệm. Không mang quyết định kỹ thuật từ dự án khác sang hoặc sửa đổi, xóa bất kỳ dự án cũ nào.

## Vai trò

- **Product Owner — Nem.** Định hướng sản phẩm, cung cấp yêu cầu cho từng Level, phê duyệt thiết kế và quyết định kiến trúc quan trọng, trực tiếp nghiệm thu trải nghiệm và quyết định thời điểm chuyển Level.
- **Lead Developer — Work.** Phân tích, thiết kế, trực tiếp triển khai, quản lý source code và tài liệu, kiểm thử, debug và bảo toàn tính nhất quán của kiến trúc. Lead Developer phải hiểu codebase và chịu trách nhiệm về mọi thay đổi cuối cùng.
- **Specialist Engineer — Codex.** Hỗ trợ có chủ đích khi cần điều tra lỗi khó, truy vết nguyên nhân, phân tích sâu một phần codebase, kiểm tra độc lập, sửa lỗi có tiêu chí rõ ràng hoặc phân tích hiệu năng và tính đúng đắn. Lead Developer giới hạn phạm vi và kiểm tra kết quả. Không mặc định giao việc cho agent hoặc giao toàn bộ Level hay kiến trúc cho Codex.

## Yêu cầu mới và nghiệm thu

- Đọc [hiện trạng dự án](PROJECT_STATE.md) và [nguyên tắc kiến trúc](ARCHITECTURE_PRINCIPLES.md) trước khi triển khai.
- Xác định phạm vi và phân biệt yêu cầu bắt buộc với đề xuất kỹ thuật. Nêu điểm chưa rõ có thể ảnh hưởng đến kiến trúc, trình bày đánh đổi giữa các phương án khả thi và chờ phê duyệt theo quy trình của Level. Nêu rõ các giả định.
- Chỉ tạo đặc tả trong `specs/` và tiêu chí nghiệm thu trong `acceptance/` khi Level tương ứng bắt đầu. Cập nhật hiện trạng và ghi các quyết định kỹ thuật quan trọng sau khi được phê duyệt.
- Khi báo cáo, nêu thay đổi đã thực hiện, bằng chứng kiểm chứng, giới hạn, vấn đề còn lại và các quyết định tự đưa ra. Ghi riêng nghiệm thu kỹ thuật từ Advisor và QA độc lập. Chỉ ghi nhận Product Owner nghiệm thu chất lượng nhập vai khi Product Owner trực tiếp xác nhận.

## Quy trình Git và bàn giao

GitHub là nguồn tham chiếu chung giữa Product Owner, Advisor, Work và Codex.

- Mỗi đợt công việc hoàn thành có commit riêng và được push lên GitHub. Quy tắc áp dụng cho thiết kế, đặc tả, nghiên cứu, triển khai, sửa lỗi và kiểm thử.
- Khi đến điểm chờ Product Owner phê duyệt, commit và push toàn bộ kết quả đã hoàn thành trước khi dừng.
- Giữ commit theo phạm vi của từng đợt công việc. Không gộp nhiều milestone vào cùng một commit.
- Mỗi lần bàn giao phải báo cáo commit SHA và đường dẫn GitHub để mọi người review cùng một phiên bản.
- Không force push, sửa lịch sử đã công bố hoặc thay đổi các baseline tag đã được nghiệm thu.
- Kiểm tra nội dung được đưa vào commit để giữ thông tin xác thực và dữ liệu playtest riêng tư ở máy cục bộ.

### Bàn giao WebUI cho Muse AI

1. Build frontend từ checkout của commit sẽ review bằng `npm run build` trong `frontend/`.
2. Dừng backend cũ và khởi động lại từ checkout đó. Xác minh đúng tiến trình đang lắng nghe trên cổng QA.
3. Kiểm tra runtime tại URL Muse sẽ dùng. Đối chiếu frontend assets do trang thực tế tải với bản build và API contract đang phục vụ qua OpenAPI. Ghi SHA, URL và dấu hiệu đã kiểm tra khi bàn giao.
4. Chạy smoke test luồng liên quan với mock provider trước khi chuyển QA. Nếu runtime lệch commit, đồng bộ và xác minh lại trước khi dùng kết quả QA để đánh giá source.
