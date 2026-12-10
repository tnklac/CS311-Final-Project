# Episodic memory và semantic memory

Memory cho phép xem lại những gì đã diễn ra trong cuộc hội thoại và tiếp tục công việc đang chờ làm rõ. `thread_id` xác định cuộc chat. Trong một cuộc chat, mốc của lệnh gốc giúp gom lệnh và các câu trả lời làm rõ vào cùng một yêu cầu.

## Thiết kế đang chạy

`open_orchestrator()` gọi `open_conversation_history()` để mở `AsyncSqliteSaver`. File mặc định là `data/assistant.sqlite3`. Với mỗi lượt mới hoặc `Command(resume=...)`, LangGraph đọc checkpoint theo `thread_id` và chuyển state đã nạp cho node cần chạy. Sau khi ứng dụng khởi động lại, mở lại cùng file và dùng đúng `thread_id` để truy xuất hoặc tiếp tục cuộc chat.

### Schema SQLite

Memory dùng schema SQLite có sẵn của `AsyncSqliteSaver` trong LangGraph. Thư viện tự tạo và quản lý các bảng `checkpoints` và `writes`.

### Dữ liệu trong checkpoint

| Trường | Dữ liệu được lưu |
| --- | --- |
| `messages` | Toàn bộ các tin nhắn đã ghi, gồm lệnh, các lượt làm rõ và phản hồi cuối. |
| `request_start_index` | Chỉ số trong `messages` nơi lệnh hiện tại bắt đầu. Ví dụ `2` là tin thứ ba. |
| `tasks` | Kế hoạch hiện tại, gồm `domain`, `instruction` và `access` của mỗi tác vụ. |
| `results` | Kết quả theo thứ tự của những bước đã chạy. |
| `question` | Câu hỏi làm rõ đang được xử lý. Checkpoint còn lưu trạng thái chạy của graph để có thể resume đúng node. |

### Từ lịch sử đã lưu đến ngữ cảnh Gemini

1. `start_request()` lưu mốc của lệnh gốc. Khi `clarify()` thêm câu hỏi và câu trả lời vào cuối danh sách, mốc giữ nguyên.
2. `build_planner_context()` luôn giữ system prompt và `messages[request_start_index:]`. Phần này gồm lệnh gốc và toàn bộ lượt làm rõ của yêu cầu đang xử lý.
3. Lịch sử trước mốc được thêm từ các tin gần nhất trong phần ngân sách còn lại. Ngưỡng hiện tại là **4.096 token ước tính** cho đầu vào, tính cả system prompt. Nếu riêng system prompt và yêu cầu đang xử lý đã vượt ngưỡng, chúng vẫn được giữ nguyên.
4. Có thể đọc toàn bộ transcript qua `graph.aget_state(config)`. Việc chọn ngữ cảnh chỉ giảm dữ liệu gửi cho Gemini. LangGraph vẫn nạp toàn bộ danh sách tin nhắn từ checkpoint.

[Mã mở SQLite](./sqlite.py) · [Mã chọn ngữ cảnh](./context.py) · [Kiểm thử khôi phục hội thoại](../orchestrator/test_memory.py)

## Semantic memory

Dữ liệu semantic dùng chung giữa các phiên chat của một người dùng. Bảng `semantic_memories` nằm trong cùng file SQLite với checkpoint. Khóa chính là `(kind, key)`, trong đó `key` là tên đã chuẩn hóa và `updated_at` là thời điểm ghi gần nhất.

| `kind` | `value` |
| --- | --- |
| `place` | Địa chỉ, ví dụ `12 Main Street`. |
| `device_alias` | Entity ID của Home Assistant, ví dụ `light.reading_lamp`. |
| `contact` | Email liên hệ, ví dụ `alice@example.com`. |

Gửi mỗi lệnh quản lý bộ nhớ trong một tin nhắn riêng.

| Lệnh | Kết quả |
| --- | --- |
| `Remember that my office is at 12 Main Street.` | Lưu địa chỉ với tên `office`. |
| `Update my office address to 34 Oak Street.` | Lưu địa chỉ mới vào cùng bản ghi. |
| `Forget my office address.` | Xóa địa chỉ khỏi bảng semantic. Tin nhắn cũ vẫn thuộc lịch sử hội thoại. |
| `Find rides to my office.` | Đưa địa chỉ đã lưu vào ngữ cảnh của planner. |
| `Remember device alias reading lamp as light.reading_lamp.` | Lưu bí danh cho thiết bị Home Assistant. |
| `Update device alias reading lamp to light.floor_lamp.` | Đổi entity ID của bí danh. |
| `Forget device alias reading lamp.` | Xóa bí danh thiết bị. |
| `Remember contact Alice as alice@example.com.` | Lưu email liên hệ. |
| `Update contact Alice to alice.new@example.com.` | Đổi email của Alice. |
| `Forget contact Alice.` | Xóa liên hệ. |

