# Nghiệm thu L1 — Roleplay Foundation

**Trạng thái:** 14 ca Pytest và kiểm tra Chromium với provider giả lập đã đạt. Nem đã xác nhận inference và roleplay 1-1 bằng Gemma. Chưa nghiệm thu L1.

## Kiểm thử offline trước khi gọi model

- [x] **Context integrity.** Kiểm tra với nội dung nhiều dòng, khoảng trắng và tiếng Việt. Card, Persona, bối cảnh và các message giữ nguyên văn, đúng vai, đúng thứ tự. Input mới xuất hiện đúng một lần. Payload trong trình xem trùng với request body nhận được bởi provider giả lập.
- [x] **Provider và tham số.** Đổi provider, URL, model, timeout, streaming và tham số được hỗ trợ mà không sửa source. Kiểm tra từng adapter chỉ gửi các trường profile chấp nhận. Mỗi lượt hợp lệ sinh đúng một request.
- [x] **Response và lỗi.** Kiểm tra JSON, streaming thành công, stream bị đứt, lỗi HTTP, payload không hợp lệ và timeout. Lỗi hiện rõ, lịch sử đã lưu được bảo toàn và tổng số request không tăng ngoài thao tác người chơi.
- [x] **Phiên và regenerate.** Chọn từng NPC, lưu phiên độc lập, khởi động lại và mở đúng lịch sử. Regenerate với input và context của lượt cuối chỉ thay phản hồi khi thành công. Regenerate lỗi giữ phản hồi cũ. Kiểm tra gửi đồng thời vào một phiên.
- [x] **Context budget.** Kiểm tra sát ngưỡng và vượt ngưỡng, kể cả khi output và reasoning dùng chung ngân sách. Trường hợp vượt ước lượng không phát request. Lỗi context từ server được chuyển thành thông báo cho người chơi. Không có lượt cắt lịch sử tự động.
- [x] **Golden Baseline.** Chỉ tạo khi Nem xác nhận và nhập nhận xét. Đọc lại snapshot sau khi mở lại ứng dụng. Kiểm tra đủ trường, xuất được tệp JSON, nội dung cũ giữ nguyên qua regenerate hoặc chỉnh prompt. Lưu thêm baseline tạo ID độc lập.
- [x] **Thông tin xác thực.** Dùng khóa giả để kiểm tra chỉ đi qua header outbound. Tìm khóa và hidden reasoning trong frontend, log, lỗi hiển thị, bản lưu phiên, trình xem context và tệp baseline. Các vị trí này phải sạch.
- [x] **Chỉnh prompt và kiểm tra lớp context.** Kiểm tra prompt đã sửa được gửi nguyên văn, Scenario tách riêng, prompt mặc định có thể khôi phục, Inspector đọc payload và từng lớp theo snapshot đã gửi. Lưu baseline rồi sửa prompt và regenerate vẫn giữ nguyên tệp đã phê duyệt. Phiên cũ và payload replay được bảo toàn.

## Playtest bằng Gemma tự host

Sau khi được Nem cho phép và có cấu hình kết nối, xác nhận một lượt mở đầu cho mỗi NPC, payload gửi đi, khả năng hiển thị và các số liệu provider thực sự trả về. Ghi bằng chứng kiểm chứng bằng model thật riêng với kết quả offline.

## Product Owner xác nhận

- [ ] Nem trực tiếp chơi 1-1 được với cả ba NPC trong ba phiên riêng.
- [ ] Ba NPC có cá tính và cách giao tiếp nhận ra được qua tình huống chơi.
- [ ] Hội thoại tiếng Việt tự nhiên, nối tiếp đúng những gì đã xảy ra.
- [ ] Context quan sát được chứa đủ thông tin model cần cho lượt đã thử.
- [ ] Cách engine ghép context và hiển thị phản hồi bảo toàn chất lượng roleplay và quyền chủ động của người chơi.
- [ ] Nem đã phê duyệt ít nhất một Golden Baseline.

Đóng băng L1 sau khi Nem xác nhận các mục nghiệm thu và các vấn đề còn lại đã được xử lý.
