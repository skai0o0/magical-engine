# Nhật ký quyết định

## D-001 · Cổng remote model inference

**Trạng thái:** Product Owner quy định ở L0 và thay thế bằng D-002 ở L1.

Magical Engine dùng OpenRouter làm cổng duy nhất cho remote model inference và dùng chung biến môi trường `OPENROUTER_API_KEY`. Quyết định này thống nhất cách truy cập các nhà cung cấp model và tránh yêu cầu thêm tài khoản hoặc API key khi chưa được phê duyệt.

Lựa chọn model sẽ được xem xét theo yêu cầu của Level cần inference. Mọi lượt chạy live cần mục đích, phạm vi và ngân sách được Product Owner duyệt.

## D-002 · Inference độc lập với provider

**Trạng thái:** Product Owner quy định trong yêu cầu L1.

Magical Engine hỗ trợ OpenRouter và máy chủ OpenAI-compatible qua một interface nhỏ. Thông tin kết nối, model và tham số inference có thể cấu hình bên ngoài source. Thông tin xác thực được giữ phía server hoặc trong cấu hình cục bộ. Lỗi inference được thông báo cho người chơi, giữ nguyên lựa chọn provider và model.

## D-003 · Tech stack chính thức

**Trạng thái:** Product Owner đã duyệt cho L1.

- Backend dùng Python 3.12 trở lên, FastAPI, Uvicorn, Pydantic và HTTPX. Kiểm thử bằng Pytest.
- Frontend local dùng TypeScript, Vite, HTML và CSS. Giao tiếp với backend qua API.
- Phiên và lịch sử dùng SQLite qua `sqlite3`. Character Card, User Persona, World Definition và Golden Baseline dùng JSON. Mỗi baseline được phê duyệt có tệp riêng và chỉ được tạo mới.
- Engine Core độc lập với FastAPI và frontend. Provider adapter độc lập với Core, hỗ trợ inference bất đồng bộ và streaming. Route handlers xử lý giao tiếp HTTP.

Giữ stack trong phạm vi L1. Tauri, Rust và các phương án phát hành desktop hoặc mobile chỉ được xem xét khi Level tương ứng có nhu cầu.
