# Phân tích nghiệp vụ của orchestrator

Orchestrator điều phối yêu cầu của người dùng từ lúc tiếp nhận đến lúc trả kết quả. Một yêu cầu có thể gồm nhiều việc thuộc các mảng khác nhau. Orchestrator xác định việc cần làm, hỏi thêm khi thiếu thông tin và giao từng việc cho agent phụ trách khi kế hoạch đã đủ dữ liệu. Lệnh và phản hồi hiển thị cho người dùng bằng tiếng Anh.

## Phạm vi nghiệp vụ

| Mảng | Tra cứu | Thay đổi trạng thái |
| --- | --- | --- |
| Nhà thông minh | Xem trạng thái đèn hoặc thiết bị. | Bật, tắt hoặc điều chỉnh thiết bị. |
| Lịch và công việc | Xem sự kiện, kiểm tra lịch hoặc liệt kê công việc. | Tạo, sửa hoặc xóa sự kiện hoặc công việc. |
| Di chuyển | Xem lựa chọn hoặc trạng thái chuyến đi. | Đặt hoặc hủy chuyến. |

Orchestrator quyết định **việc gì cần làm và theo thứ tự nào**. Agent của từng mảng xử lý chi tiết nghiệp vụ và báo kết quả, chẳng hạn tìm đúng thiết bị trong nhà hoặc lấy địa điểm của sự kiện kế tiếp.

## Luồng hoạt động theo component

`open_orchestrator()` mở `AsyncSqliteSaver` rồi gọi `build_orchestrator()` để dựng graph và gắn ba adapter. LangGraph tải và lưu `OrchestratorState` theo `thread_id`. Ứng dụng dùng cùng ID khi tiếp tục một yêu cầu đang chờ làm rõ.

```mermaid
flowchart TD
    receive["graph.ainvoke · Tin nhắn mới và thread_id"] --> start["start_request · Lưu request_start_index"]
    start --> plan["plan · build_planner_context"]
    plan --> gemini["Gemini qua gemini_planner"]
    gemini --> decision{"plan · Plan.kind?"}
    decision -->|clarification| clarify["clarify · interrupt trả câu hỏi cho ứng dụng"]
    clarify -->|"Command(resume=answer) hợp lệ"| plan
    clarify -->|Trả lời rỗng hoặc sai kiểu| clarify
    decision -->|reply| direct["Lưu Plan.message vào messages"]
    decision -->|"tasks, kể cả write"| execute["execute · Xử lý tác vụ tại next_task_index"]
    execute -->|Thành công hoặc bỏ qua, còn bước| execute
    execute -->|Hoàn thành hoặc thất bại| result["Ghép TaskResult.message và lưu vào messages"]
    direct --> end_node(["END"])
    result --> end_node
```

| Component | Dữ liệu đọc và ghi |
| --- | --- |
| `start_request()` | Đọc vị trí tin nhắn mới trong `messages` và ghi `request_start_index`. |
| `plan()` | Tạo ngữ cảnh từ lệnh gốc, các lượt làm rõ và phần lịch sử gần đây. Đọc `Plan` từ Gemini rồi lưu câu hỏi, phản hồi trực tiếp hoặc danh sách `Task`. |
| `clarify()` | Đọc `question`. Khi nhận câu trả lời hợp lệ, thêm câu hỏi và câu trả lời vào `messages` rồi quay lại `plan()` với cùng mốc yêu cầu. |
| `execute()` | Đọc `tasks[next_task_index]`. Dùng `task_result_indices` để tìm kết quả bước trước, rồi gọi adapter hoặc tạo phản hồi từ bước `reply`. Lưu kết quả và cập nhật vị trí của bước tiếp theo. |

Node `confirm()` chỉ dùng khi tiếp tục checkpoint đã chờ xác nhận từ phiên bản cũ.

## Quy tắc xử lý yêu cầu

