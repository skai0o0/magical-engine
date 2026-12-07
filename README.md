# Magical Engine

Magical Engine là một AI-powered Roleplay Engine dành cho các thế giới hư cấu có trạng thái riêng. Người chơi nhập vai và tương tác với các nhân vật có thể tự đưa ra quyết định. Câu chuyện hình thành từ hành động của người chơi, nhân vật và những thay đổi trong thế giới.

Dự án đang ở **L1 — Roleplay Foundation**. Xem [hiện trạng dự án](PROJECT_STATE.md) để biết tiến độ.

- [Tầm nhìn sản phẩm](PRODUCT_VISION.md)
- [Nguyên tắc phát triển và kiến trúc](ARCHITECTURE_PRINCIPLES.md)
- [Quy tắc làm việc dành cho AI agents](AGENTS.md)
- [Nhật ký quyết định](DECISION_LOG.md)
- [Đặc tả L1](specs/L1-roleplay-foundation.md)
- [Nghiệm thu L1](acceptance/L1-roleplay-foundation.md)

## Mở playtest trên Windows

Cần Python 3.12 trở lên và Node.js tương thích với Vite. L1 được kiểm tra với Python 3.14.10 và Node.js 24.19. Nếu chưa có `.venv` và frontend chưa được build, chạy từ thư mục repo:

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
```

Nếu server Gemma dùng API key, đặt `MAGICAL_ENGINE_API_KEY` trong PowerShell sẽ chạy backend. Đoạn sau nhập khóa qua lời nhắc ẩn và giữ nó trong môi trường của shell hiện tại. Bỏ qua thao tác này nếu server không cần khóa.

```powershell
$env:MAGICAL_ENGINE_API_KEY = [System.Net.NetworkCredential]::new(
    '', (Read-Host 'Gemma API key' -AsSecureString)
).Password
```

Nếu chọn OpenRouter, dùng `OPENROUTER_API_KEY` theo cách tương tự. Khởi động backend local:

```powershell
.venv\Scripts\python.exe -m uvicorn magical_engine.api:app --host 127.0.0.1 --port 8000 --no-access-log
```

1. Mở [playtest local](http://127.0.0.1:8000) và chọn **Cấu hình inference**.
2. Chọn **OpenAI-compatible** cho Gemma tự host. Nhập Base URL HTTPS mà server công bố, kèm `/v1` nếu server yêu cầu. Có thể nhập cả URL kết thúc bằng `/chat/completions`. Điền Model ID chính xác và context window thực tế theo cấu hình server.
3. Chọn max output tokens và hệ số ước lượng byte/token. Hệ số mặc định là `3.0`. Dùng `1.0` để quay về cách tính bảo thủ trước đây. Mặc định form compatible gửi giới hạn qua `max_tokens`, có thể đổi sang `max_completion_tokens`. Để trống temperature và top P để dùng mặc định phía provider. Bật streaming, stream usage hoặc reasoning khi server khai báo hỗ trợ. Kiểm tra mục **Max output đã bao gồm reasoning** theo cách server tính ngân sách.
4. Chọn **Triển lãm tháng Mười** và một NPC rồi tạo phiên. Mở **Dữ liệu nhập vai** để chỉnh **System Prompt**, Card, Persona, World Context và Scenario. Chọn **Lưu và áp dụng cho phiên**. **Khôi phục prompt mặc định** điền bản từ `data/system_prompt.txt` vào ô soạn thảo để xem trước khi lưu. Khi gửi một lượt mới, các chỉnh sửa nguồn cũng được lưu trước khi ghép context. Với phiên cũ có bối cảnh gộp đã được chỉnh sửa, nội dung đó được giữ nguyên trong World Context để Nem chủ động tách sang Scenario.
5. Chọn **Xem context** để mở từng lớp nguồn và kích thước UTF-8. Mục **JSON payload** chứa toàn bộ body của request. Inspector hiển thị **Input ước lượng trước inference**, hệ số byte/token, context window và dự phòng output. Số prompt, completion và reasoning token thực tế lấy từ usage của provider khi có.
6. **Tạo lại phản hồi** dùng context gốc của lượt cuối với cấu hình inference đang chọn. Khi thành công, phản hồi mới thay phản hồi cũ trong phiên. Để giữ một lượt làm mốc, chọn **Đánh dấu baseline**, nhập nhận xét và xác nhận **Phê duyệt và lưu**. Mục **Golden Baseline** có liên kết xuất JSON.

Các phiên được tự lưu trong `.local/sessions.sqlite3`. File cấu hình inference nằm ở `.local/inference.json`. Mỗi bản Golden Baseline nằm ở một tệp riêng trong `.local/baselines/`. Raw response trong bản xuất giữ phần văn bản nhân vật và metadata đã chọn. Để giữ hidden reasoning riêng, cấu hình server trả reasoning ở trường tách biệt với văn bản hiển thị.

## Kiểm thử offline

```powershell
$testPath = '.local/pytest-' + [guid]::NewGuid().ToString('N')
.venv\Scripts\python.exe -m pytest -q --basetemp $testPath
npm.cmd --prefix frontend run build
```

Các bài kiểm thử dùng provider giả lập. Đánh giá cá tính của NPC và chất lượng hội thoại tiếng Việt được thực hiện riêng khi Nem chơi bằng Gemma.
