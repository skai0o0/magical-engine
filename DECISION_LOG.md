# Nhật ký quyết định

## D-001 · Cổng remote model inference

**Trạng thái:** Product Owner quy định trong yêu cầu L0.

Magical Engine dùng OpenRouter làm cổng duy nhất cho remote model inference và dùng chung biến môi trường `OPENROUTER_API_KEY`. Quyết định này thống nhất cách truy cập các nhà cung cấp model và tránh yêu cầu thêm tài khoản hoặc API key khi chưa được phê duyệt.

Lựa chọn model sẽ được xem xét theo yêu cầu của Level cần inference. Mọi lượt chạy live cần mục đích, phạm vi và ngân sách được Product Owner duyệt.
