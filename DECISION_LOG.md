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

## D-004 · Hệ số ước lượng context

**Trạng thái:** Product Owner duyệt trước khi đóng băng L1.

Engine ước lượng input bằng `64 + sum(16 + ceil(utf8_bytes / bytes_per_token))`, làm tròn từng message. `bytes_per_token` là số hữu hạn lớn hơn 0, mặc định `3.0` cho cấu hình mới lẫn cấu hình cũ thiếu trường này. Hệ số `1.0` tái tạo phép tính trước đó. Preflight và Context Inspector dùng chung kết quả ước lượng. Token thực tế hiển thị từ usage do provider trả về. Phần dự phòng output, reasoning và payload đến provider giữ nguyên theo profile hiện tại.

## D-005 · Cấu trúc module và dữ liệu NPC sau L1

**Trạng thái:** Product Owner chấp nhận cấu trúc module tại `31baf1b` và duyệt đóng băng L1.

Ở các Level tiếp theo, để các hoạt động tạm thời và mục tiêu ngắn hạn của NPC trong dữ liệu tình huống hoặc trạng thái phù hợp. Hồ sơ nhân vật dành cho đặc điểm ổn định. Đây là bài học từ nghiệm thu, áp dụng khi thiết kế Level tiếp theo.

## D-006 · Persistence của phiên nhóm và Event History

**Trạng thái:** Advisor đã review thiết kế tại `8361759`. Nem duyệt schema bổ sung, hợp đồng API và tiêu chí nghiệm thu L2.1.

Dùng bốn bảng SQLite bổ sung cho phiên nhóm, thành viên, Round và Event. Các bảng L1 tiếp tục phục vụ phiên 1-1. Event dùng ID người nói và vị trí trong Round. Composite FK kiểm tra Round và người nói thuộc cùng Session. Ràng buộc deferred yêu cầu event đầu của người chơi tồn tại khi transaction ghi Round commit. Card và Scenario mặc định của nhóm có dữ liệu riêng để bảo toàn bộ Card L1 đã dùng cho nghiệm thu. Sử dụng fixture offline để kiểm tra nhiều Micro-turn trong L2.1.

## D-007 · Batch Generation và điều kiện commit

**Trạng thái:** Advisor đã review tại `e4b42cb`. Nem duyệt thiết kế, API, persistence, streaming và tiêu chí L2.2.

Mỗi lượt group dùng một request Chat Completions với JSON prompt-only và kiểm tra toàn batch phía server. `max_batch_micro_turns` mặc định 8. Group System Prompt và Batch Protocol hiển thị thành hai lớp độc lập. Điều kiện provider hoàn thành của group là HTTP response đầy đủ và `finish_reason="stop"` với JSON thường, hoặc cả `stop` và `[DONE]` với SSE. Sau kiểm tra hoàn thành và hợp đồng JSON, một transaction ghi Round, Player Event, NPC Events và một Generation Snapshot. UI hiển thị Micro-turn sau khi commit. Giữ hành vi inference L1 và hoãn regenerate của group.

## D-008 · Sequential với Round mở và NPC do người chơi chọn

**Trạng thái:** Nem đã playtest bằng Gemma và nghiệm thu implementation tại `6644ce4`. Thiết kế công bố tại `897c574`.

Phiên nhóm lưu chế độ Batch hoặc Sequential. Sequential mở Round bằng một Player Event, sau đó mỗi lần người chơi chọn NPC gọi đúng một request và lưu một snapshot cùng một NPC Event khi thành công. Context giữ roster đầy đủ, history trước Round, input và các Micro-turn đã commit trong Round mở. Engine dùng speaker đã chọn để gán event, còn model trả lời bằng văn bản thuần. Khóa phiên chia sẻ với Batch. SQLite lưu trạng thái Round và số lần dispatch để mở lại sau restart. Token và latency của Round cộng từ các snapshot thành công đã lưu. Prompt, Card và payload Batch được bảo toàn để phục vụ so sánh.

Giữ cả Batch và Sequential để so sánh sau nghiệm thu. Trong tình huống Nem thử, NPC giữ tính cách riêng, phản ứng với các NPC đã nói trước và có văn phong, biểu cảm tự nhiên hơn Batch. Ba Generation Snapshot và Event History của Round được lưu thành baseline nghiên cứu cục bộ riêng, giữ nguyên Golden Baseline L1. [Kết quả nghiệm thu L2.3](acceptance/L2.3-sequential-generation.md)

## D-009 · Observer theo Event

**Trạng thái:** Triển khai theo phạm vi Nem yêu cầu, thiết kế công bố tại `5477991`.

