# Nghiệm thu L1 — Roleplay Foundation

**Trạng thái:** Product Owner đã nghiệm thu L1 và thiết lập Golden Baseline. Toàn bộ 29 ca Pytest, build TypeScript/Vite và kiểm tra Chromium với provider giả lập đã đạt.

## Kiểm thử offline trước khi gọi model

- [x] **Context integrity.** Kiểm tra với nội dung nhiều dòng, khoảng trắng và tiếng Việt. Card, Persona, bối cảnh và các message giữ nguyên văn, đúng vai, đúng thứ tự. Input mới xuất hiện đúng một lần. Payload trong trình xem trùng với request body nhận được bởi provider giả lập.
- [x] **Provider và tham số.** Đổi provider, URL, model, timeout, streaming và tham số được hỗ trợ mà không sửa source. Kiểm tra từng adapter chỉ gửi các trường profile chấp nhận. Mỗi lượt hợp lệ sinh đúng một request.
- [x] **Response và lỗi.** Kiểm tra JSON, streaming thành công, stream bị đứt, lỗi HTTP, payload không hợp lệ và timeout. Lỗi hiện rõ, lịch sử đã lưu được bảo toàn và tổng số request không tăng ngoài thao tác người chơi.
- [x] **Phiên và regenerate.** Chọn từng NPC, lưu phiên độc lập, khởi động lại và mở đúng lịch sử. Regenerate với input và context của lượt cuối chỉ thay phản hồi khi thành công. Regenerate lỗi giữ phản hồi cũ. Kiểm tra gửi đồng thời vào một phiên.
- [x] **Context budget.** Kiểm tra sát ngưỡng và vượt ngưỡng, kể cả khi output và reasoning dùng chung ngân sách. Trường hợp vượt ước lượng không phát request. Lỗi context từ server được chuyển thành thông báo cho người chơi. Không có lượt cắt lịch sử tự động.
- [x] **Golden Baseline.** Chỉ tạo khi Nem xác nhận và nhập nhận xét. Đọc lại snapshot sau khi mở lại ứng dụng. Kiểm tra đủ trường, xuất được tệp JSON, nội dung cũ giữ nguyên qua regenerate hoặc chỉnh prompt. Lưu thêm baseline tạo ID độc lập.
- [x] **Thông tin xác thực.** Dùng khóa giả để kiểm tra chỉ đi qua header outbound. Tìm khóa và hidden reasoning trong frontend, log, lỗi hiển thị, bản lưu phiên, trình xem context và tệp baseline. Các vị trí này phải sạch.
- [x] **Chỉnh prompt và kiểm tra lớp context.** Kiểm tra prompt đã sửa được gửi nguyên văn, Scenario tách riêng, prompt mặc định có thể khôi phục, Inspector đọc payload và từng lớp theo snapshot đã gửi. Lưu baseline rồi sửa prompt và regenerate vẫn giữ nguyên tệp đã phê duyệt. Phiên cũ và payload replay được bảo toàn.
- [x] **Hồi quy estimator.** Kiểm tra hệ số cũ và mới với tiếng Việt, tiếng Anh, Unicode và emoji, tính hợp lệ của hệ số, cấu hình cũ, ngưỡng context và phần dự phòng output/reasoning. Xác nhận payload giữ nguyên từng byte khi đổi hệ số, phiên và regenerate hoạt động, streaming trả số liệu provider và baseline đã phê duyệt giữ nguyên. Kiểm tra thay đổi estimator dùng dữ liệu offline.

## Playtest bằng Gemma tự host

Nem đã trực tiếp kiểm thử chất lượng roleplay 1-1 của cả ba NPC bằng Gemma tự host.

## Product Owner xác nhận

- [x] Nem trực tiếp chơi 1-1 được với cả ba NPC trong ba phiên riêng.
- [x] Ba NPC có cá tính và cách giao tiếp nhận ra được qua tình huống chơi.
- [x] Hội thoại tiếng Việt tự nhiên, nối tiếp đúng những gì đã xảy ra.
- [x] Context quan sát được chứa đủ thông tin model cần cho lượt đã thử.
- [x] Cách engine ghép context và hiển thị phản hồi bảo toàn chất lượng roleplay và quyền chủ động của người chơi.
- [x] Nem đã thiết lập Golden Baseline.

### Nhận xét từ Product Owner

- **Trần Vân Hạ** · Bám sát tính cách và ngữ cảnh, phản ứng tự nhiên với câu hỏi giả định.
- **Nguyễn Ngọc Khánh** · Duy trì lập trường và mục tiêu riêng trước thái độ trái ngược của người chơi.
- **Lê Minh Phúc** · Hiểu sự trêu đùa, linh hoạt phản ứng với input và tình huống.

L1 được đóng băng tại tag `l1-baseline`. Golden Baseline và dữ liệu playtest được lưu cục bộ.