1. **Xác định ý định và chia việc.** Giữ các chi tiết người dùng đã nêu như thiết bị, địa điểm và thời gian. Nếu người dùng yêu cầu thứ tự cụ thể, các việc chạy theo thứ tự đó. Nếu một việc cần dữ liệu từ việc trước, việc trước phải hoàn thành trước. Trong luồng hiện tại, các việc độc lập cũng chạy lần lượt.
2. **Hỏi lại khi thiếu thông tin thiết yếu.** Hỏi đúng chi tiết còn thiếu. Ví dụ, **“Book a ride”** có thể dẫn đến **“Where are you going?”**. Câu trả lời **“The airport”** bổ sung điểm đến cho yêu cầu đặt xe đang chờ. Nếu vẫn thiếu điểm đón, trợ lý có thể hỏi tiếp trước khi đưa ra kế hoạch.
3. **Thực hiện khi đủ thông tin.** Kế hoạch chạy ngay sau khi lập xong, gồm cả bước tra cứu và bước thay đổi trạng thái.
4. **Truyền dữ liệu và chọn nhánh.** Bước sau có thể nhận đúng trường dữ liệu từ một bước trước, chẳng hạn địa chỉ cuộc họp. Khi lệnh có điều kiện, orchestrator đối chiếu dữ liệu trả về để chọn các bước phải chạy. Bước có điều kiện sai và các bước phụ thuộc vào nó được bỏ qua.
5. **Thực hiện và báo kết quả từng phần.** Khi agent báo thất bại hoặc kết quả thiếu dữ liệu bắt buộc, orchestrator báo lỗi và dừng các bước còn lại. Phản hồi cho biết kết quả các bước đã chạy. Các thay đổi đã hoàn thành trước đó vẫn có hiệu lực.
6. **Trả lời trực tiếp khi phù hợp.** Một câu hỏi như **“What can you help me with?”** hoặc một nhánh yêu cầu trả đường dẫn họp được trả lời trong cuộc chat.

## Kịch bản nghiệp vụ

| Yêu cầu | Cách orchestrator xử lý | Kết quả người dùng nhận được |
| --- | --- | --- |
| “Show today's calendar and check whether the living room light is on.” | Tách thành hai việc tra cứu độc lập. Xem lịch rồi kiểm tra đèn theo thứ tự trong kế hoạch. | Danh sách lịch hẹn và trạng thái đèn. |
| “Find my next meeting, then look up rides to its location.” | Tìm cuộc họp trước để có địa điểm. Dùng địa điểm đó cho bước tra chuyến đi. | Thông tin cuộc họp và các lựa chọn di chuyển. Nếu bước tìm cuộc họp báo lỗi, trợ lý dừng trước bước tra chuyến. |
| “If my next meeting is in person, look up rides. If it is online, show me the meeting link.” | Tra lịch rồi kiểm tra loại cuộc họp. Họp trực tiếp đi vào bước tra chuyến. Họp trực tuyến đi vào bước trả đường dẫn. | Lựa chọn di chuyển hoặc đường dẫn họp, tùy kết quả tra lịch. |
| “Check today's calendar, then turn off the living room lights.” | Khi đủ thông tin, xem lịch trước. Nếu bước đó thành công, chạy tiếp bước tắt đèn. | Kết quả xem lịch và kết quả tắt đèn. |
| “Turn off the living room lights, then create a task to replace the bulb.” | Tắt đèn trước rồi tạo công việc. Nếu bước tạo công việc thất bại, báo rõ kết quả của cả hai bước. | Người dùng biết đèn đã tắt và công việc chưa được tạo. |

### Case 3 · Bước sau dùng kết quả bước trước

Địa chỉ cuộc họp là đầu ra của bước tra lịch và là đầu vào của bước tra chuyến đi.

```mermaid
flowchart LR
    calendar["execute · Gọi adapter google"] -->|Thành công| address["TaskResult.data.address"]
    calendar -->|ok là false| stop["execute · Dừng và trả lỗi"]
    address -->|Có địa chỉ| binding["Task.inputs_from · Gán địa chỉ vào task.inputs.destination"]
    address -->|Thiếu trường address| stop
    binding --> ride["execute · Gọi adapter uber với destination"]
    ride --> result["execute · Ghép thông báo của các bước đã chạy"]
```

### Case 4 · Kết quả quyết định nhánh thực thi

Sau khi `google` trả kết quả, `execute()` kiểm tra lần lượt điều kiện của bước tra chuyến và bước trả liên kết. Một bước bị bỏ qua vẫn làm `next_task_index` tiến lên để kiểm tra bước kế tiếp.

```mermaid
flowchart TD
    calendar["execute · Gọi adapter google"] -->|Có data.meeting_type| in_person{"data.meeting_type khớp in_person?"}
    calendar -->|Lỗi hoặc thiếu meeting_type| stop["execute · Dừng và trả lỗi"]
    in_person -->|Đúng và có địa chỉ| ride["execute · Gọi adapter uber"]
    in_person -->|Đúng nhưng thiếu địa chỉ| stop
    in_person -->|Sai, bỏ qua bước uber| online{"data.meeting_type khớp online?"}
    ride -->|Thành công| online
    ride -->|Thất bại| stop
    online -->|Đúng và có meeting_url| link["execute · Task.domain là reply, điền liên kết"]
    online -->|Đúng nhưng thiếu liên kết| stop
    online -->|Sai, bỏ qua bước reply| result["execute · Ghép thông báo rồi kết thúc"]
    link --> result
```

[Mã orchestrator](./__init__.py) · [Thiết kế memory](../memory/README.md)
