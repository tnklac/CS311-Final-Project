# Episodic memory và schema SQLite

Memory cho phép xem lại những gì đã diễn ra trong cuộc hội thoại và tiếp tục công việc đang chờ làm rõ hoặc xác nhận. `thread_id` xác định cuộc chat. Trong một cuộc chat, mốc của lệnh gốc giúp gom lệnh và các câu trả lời làm rõ vào cùng một yêu cầu.

## Thiết kế đang chạy

`open_orchestrator()` gọi `open_conversation_history()` để mở `AsyncSqliteSaver`. File mặc định là `data/assistant.sqlite3`. Với mỗi lượt mới hoặc `Command(resume=...)`, LangGraph đọc checkpoint theo `thread_id` và chuyển state đã nạp cho node cần chạy. Sau khi ứng dụng khởi động lại, mở lại cùng file và dùng đúng `thread_id` để truy xuất hoặc tiếp tục cuộc chat.

### Schema do LangGraph quản lý

| Bảng | Khóa chính | Các trường còn lại và vai trò |
| --- | --- | --- |
| `checkpoints` | `(thread_id, checkpoint_ns, checkpoint_id)` | `parent_checkpoint_id` liên kết checkpoint trước đó. `type`, `checkpoint` và `metadata` chứa kiểu tuần tự hóa, snapshot và metadata. |
| `writes` | `(thread_id, checkpoint_ns, checkpoint_id, task_id, idx)` | `task_path`, `channel`, `type` và `value` ghi cập nhật của từng tác vụ LangGraph trong checkpoint tương ứng. |

Ứng dụng thao tác qua checkpointer. Bên trong state được tuần tự hóa, các trường nghiệp vụ sau có ý nghĩa:

| Trường | Dữ liệu được lưu |
| --- | --- |
| `messages` | Toàn bộ các tin nhắn đã ghi, gồm lệnh, các lượt làm rõ, xác nhận hoặc hủy, và phản hồi cuối. |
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
