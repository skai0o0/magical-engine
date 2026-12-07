# Nguyên tắc phát triển và kiến trúc

## Phát triển theo Level

L1–L9 có mục tiêu, phạm vi, đặc tả và tiêu chí nghiệm thu riêng. Product Owner cung cấp yêu cầu cho Level hiện tại. Lead Developer phân tích và đề xuất thiết kế kỹ thuật. Product Owner phê duyệt thiết kế trước khi triển khai. Lead Developer triển khai, kiểm thử kỹ thuật và kiểm tra hồi quy. Product Owner trực tiếp sử dụng và nghiệm thu. Lead Developer xử lý các vấn đề còn lại rồi đóng băng milestone đã nghiệm thu. Level tiếp theo bắt đầu khi Product Owner yêu cầu.

## Nguyên tắc kỹ thuật

- **Simplicity First.** Dùng phương án đơn giản nhất đáp ứng yêu cầu hiện tại. Chỉ thêm độ phức tạp khi có lý do kỹ thuật hoặc sản phẩm cụ thể. Giữ thay đổi trong phạm vi Level hiện tại và tránh abstraction cho nhu cầu giả định.
- **Quality Preservation.** Bảo toàn năng lực và chất lượng đã được nghiệm thu. Xử lý mọi suy giảm trải nghiệm do thành phần mới gây ra trước khi tiếp tục.
- **Product Intent Over Implementation.** Đánh giá thay đổi dựa trên trải nghiệm Product Owner yêu cầu. Code chạy và test pass là một phần của bằng chứng nghiệm thu.
- **Evidence Over Assumption.** Báo cáo riêng từng trạng thái: đã triển khai, đã kiểm thử offline, đã kiểm chứng bằng model thật, đã được Product Owner nghiệm thu hoặc chưa kiểm chứng. Mock, fixture, placeholder và heuristic chỉ cung cấp bằng chứng cho phạm vi kiểm thử tương ứng.
- **Context Integrity.** Bảo toàn dữ liệu cần thiết cho hành vi của AI xuyên suốt quá trình xử lý. Chỉ tóm tắt, cắt bỏ hoặc chuyển đổi dữ liệu khi đã hiểu tác động. Ghi rõ lý do cho mỗi giới hạn context.
- **Justified Architecture.** Chọn ngôn ngữ, framework, cơ sở dữ liệu, schema, model, thuật toán, inference pipeline và cách tổ chức agent khi yêu cầu hiện tại đặt ra nhu cầu cụ thể. Trình bày các đánh đổi và xin phê duyệt cho quyết định kiến trúc quan trọng.

## Inference và chi phí

- Hỗ trợ OpenRouter và máy chủ OpenAI-compatible qua interface inference nhỏ. Cấu hình provider, endpoint, model và tham số từ bên ngoài source. Chỉ gửi tham số phù hợp với provider được chọn.
- Giữ thông tin xác thực phía server hoặc trong cấu hình cục bộ. Trong trường hợp lỗi, giữ nguyên lựa chọn provider và để người chơi quyết định có gửi lại hay không.
- Chỉ cố định lựa chọn model khi yêu cầu quy định.
- Ưu tiên kiểm thử offline, mock và kiểm thử xác định cho chức năng có thể xác minh bằng các cách đó.
- Chỉ chạy live inference trong phạm vi nhỏ, với mục đích rõ ràng và ngân sách được Product Owner duyệt. Không tự động phát sinh inference tính phí.
- Dùng vài lượt sử dụng thực tế khi chúng đủ để phát hiện vấn đề. Cân đối chi phí, độ phức tạp và thời gian với quy mô dự án cá nhân.
