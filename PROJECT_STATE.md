# Hiện trạng dự án

| Hạng mục | Trạng thái |
| --- | --- |
| Level hiện tại | **L2.4.3 — Perception-aware Generation · Chờ Technical Advisor review và Muse AI kiểm thử WebUI** |
| L0 | Đã khởi tạo repo và tài liệu tại commit `7b6b256` |
| Đặc tả L1 | Đã nhận và ghi thành [đặc tả L1](specs/L1-roleplay-foundation.md) |
| Thiết kế L1 | Nem đã duyệt thiết kế, tiêu chí nghiệm thu và tech stack |
| Triển khai Engine | Đã triển khai vòng lặp 1-1, chỉnh System Prompt, Context Inspector theo lớp, lưu phiên SQLite và Golden Baseline JSON |
| Kiểm thử offline | 29 ca Pytest đạt. Build TypeScript/Vite và kiểm tra Chromium với provider giả lập đã đạt |
| Kiểm chứng với Gemma | Nem đã trực tiếp nhập vai 1-1 với cả ba NPC. Thay đổi estimator được kiểm chứng offline |
| Nghiệm thu L1 | Nem đã duyệt chất lượng của cả ba NPC, thiết lập Golden Baseline và chấp nhận cấu trúc module tại `31baf1b`. Xem [kết quả nghiệm thu](acceptance/L1-roleplay-foundation.md) |
| Đóng băng L1 | Tag `l1-baseline`, commit `5268520`, phiên bản `0.1.2` |
| L2.1 | Advisor đã review và chấp nhận implementation tại `b3619ca`. 41 ca Pytest, build frontend và kiểm tra Chromium đạt. Xem [đặc tả L2.1](specs/L2.1-multi-character-session.md) và [kết quả kiểm thử](acceptance/L2.1-multi-character-session.md) |
| L2.2 | Đã review kỹ thuật và playtest Gemma tại `22026a3`. Nem ghi nhận Batch phân biệt tính cách NPC, thường để mỗi NPC nói một lần và còn ít tương tác trực tiếp giữa NPC. Giữ bản Batch để so sánh. Xem [đặc tả](specs/L2.2-batch-generation.md) và [kết quả kiểm thử](acceptance/L2.2-batch-generation.md) |
| L2.3 | Thiết kế tại `897c574`, implementation tại `6644ce4`. Nem đã trực tiếp playtest Gemma và nghiệm thu Sequential. Đã lưu baseline nghiên cứu cục bộ cho Round được nghiệm thu. Xem [đặc tả](specs/L2.3-sequential-generation.md) và [kết quả nghiệm thu](acceptance/L2.3-sequential-generation.md) |
| L2.4.1 | Advisor đã review và chấp nhận implementation tại `21956c1`. 105 ca Pytest, frontend build và Chromium offline đạt. Xem [đặc tả](specs/L2.4.1-event-visibility.md) và [kết quả kiểm thử](acceptance/L2.4.1-event-visibility.md) |
| L2.4.2 | Technical Advisor và Muse AI nghiệm thu tại `0ccf544`. Muse báo 38/38 WebUI, 92/92 kiểm tra bổ sung và 109/109 hồi quy đạt. Commit `ee38ab0` sửa lỗi import và xác minh trên Python 3.12 và 3.14. Xem [đặc tả](specs/L2.4.2-character-context-isolation.md) và [báo cáo QA](acceptance/L2.4.2-character-context-isolation.md) |
| L2.4.3 | Thiết kế tại `f395b0f`. Đã triển khai Isolated Sequential, gán Observer qua WebUI và bảo vệ payload, Event và snapshot ở Player View. 116 ca Pytest đạt trên Python 3.12.10 và 3.14.10. Build frontend và Chromium với mock provider đạt. Xem [đặc tả](specs/L2.4.3-perception-aware-generation.md) và [kết quả kiểm thử](acceptance/L2.4.3-perception-aware-generation.md) |

Golden Baseline L1 và baseline nghiên cứu L2.3 được lưu cục bộ.