Lưu Observer trong bảng quan hệ `group_event_observers`, với composite FK ràng buộc Event và người quan sát cùng thuộc một Session. Trigger tạo Observer cho speaker và bảo vệ quan hệ này khi Event còn tồn tại. Event và mọi Observer được ghi cùng transaction. Migration gán toàn bộ thành viên cho Event cũ đúng một lần và giữ nguyên snapshot cũ.

Player view lọc từ Authoritative History. Giao diện debug cho phép kiểm tra lịch sử đầy đủ và Observer. Phiên có Event hạn chế visibility bị chặn trước dispatch cho tới khi có Context Isolation. Event công khai giữ nguyên cách ghép payload của L2.3.

## D-010 · Projection context riêng của NPC

**Trạng thái:** Technical Advisor và Muse AI đã nghiệm thu kỹ thuật implementation tại `0ccf544`. Thiết kế tại `6044225`.

Mỗi projection dùng Card riêng của NPC được chọn, roster công khai gồm ID và tên hiển thị, cùng Group System Prompt, User Persona, World Context và Scenario. Bốn nguồn sau được tạm coi là chung trong playtest. Lịch sử lọc bằng Observer, bỏ Round không có Event được phép thấy và giữ ID nguồn, speaker cùng nội dung nguyên văn ở các Event còn lại.

Messages gồm một `system` chứa nguồn văn bản và một `user` vận chuyển dữ liệu JSON. `speaker_id` trong JSON chỉ người thực sự phát biểu. Player Event chỉ có mặt nếu NPC quan sát được. Projection phục vụ preview có ngân sách ước lượng trong debug. Luồng inference hiện tại giữ nguyên và vẫn chặn phiên có Event riêng tư.

Giữ yêu cầu Python 3.12+. `storage.py` hoãn đánh giá annotation để tránh xung đột tên với `SessionStore.list()`. 109 ca hồi quy đạt trên 3.12.10 và 3.14.10. [Báo cáo QA L2.4.2](acceptance/L2.4.2-character-context-isolation.md)

## D-011 · Sequential dùng context cách ly

**Trạng thái:** Technical Advisor chấp nhận implementation tại `e8092fc9f2c2787ec8219e89e60208a4d7426bb5`. Muse AI kiểm thử WebUI độc lập, đạt 4/4 nhóm test sau khi runtime được đồng bộ. Đây là nghiệm thu kỹ thuật. Trạng thái nghiệm thu chất lượng nhập vai của Nem còn chờ xác nhận.

Lưu `context_mode` trên Group Session với mặc định `full`. Chỉ Sequential được chọn `isolated`. Một Round mở khóa cả hai lựa chọn. Khi Isolated Sequential dispatch, cùng assembler và protocol phục vụ preview và inference. Observer đầu ra được kiểm tra trước dispatch và lưu cùng Event, link Observer và snapshot trong transaction hiện có.

Ngay cả khi Player quan sát NPC Event, snapshot cách ly vẫn chỉ đọc được trong debug vì context đầu vào có thể chứa Card riêng và Event Player chưa quan sát. NDJSON Player View chỉ báo mode ở request, lọc Round ở done và trả `generation: null` cho Event đầu ra bị ẩn. Lịch sử đang hiển thị và inspector được xóa ngay khi rời debug trước khi tải projection của Player. [Đặc tả L2.4.3](specs/L2.4.3-perception-aware-generation.md)

Số lần gọi API áp dụng cho toàn Round. Tổng token và latency trong Player View chỉ cộng các Generation mà Player quan sát được. Debug View cộng toàn bộ Generation đã lưu. Engine dùng Observer đã chọn để ghi NPC Event. Payload hiện chưa cho model biết tập Observer dự kiến của Event đầu ra.

Hai lần QA trước đó thất bại khi runtime đang phục vụ phiên bản lệch với source được review. Sau khi Nem khởi động lại đúng phiên bản, Muse chạy lại cả bốn nhóm kiểm thử và đều đạt. Quy trình bàn giao yêu cầu build frontend, khởi động lại backend, kiểm tra runtime đang phục vụ rồi chạy smoke test trước khi chuyển QA. [Quy trình bàn giao](AGENTS.md) · [Nghiệm thu kỹ thuật](acceptance/L2.4.3-perception-aware-generation.md)

## D-012 · Baseline nghiên cứu từ so sánh L2.5

**Trạng thái:** Kết quả so sánh đã được Nem phê duyệt khi nghiệm thu Level 2. Quyết định Golden Baseline được ghi ở D-013.

