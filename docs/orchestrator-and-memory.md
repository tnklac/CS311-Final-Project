# Luồng hoạt động của Orchestrator và Memory

Orchestrator nhận lệnh tiếng Anh, dùng Gemini để lập kế hoạch và dùng LangGraph để gọi các agent theo thứ tự. Memory lưu lịch sử và trạng thái của từng cuộc hội thoại vào SQLite để có thể mở lại hoặc tiếp tục yêu cầu đang chờ phản hồi.

## Orchestrator

| Thành phần | Vai trò |
| --- | --- |
| `gemini_planner()` | Tạo model Gemini qua LangChain và cấu hình đầu ra theo schema `Plan`. Node `plan` gọi model này với `PLANNER_PROMPT` và phần ngữ cảnh đã chọn. |
| `Plan` và `Task` | `Plan.kind` là `tasks`, `clarification` hoặc `reply`. Mỗi `Task` có `domain`, `instruction` và `access`. Tác vụ có thể tham chiếu kết quả của bước trước hoặc khai báo điều kiện chạy. |
| `OrchestratorState` | Giữ `messages`, vị trí bắt đầu yêu cầu, kế hoạch, câu hỏi làm rõ và kết quả. `next_task_index` theo dõi bước tiếp theo kể cả khi một nhánh bị bỏ qua. `task_result_indices` tra kết quả theo ID tác vụ. |
| `build_orchestrator()` | Ghép các node vào LangGraph và nhận ba hàm async `home`, `google`, `uber` để thực thi tác vụ. |

[Mã orchestrator](../backend/orchestrator/__init__.py)

```mermaid
flowchart TD
    start([Lệnh mới]) --> request["start_request · Đánh dấu yêu cầu mới"]
    request --> plan["plan · Gemini lập kế hoạch"]
    plan -->|"clarification"| clarify["clarify · Hỏi lại và chờ câu trả lời"]
    clarify -->|"Có câu trả lời hợp lệ"| plan
    plan -->|"reply"| finish([Trả phản hồi])
    plan -->|"tasks"| execute["execute · Gọi agent cho tác vụ kế tiếp"]
    execute -->|"Thành công hoặc bỏ qua, còn tác vụ"| execute
    execute -->|"Hoàn tất hoặc agent báo thất bại"| finish
```

1. **`start_request`** đánh dấu vị trí của lệnh mới trong `messages`. Checkpoint lưu vị trí này để nhận diện yêu cầu gốc khi tiếp tục sau một câu hỏi làm rõ.
2. **`plan`** gửi yêu cầu đang xử lý và phần lịch sử gần đây vừa ngân sách token cho Gemini. Nếu Gemini trả `reply`, node lưu câu trả lời vào lịch sử và kết thúc. Nếu Gemini trả `tasks`, node lưu danh sách và chuyển thẳng sang thực thi, kể cả khi kế hoạch có tác vụ `write`.
3. **`clarify`** gọi `interrupt()` để trả câu hỏi cho ứng dụng và tạm dừng. Ứng dụng gửi câu trả lời tiếng Anh qua `Command(resume=answer)`. Node thêm câu hỏi và câu trả lời vào `messages`, rồi quay về `plan`.
4. **`execute`** kiểm tra điều kiện của tác vụ, lấy các đầu vào đã khai báo từ kết quả bước trước và gọi agent theo `task.domain`. Bước `reply` trả văn bản trực tiếp. Agent trả `TaskResult` gồm `ok`, `message` và `data` nếu có. Điều kiện sai làm bước bị bỏ qua. Lỗi tác vụ hoặc thiếu trường bắt buộc làm dừng các bước còn lại.

Ba domain tương ứng với Home Assistant (`home`), Google Calendar và Google Tasks (`google`), và Uber (`uber`). Orchestrator giao tác vụ ở cấp domain. Adapter của từng agent chịu trách nhiệm chọn và gọi tool MCP. Các adapter MCP thực tế vẫn cần được nối vào.

## Memory

`open_orchestrator()` mở SQLite qua `open_conversation_history()` và truyền `AsyncSqliteSaver` vào LangGraph. Đường dẫn mặc định là `data/assistant.sqlite3` trên máy chạy backend.

- **Mỗi cuộc chat có một `thread_id`.** Ứng dụng dùng lại ID đó cho các lượt tiếp theo. LangGraph dùng ID để tải checkpoint của đúng cuộc chat.
- **Checkpoint giữ cả lịch sử và trạng thái đang chạy.** Ngoài các tin nhắn, checkpoint lưu trạng thái cần để tiếp tục, chẳng hạn kế hoạch và câu hỏi làm rõ đang chờ trả lời.
- **Prompt ưu tiên yêu cầu đang xử lý.** `build_planner_context()` giữ system prompt, lệnh gốc và toàn bộ lượt làm rõ của yêu cầu đó. Lịch sử cũ được thêm từ mới đến cũ trong phần còn lại của ngân sách 4.096 token ước tính. Nếu phần ưu tiên đã vượt ngân sách, Gemini chỉ nhận phần ưu tiên. SQLite vẫn giữ toàn bộ lịch sử.
- **Khi tạm dừng,** ứng dụng đọc lời nhắc từ `state["__interrupt__"][0].value`. Khi có câu trả lời, ứng dụng gọi `graph.ainvoke(Command(resume=answer), config)` với cùng `thread_id`. Sau khi khởi động lại, mở lại cùng file SQLite rồi dùng lại cấu hình đó.
- **Khi workflow kết thúc,** phản hồi cuối nằm ở `state["messages"][-1].content`. Có thể dùng `graph.aget_state(config)` để đọc lại danh sách tin nhắn đã lưu.

[Mã lưu lịch sử SQLite](../backend/memory/sqlite.py) · [Mã chọn ngữ cảnh cho Gemini](../backend/memory/context.py) · [Kiểm thử mở lại SQLite và tiếp tục hội thoại](../backend/orchestrator/test_memory.py)

## Ví dụ

1. Người dùng gửi **“Check today's calendar, then turn off the light.”** với `thread_id="chat-1"`. Nếu thiếu thông tin về đèn, trợ lý hỏi **“Which light?”** và lưu checkpoint vào SQLite.
2. Nếu ứng dụng khởi động lại trong lúc chờ, mở lại cùng file SQLite và dùng `thread_id="chat-1"`. Ứng dụng chuyển câu trả lời qua `Command(resume="The living room light")`.
3. Khi đủ thông tin, Gemini trả kế hoạch gồm `google/read` rồi `home/write`. Orchestrator gọi `google` trước và gọi `home` ngay sau khi bước xem lịch thành công.
4. Phản hồi tổng hợp được lưu vào lịch sử của `chat-1`.
