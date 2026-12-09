# Phân tích nghiệp vụ của orchestrator

Orchestrator điều phối yêu cầu của người dùng từ lúc tiếp nhận đến lúc trả kết quả. Một yêu cầu có thể gồm nhiều việc thuộc các mảng khác nhau. Orchestrator xác định việc cần làm, hỏi thêm khi thiếu thông tin và giao từng việc cho agent phụ trách khi kế hoạch đã đủ dữ liệu. Lệnh và phản hồi hiển thị cho người dùng bằng tiếng Anh.

## Phạm vi nghiệp vụ

| Mảng | Tra cứu | Thay đổi trạng thái |
| --- | --- | --- |
| Nhà thông minh | Xem trạng thái đèn hoặc thiết bị. | Bật, tắt hoặc điều chỉnh thiết bị. |
| Lịch và công việc | Xem sự kiện, kiểm tra lịch hoặc liệt kê công việc. | Tạo, sửa hoặc xóa sự kiện hoặc công việc. |
| Di chuyển | Xem lựa chọn hoặc trạng thái chuyến đi. | Đặt hoặc hủy chuyến. |

Orchestrator quyết định **việc gì cần làm và theo thứ tự nào**. Agent của từng mảng xử lý chi tiết nghiệp vụ và báo kết quả, chẳng hạn tìm đúng thiết bị trong nhà hoặc lấy địa điểm của sự kiện kế tiếp.

## Quy tắc xử lý yêu cầu

```mermaid
flowchart TD
    receive["Nhận yêu cầu"] --> plan["Xác định ý định và lập kế hoạch"]
    plan --> decision{"Kết quả lập kế hoạch?"}
    decision -->|Thiếu thông tin| clarify["Hỏi người dùng và chờ câu trả lời"]
    clarify -->|Trả lời| plan
    decision -->|Trả lời trực tiếp| reply["Trả lời trong chat"]
    decision -->|Kế hoạch đủ thông tin| execute["Chạy các bước theo thứ tự"]
    execute -->|Hoàn thành| result["Trả kết quả"]
    execute -->|Có bước thất bại| failure["Dừng các bước còn lại và báo kết quả đã có"]
```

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
    request["Find my next meeting, then look up rides to its location."] --> calendar["google · Tìm cuộc họp kế tiếp"]
    calendar -->|Có địa chỉ| ride["uber · Tra chuyến đi đến địa chỉ đó"]
    calendar -->|Lỗi hoặc thiếu địa chỉ| stop["Báo lỗi và kết thúc"]
    ride -->|Thành công| result["Trả thông tin cuộc họp và lựa chọn di chuyển"]
    ride -->|Thất bại| partial["Trả thông tin cuộc họp và lỗi tra chuyến"]
```

### Case 4 · Kết quả quyết định nhánh thực thi

Loại cuộc họp quyết định bước nào chạy. Nhánh trả liên kết hiển thị thông tin ngay trong chat.

```mermaid
flowchart TD
    calendar["google · Tìm cuộc họp kế tiếp"] -->|Có loại cuộc họp| meeting{"Loại cuộc họp?"}
    calendar -->|Lỗi hoặc thiếu loại cuộc họp| stop["Báo lỗi và kết thúc"]
    meeting -->|Trực tiếp và có địa chỉ| ride["uber · Tra chuyến đi đến địa chỉ cuộc họp"]
    meeting -->|Online và có liên kết| link["reply · Hiển thị liên kết cuộc họp"]
    meeting -->|Thiếu địa chỉ hoặc liên kết cần dùng| stop
    meeting -->|Giá trị khác| summary["Trả thông tin cuộc họp đã tra được"]
    ride -->|Thành công| options["Trả các lựa chọn di chuyển"]
    ride -->|Thất bại| stop
```