Trong bài thử của Muse AI, Sequential có chất lượng tương tác tốt hơn Batch. Full-context Sequential và Isolated Sequential có chất lượng tương đương trong phạm vi quan sát. Isolated Sequential được đề xuất làm **Primary Baseline** cho L3. Full-context Sequential giữ vai trò **Reference Baseline**. Batch giữ vai trò **Experimental Baseline**, gồm lượt Round 2 lỗi JSON do Muse báo. Với mẫu nhỏ, các quan sát này chỉ áp dụng cho bài thử.

Context Isolation giảm byte Card trong bài thử, nhưng prompt tokens của cả Session tăng từ 10.091 lên 11.468. Lịch sử khác nhau giữa hai lần sinh và projection cách ly thêm metadata, gồm UUID. So sánh này không bảo đảm Context Isolation giảm prompt tokens. Giữ nguyên implementation trong L2.5 và ghi các chủ đề theo dõi vào backlog.

Ba baseline nghiên cứu cục bộ lưu Authoritative Event History và 13 snapshot thành công. Số liệu của lượt Batch lỗi còn thiếu raw output, usage, latency và finish reason. [Bảng đối chiếu và phương pháp đo](acceptance/L2.5-comparison-golden-baseline.md)

## D-013 · Nghiệm thu và đóng băng Level 2

Product Owner Nem chính thức phê duyệt kết quả L2.5 và chọn Session C · Isolated Sequential làm Primary Golden Baseline cho Level 2. Bản chính thức lưu cục bộ tại `.local/golden-baselines/l2-primary-isolated-sequential.json`, giữ nguyên 6 Generation Snapshot và Authoritative History của cả hai Round. Bản này ghi nguồn và SHA-256 của baseline nghiên cứu được dùng để đối chiếu.

Giữ Session B · Full-context Sequential làm Reference Baseline và Session A · Batch làm Experimental Baseline, gồm báo cáo lượt Batch lỗi. Golden Baseline L1 và các baseline nghiên cứu giữ nguyên. Đóng băng source bằng annotated tag `l2-baseline`. Chờ đặc tả L3 từ Nem và Technical Advisor. [Nghiệm thu L2.5](acceptance/L2.5-comparison-golden-baseline.md)

## D-014 · Decision Foundation offline

Technical Advisor chấp nhận thiết kế tại `3237624` và Nem phê duyệt triển khai L3.1. Contract giữ Noul trong `[0,1]`, Choice theo đúng tập ID với dung sai `1e-6`, và Score theo ID mức ordinal. Kiểm tra dùng số hữu tỷ từ các giá trị thập phân JSON. Nguồn giá trị của fixture do Engine gắn, gồm `model_assigned_score` hoặc `ordinal`. Xác suất đã hiệu chỉnh dành cho nghiên cứu sau.

Decision tái sử dụng projection khả kiến của một NPC từ L2. Adapter offline nhận projection và câu hỏi. Metadata truy vết nằm riêng trong snapshot. Đánh giá chỉ đọc Event History và Round, với tối đa một lần gọi adapter. Snapshot ghi nguyên tử ở thư mục JSON cục bộ, tách khỏi SQLite và Golden Baseline. Chỉ Authoritative Debug View được xem context, đánh giá hoặc đọc snapshot. Việc chọn model và điều phối tự động thuộc các milestone sau. [Đặc tả L3.1](specs/L3.1-decision-foundation.md)

## D-015 · Nghiệm thu kỹ thuật Decision Foundation

Technical Advisor chấp nhận implementation tại `f305ed056a6e2b653c4647990d02d18deaee0c0c` sau source review và đánh giá QA của Muse. Test A đạt sau đối chiếu đặc tả, Test B–F đạt. Group System Prompt thuộc dữ liệu của `sources.system_prompt`. Character Context Protocol thuộc luồng Roleplay. `trace` nằm riêng trong Decision Snapshot. Báo cáo QA gốc của Muse được giữ nguyên.

Debug trở về Player View sau reload theo chủ ý. Snapshot cục bộ vẫn đọc được khi người vận hành bật lại Debug. Các quan sát JSON trùng, snapshot dropdown và combobox automation vào backlog. L3.2 cần kiểm chứng ảnh hưởng của Roleplay System Prompt lên kết quả định lượng với model thật, giữ chỉ dẫn Decision tách khỏi dữ liệu nhập vai. [Nghiệm thu L3.1](acceptance/L3.1-decision-foundation.md)

## D-016 · Nghiệm thu L3.2 và chọn Decision Baseline nghiên cứu

Technical Advisor nghiệm thu benchmark tại `aeddf2a6f3dc32678ef716d5f7baad09af5fb91d`. Nem phê duyệt lưu Generative Assessment P+ làm Decision Baseline đầu tiên và giữ toàn bộ P− làm Reference Research Baseline. Hai hồ sơ tham chiếu cùng 32 lượt Stage 3, dùng Qwen đã xác minh, lưu cục bộ tại `.local/research-baselines/l3.2-decision/`.

