# Hiện trạng dự án

| Hạng mục | Trạng thái |
| --- | --- |
| Level hiện tại | **L3.3.1 — Native OpenRouter Decisions đã triển khai offline · Chờ Technical Advisor source review** |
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
| L2.5 | Muse AI chạy so sánh live theo thiết kế tại `2aecc00`. Tổng 14 lượt gọi gồm 13 snapshot thành công và 1 Batch Round 2 lỗi JSON theo Muse. Nem đã nghiệm thu kết quả và chọn Session C làm Primary Golden Baseline. [Kết quả so sánh và nghiệm thu](acceptance/L2.5-comparison-golden-baseline.md) |
| Đóng băng Level 2 | Tag `l2-baseline` trỏ tới commit nghiệm thu. Session C · Isolated Sequential là Primary Golden Baseline. Session B · Full-context Sequential là Reference Baseline. Session A · Batch là Experimental Baseline |
| L3.1 | Advisor hoàn tất source review tại `f305ed0` và đánh giá QA độc lập của Muse. Test A đạt sau đối chiếu đặc tả, Test B–F đạt. Đã xác minh 7 Decision Snapshot cục bộ. [Đặc tả](specs/L3.1-decision-foundation.md) · [Nghiệm thu kỹ thuật](acceptance/L3.1-decision-foundation.md) |
| L3.2 | Technical Advisor nghiệm thu Stage 3 tại `aeddf2a`. Nem duyệt Generative Assessment P+ làm Decision Baseline nghiên cứu và P− làm Reference Research Baseline. Đã đối chiếu 32/32 contract, 32/32 input đúng ngân sách, 16/16 cặp lặp khớp và 190 test offline đạt. [Đặc tả](specs/L3.2-decision-model-research.md) · [Hồ sơ nghiệm thu](acceptance/L3.2-decision-model-research.md#nghiệm-thu-kỹ-thuật-và-baseline-nghiên-cứu) |
| L3.3.1 | Nem chọn OpenRouter Decisions API làm primary production adapter. Qwen P+ giữ vai trò experimental, không tự động fallback. Helper Qwen Windows đã xác minh offline, smoke đóng tại 0 attempt và 0 grant. Native adapter dùng một state/NPC cho tối đa ba câu, giữ evidence và lỗi từng câu trong Snapshot v3. Grant managed tách khỏi experimental và chặn yêu cầu hard-token cap. Kiểm thử bằng mock provider; chưa xác minh tương thích route bằng live smoke. [Đặc tả](specs/L3.3.1-live-decision-adapter.md) · [Kiểm thử](acceptance/L3.3.1-live-decision-adapter.md) |

Golden Baseline L2 lưu cục bộ tại `.local/golden-baselines/l2-primary-isolated-sequential.json`. Golden Baseline L1 và các baseline nghiên cứu L2.3, L2.4.3, L2.5 giữ nguyên.

## Roadmap đề xuất L3 — Decision & Character Agency

1. **L3.1 — Decision Foundation.** Thiết kế contract, trách nhiệm module, isolation và cách kiểm chứng.
2. **L3.2 — Decision Model Research.** So sánh phương án model bằng dữ liệu thực nghiệm được duyệt. Kiểm chứng ảnh hưởng của Roleplay System Prompt lên chất lượng đánh giá định lượng và giữ chỉ dẫn Decision tách khỏi dữ liệu nhập vai.
3. **L3.3 — Autonomous Speaker Selection.** L3.3.1 ưu tiên OpenRouter Native Decisions Adapter và đánh giá thủ công. L3.3.2 dành cho chọn speaker tự động và ranh giới Scheduler.
4. **L3.4 — Character Intent.** Xác định cách biểu diễn ý định NPC và quan hệ với roleplay.
5. **L3.5 — Autonomous Roleplay Loop.** Nghiên cứu điều phối vòng lặp có ngân sách và điều kiện dừng.

## Backlog

- **Combobox automation.** Giữ quan sát của Muse về thao tác tự động với combobox. Cần ghi lại bộ chọn, trạng thái và bước tái hiện, gồm trường hợp sau reload.
- **JSON trùng trong Decision Inspector.** Đối chiếu quan sát của Muse để xác định phần JSON lặp do hiển thị hay do dữ liệu. Session QA đã đối chiếu có 7 snapshot với 7 ID riêng.
- **Snapshot dropdown.** Ghi nhận quan sát của Muse về danh sách snapshot. Cần bước tái hiện khi chọn NPC/Round và tải danh sách sau reload để xác định hành vi cần sửa.
- **Structured Output Reliability:** Đánh giá độ ổn định của contract JSON Batch sau lỗi validation ở Round 2 của bài so sánh.
- **Failed Generation Diagnostics:** Xem xét cách ghi dữ liệu chẩn đoán cho lượt thất bại để đối chiếu nguyên nhân và usage mà vẫn bảo vệ context riêng tư.
- **Context Serialization Overhead:** Đo thêm ảnh hưởng của độ dài hội thoại, metadata và UUID trên cùng dữ liệu nguồn trước khi quyết định tối ưu.
- **Output Observer Awareness:** Đánh giá việc cung cấp cho NPC tập Observer dự kiến của Event đầu ra.
- **Logit-based Assessment.** Kiểm tra post-sampling probabilities với candidate grammar và sampler được kiểm soát.
- **Dedicated Decision Scoring Endpoint.** Lấy logits trước sampling theo danh sách token ID trên worker nghiên cứu.
- **Position bias và label bias.** Đo ảnh hưởng của thứ tự và phép gán nhãn cho cùng lựa chọn.
- **Calibration và benchmark mở rộng.** Dùng dữ liệu đa dạng hơn và tập giữ lại có nhãn tham chiếu.
- **Decision latency.** Đo với context dài và nhiều NPC trước khi đặt giới hạn vận hành.
- **Dedicated Decision Model.** Giữ phương án nghiên cứu model định lượng chuyên dụng.
