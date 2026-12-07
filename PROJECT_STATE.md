# Hiện trạng dự án

| Hạng mục | Trạng thái |
| --- | --- |
| Level hiện tại | **L2.1 — Multi-Character Session & Event History · Chờ Advisor review** |
| L0 | Đã khởi tạo repo và tài liệu tại commit `7b6b256` |
| Đặc tả L1 | Đã nhận và ghi thành [đặc tả L1](specs/L1-roleplay-foundation.md) |
| Thiết kế L1 | Nem đã duyệt thiết kế, tiêu chí nghiệm thu và tech stack |
| Triển khai Engine | Đã triển khai vòng lặp 1-1, chỉnh System Prompt, Context Inspector theo lớp, lưu phiên SQLite và Golden Baseline JSON |
| Kiểm thử offline | 29 ca Pytest đạt. Build TypeScript/Vite và kiểm tra Chromium với provider giả lập đã đạt |
| Kiểm chứng với Gemma | Nem đã trực tiếp nhập vai 1-1 với cả ba NPC. Thay đổi estimator được kiểm chứng offline |
| Nghiệm thu L1 | Nem đã duyệt chất lượng của cả ba NPC, thiết lập Golden Baseline và chấp nhận cấu trúc module tại `31baf1b`. Xem [kết quả nghiệm thu](acceptance/L1-roleplay-foundation.md) |
| Đóng băng L1 | Tag `l1-baseline`, commit `5268520`, phiên bản `0.1.2` |
| L2.1 | Nem đồng ý định hướng bốn bảng SQLite bổ sung cho group và giữ persistence L1. [Thiết kế](specs/L2.1-multi-character-session.md) và [tiêu chí nghiệm thu](acceptance/L2.1-multi-character-session.md) được công bố để Advisor review trước khi Nem duyệt triển khai |

Golden Baseline dùng cho nghiệm thu được lưu cục bộ. L2.1 dừng ở bước review schema SQLite và hợp đồng API trước khi triển khai.
