# Hiện trạng dự án

| Hạng mục | Trạng thái |
| --- | --- |
| Level hiện tại | **L2.5 — Comparison & Golden Baseline · Chuẩn bị so sánh** |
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
| L2.4.3 | Technical Advisor chấp nhận implementation tại `e8092fc9f2c2787ec8219e89e60208a4d7426bb5`. Muse AI kiểm thử WebUI độc lập, đạt 4/4 nhóm Test A–D sau khi runtime được đồng bộ. Đã lưu baseline nghiên cứu cục bộ cho Round 4. Xem [đặc tả](specs/L2.4.3-perception-aware-generation.md) và [nghiệm thu kỹ thuật](acceptance/L2.4.3-perception-aware-generation.md) |
| L2.5 | Đã chuẩn bị [thiết kế và test script](specs/L2.5-comparison-golden-baseline.md) cùng [tiêu chí và mẫu báo cáo](acceptance/L2.5-comparison-golden-baseline.md). Hồi quy 116/116, build, smoke Chromium và xuất snapshot qua API mock đạt. Chờ Nem duyệt ngân sách trước khi Muse chạy so sánh live |

Golden Baseline L1 và các baseline nghiên cứu L2.3, L2.4.3 được lưu cục bộ. Trạng thái nghiệm thu chất lượng nhập vai L2.4 của Nem còn chờ xác nhận.

## Backlog

- **Combobox automation:** Muse ghi nhận vấn đề khi thao tác combobox tự động. Smoke Chromium hiện tại thao tác được các bộ chọn chế độ, NPC và Round. Cần thu lại bước tái hiện và trạng thái combobox tại thời điểm lỗi.