`plan()` đối chiếu tên trong yêu cầu hiện tại với dữ liệu đã lưu. Ví dụ, “Turn off the reading lamp” có thể dùng entity ID đã lưu, còn “Invite Alice to my next meeting” có thể dùng email đã lưu. Giá trị được chỉ định trong yêu cầu hiện tại được ưu tiên. Nếu dữ liệu cần thiết còn thiếu hoặc mơ hồ, planner hỏi qua `clarify()`. Các bản ghi đưa vào ngữ cảnh được tính trong ngân sách token của planner. [Mã semantic memory](./semantic.py)

## Schema đề xuất tách bảng messages

Phương án này dành cho lúc cần truy vấn lịch sử theo từng đoạn hoặc phân trang. Bảng `messages` là nguồn dữ liệu của transcript. Checkpoint LangGraph giữ `request_id`, `request_start_sequence`, kế hoạch, kết quả và thông tin để tiếp tục tại node đang chờ. Hai phần có thể dùng chung file SQLite.

### Bảng messages

```sql
CREATE TABLE messages (
    message_id TEXT PRIMARY KEY NOT NULL,
    thread_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    sequence INTEGER NOT NULL CHECK (sequence > 0),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL CHECK (length(trim(content)) > 0),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (thread_id, sequence)
);

CREATE INDEX messages_by_request
    ON messages (thread_id, request_id, sequence);
```

- `message_id` ổn định qua các lần thử lại của cùng một tin. `request_id` là `message_id` của lệnh gốc và được dùng lại cho các tin nhắn phát sinh từ yêu cầu đó.
- `sequence` tăng trong từng `thread_id` và quyết định thứ tự hiển thị. Cặp `(thread_id, sequence)` phục vụ truy vấn các tin trước mốc hoặc phân trang ngược. Chỉ mục `messages_by_request` phục vụ truy xuất một yêu cầu.
- `created_at` dùng để hiển thị thời gian hoặc tra cứu theo ngày. Hai tin nhắn ghi cùng giây vẫn có thứ tự riêng qua `sequence`.

Ví dụ, cùng một cuộc chat có một yêu cầu với `request_id = 'm42'`:

| `sequence` | `role` | `content` |
| --- | --- | --- |
| 42 | `user` | Book a ride. |
| 43 | `assistant` | Where are you going? |
| 44 | `user` | The airport. |

### Quy tắc đọc và ghi

**Lấy yêu cầu đang xử lý** theo `thread_id`, ID của yêu cầu và mốc trong checkpoint:

```sql
SELECT sequence, role, content
FROM messages
WHERE thread_id = :thread_id
  AND request_id = :request_id
  AND sequence >= :request_start_sequence
ORDER BY sequence ASC;
```

Để lấy lịch sử trước yêu cầu hoặc trang chat cũ hơn, đọc theo lô từ tin mới đến tin cũ:

```sql
SELECT sequence, role, content
FROM messages
WHERE thread_id = :thread_id AND sequence < :before_sequence
ORDER BY sequence DESC
LIMIT :page_size;
```

Khi lập kế hoạch, dùng `request_start_sequence` làm mốc của trang đầu. Đọc thêm các lô cũ nếu còn ngân sách token. Sắp kết quả về thứ tự tăng dần trước khi gửi cho Gemini hoặc hiển thị.

Khi ghi tin nhắn, cấp `sequence` và chèn bản ghi trong cùng giao dịch SQLite. Nếu thử lại với cùng `message_id`, dùng lại bản ghi đã có. Ghi lệnh gốc hoặc câu trả lời trước khi chuyển graph sang bước kế tiếp. Nếu tiến trình dừng giữa lúc ghi tin nhắn và cập nhật checkpoint, lớp nhận yêu cầu cần đối chiếu checkpoint để quyết định có gọi graph tiếp hay không. Cơ chế tránh trùng tin nhắn xử lý việc ghi transcript. Việc thử lại một thao tác MCP thay đổi trạng thái cần quy tắc riêng của adapter.

[Luồng xử lý nghiệp vụ của orchestrator](../orchestrator/README.md)