P+ tăng chênh lệch N02 − N01 từ +0,20 lên +0,70 và là biến thể duy nhất có N02 nghiêng về 1 trong fixture này. Mức tăng `ask` ở C03 so với C01 là +0,15 với P+ và +0,05 với P−. P+ đạt `edit < wait` trong C01, còn `ask` vẫn đứng đầu. Cả hai biến thể ghi nhận Score tăng một bậc khi Event khả kiến được thêm vào. P+ có TVD cao hơn khi đảo thứ tự Choice, dùng nhiều token hơn và có latency HTTP trung bình cao hơn khoảng 21,3% trong benchmark. Kết quả đủ để chọn một mốc nghiên cứu ban đầu cho bộ fixture này.

Thiết kế tích hợp sẽ dùng Decision inference profile độc lập với Roleplay inference profile và cấu hình model/provider từ bên ngoài. Tái sử dụng Decision Contract, projection khả kiến, validator và snapshot L3.1. Noul và Choice giữ `model_assigned_score`, Score giữ ngữ nghĩa ordinal. Calibration cần nghiên cứu riêng. Giữ Context Isolation và pipeline L2. Live adapter cần review thiết kế riêng trước implementation. [Hồ sơ nghiệm thu và checksum](acceptance/L3.2-decision-model-research.md#nghiệm-thu-kỹ-thuật-và-baseline-nghiên-cứu)

## D-017 · Live Decision Adapter thủ công và quota bền vững

Theo thiết kế Advisor duyệt tại `ccd1d1c`, L3.3.1 dùng profile và credential Decision riêng. Live chỉ nhận câu hỏi Engine quản lý và giữ cách nhập câu hỏi của Offline Fixture. Adapter dùng P+, schema theo primitive và validator L3.1. Xác nhận ràng buộc theo snapshot projection, request và quota. Decision không ghi vào lịch sử hội thoại.

Grant do người vận hành cấp, thu hồi hoặc thay thế riêng và gắn với profile revision. Journal SQLite ghi reservation trước dispatch. Khóa tiến trình độc lập giúp phân biệt lượt còn chạy với lượt bị gián đoạn. Restart giữ quota và lưu outcome không rõ thay vì replay. Snapshot live v2 giữ cùng kho với v1, không sửa file v1.

Exact counter chạy helper vocabulary-only với tokenizer/template đã ghim và GGUF metadata. Kiểm tra offline trên build Colab khớp 16 prompt count nghiên cứu và một projection Unicode động. Backend Windows cần provision helper và binding trước khi live khả dụng. Quyết định tích hợp tiếp theo chờ source review và smoke test live phải được duyệt riêng. [Đặc tả](specs/L3.3.1-live-decision-adapter.md) · [Kiểm thử](acceptance/L3.3.1-live-decision-adapter.md)

## D-018 · Native OpenRouter Decisions và ngân sách managed

Technical Advisor duyệt thiết kế điều chỉnh tại `6b412e32019636d2a780177fdf9a0f1fa384f669`. Native là adapter production được chọn. Qwen Generative Assessment P+ giữ vai trò experimental và Offline Fixture vẫn là mặc định của Inspector.

Một HTTP request mang một Decision Projection P+ cùng tối đa ba câu trong catalog. Scope áp dụng theo một NPC, Session và Round. Provider phải được người vận hành duyệt. Engine ghim endpoint, route và mapping response identity, ưu tiên `data_collection=deny`. Native Choice cần trường `choice` và phân phối đủ ID. Native Score giữ evidence và ánh xạ theo cực đại duy nhất. Trường hợp đồng hạng giữ phân phối và trả `ambiguous_ordinal`. Snapshot v3 lưu usage cấp request và cho phép lỗi từng câu trong envelope hợp lệ.

Grant native cấp riêng theo số dispatch, câu và byte. Cả hai adapter dùng một khóa dispatch ở mức tiến trình. Reservation tồn tại qua restart và outcome không rõ không được phát lại. Estimate byte/3 là thông tin đọc trước dispatch. Phí OpenRouter và chi phí upstream BYOK được hiển thị riêng nếu có. Trần token và tổng chi phí thực tế chưa có cơ chế cưỡng chế từ schema được công bố.

Đã triển khai và kiểm chứng bằng mock. Live smoke cần phê duyệt ngân sách native riêng và fixture tổng hợp. [Đặc tả](specs/L3.3.1-live-decision-adapter.md) · [Kết quả kiểm thử](acceptance/L3.3.1-live-decision-adapter.md)
