# Luồng hoạt động của Orchestrator và Memory

Orchestrator nhận lệnh tiếng Anh, dùng Gemini để lập kế hoạch và dùng LangGraph để gọi các agent theo thứ tự. Memory lưu lịch sử và trạng thái của từng cuộc hội thoại vào SQLite để có thể mở lại hoặc tiếp tục yêu cầu đang chờ phản hồi.

## Orchestrator

| Thành phần | Vai trò |
| --- | --- |
| `gemini_planner()` | Tạo model Gemini qua LangChain và cấu hình đầu ra theo schema `Plan`. Node `plan` gọi model này với `PLANNER_PROMPT` và lịch sử hội thoại. |
| `Plan` và `Task` | `Plan.kind` là `tasks`, `clarification` hoặc `reply`. Mỗi `Task` có `domain`, `instruction` và `access` (`read` hoặc `write`). |
| `OrchestratorState` | Giữ `messages`, danh sách `tasks`, kết quả `results` và câu hỏi làm rõ `question`. |
| `build_orchestrator()` | Ghép các node vào LangGraph và nhận ba hàm async `home`, `google`, `uber` để thực thi tác vụ. |

[Mã orchestrator](../backend/orchestrator/__init__.py)

```mermaid
flowchart TD
    start([Lệnh mới]) --> plan["plan · Gemini lập kế hoạch"]
    plan -->|"clarification"| clarify["clarify · Hỏi lại và chờ câu trả lời"]
    clarify -->|"Có câu trả lời hợp lệ"| plan
    plan -->|"reply"| finish([Trả phản hồi])
    plan -->|"Toàn bộ tác vụ là read"| execute["execute · Gọi agent cho tác vụ kế tiếp"]
    plan -->|"Có ít nhất một tác vụ write"| confirm["confirm · Hiện kế hoạch và chờ xác nhận"]
    confirm -->|"True"| execute
    confirm -->|"False"| finish
    execute -->|"Thành công và còn tác vụ"| execute
    execute -->|"Hoàn tất hoặc agent báo thất bại"| finish
```

1. **`plan`** gửi toàn bộ `state["messages"]` hiện có cho Gemini. Nếu Gemini trả `reply`, node lưu câu trả lời vào lịch sử và kết thúc. Nếu Gemini trả `tasks`, node lưu danh sách theo đúng thứ tự Gemini trả về. Kế hoạch có bất kỳ tác vụ `write` nào sẽ chờ xác nhận trước khi chạy bước đầu tiên, kể cả khi bước đầu là `read`.
2. **`clarify`** gọi `interrupt()` để trả câu hỏi cho ứng dụng và tạm dừng. Ứng dụng gửi câu trả lời tiếng Anh qua `Command(resume=answer)`. Node thêm câu hỏi và câu trả lời vào `messages`, rồi quay về `plan`.
3. **`confirm`** dùng `interrupt()` để hiện toàn bộ kế hoạch. `Command(resume=True)` cho phép chạy tác vụ, còn `Command(resume=False)` kết thúc với thông báo **“The request was canceled.”**. Nếu giá trị gửi lên sai kiểu, node đưa ra lại lời nhắc.
4. **`execute`** chọn agent theo `task.domain` và truyền tác vụ cùng kết quả của các bước trước trong kế hoạch. Agent trả `TaskResult` gồm `ok` và `message`. Khi một agent trả `ok=False`, node dừng các bước còn lại. Khi kết thúc, node ghép các thông báo đã nhận thành phản hồi cuối.

Ba domain tương ứng với Home Assistant (`home`), Google Calendar và Google Tasks (`google`), và Uber (`uber`). Orchestrator giao tác vụ ở cấp domain. Adapter của từng agent chịu trách nhiệm chọn và gọi tool MCP. Các adapter MCP thực tế vẫn cần được nối vào.

## Memory

`open_orchestrator()` mở SQLite qua `open_conversation_history()` và truyền `AsyncSqliteSaver` vào LangGraph. Đường dẫn mặc định là `data/assistant.sqlite3` trên máy chạy backend.

- **Mỗi cuộc chat có một `thread_id`.** Ứng dụng dùng lại ID đó cho các lượt tiếp theo. LangGraph dùng ID để tải checkpoint của đúng cuộc chat.
- **Checkpoint giữ cả lịch sử và trạng thái đang chạy.** Ngoài các tin nhắn, checkpoint lưu trạng thái cần để tiếp tục, chẳng hạn kế hoạch và node đang chờ xác nhận.
- **Khi tạm dừng,** ứng dụng đọc lời nhắc từ `state["__interrupt__"][0].value`. Khi có câu trả lời, ứng dụng gọi `graph.ainvoke(Command(resume=answer), config)` với cùng `thread_id`. Sau khi khởi động lại, mở lại cùng file SQLite rồi dùng lại cấu hình đó.
- **Khi workflow kết thúc,** phản hồi cuối nằm ở `state["messages"][-1].content`. Có thể dùng `graph.aget_state(config)` để đọc lại danh sách tin nhắn đã lưu.

[Mã lưu lịch sử SQLite](../backend/memory/sqlite.py) · [Kiểm thử mở lại SQLite và tiếp tục hội thoại](../backend/orchestrator/test_memory.py)

## Ví dụ

1. Người dùng gửi **“Check today's calendar, then turn off the living room lights.”** với `thread_id="chat-1"`.
2. Gemini trả kế hoạch gồm `google/read` để xem lịch và `home/write` để tắt đèn. Node `confirm` hiển thị kế hoạch và tạm dừng. LangGraph lưu checkpoint vào SQLite.
3. Nếu ứng dụng khởi động lại trong lúc chờ, ứng dụng mở lại cùng file SQLite và dùng `thread_id="chat-1"`. Người dùng xác nhận và ứng dụng gửi `Command(resume=True)`.
4. Node `execute` gọi `google` trước. Nếu bước đó thành công, nó gọi `home`, rồi lưu phản hồi tổng hợp vào lịch sử của `chat-1`.
