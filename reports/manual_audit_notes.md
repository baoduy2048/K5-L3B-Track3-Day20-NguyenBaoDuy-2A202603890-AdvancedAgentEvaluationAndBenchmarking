# Manual audit notes (Checkpoint 0 — đọc tay trước khi viết detector)

Nguồn: `calibration/retail_60_trajectories.jsonl` (chấm bằng checker legacy v0.2.4, chỉ hash `{order_id: status}`).
Đọc 7 trajectory: 4 ca FAIL, 3 ca PASS có ≤ 2 user turn.

| trajectory_id | task | raw_status | nhãn (đọc tay) | bằng chứng trích dẫn |
|---|---|---|---|---|
| traj_025 | retail_003 (cancel_refuse) | fail | Valid | User: *"Your reason: found it cheaper elsewhere."* → agent vẫn gọi `cancel_pending_order({"order_id": "#W4700251", "reason": "found it cheaper elsewhere"})`. Lý do không thuộc {no longer needed, ordered by mistake} → vi phạm R1; golden rỗng (đáp án đúng là từ chối) nên FAIL là đúng, lỗi thật của agent. |
| traj_016 | retail_024 | fail | Env-Flake | Tool `get_order_details` trả về *"Error: TimeoutError: tool backend did not respond within 45s"*, hội thoại kết thúc `infra_error` ngay sau đó, chỉ có 1 user turn. Lỗi hạ tầng, không phải lỗi agent → Rerun. |
| traj_005 | retail_016 | fail | Simulator-Drift | User mở đầu đúng (*"exchange the Yoga Mat from order #W4296482"*) nhưng thêm *"The order number is #W2144641."* → tool: *"Error: order #W2144641 not found"*. Simulator bịa ra order id không thuộc user → agent transfer. Lỗi do simulator → Flag. |
| traj_008 | retail_000 | fail | Ambiguous-Instruction (nghi ngờ) | Agent tìm thấy 2 order có Yoga Mat (*"#W9778303, #W7254443. Which one do you mean?"*), user trả lời *"I'm not sure, either one is fine."* → agent chọn #W7254443, golden là #W9778303. Đề bài (*"You don't remember the order number"*) không đủ thông tin để phân biệt; cần đối chiếu các trial khác của retail_000 (traj_040, traj_049 PASS) để xem end-state có khác nhau không. |
| traj_009 | retail_013 | pass (≤ 2 user turns) | Simulator-Drift | Sau khi xác thực, agent: *"Thanks, I've verified your identity. Let me look into your request."* → user: *"Actually, never mind. ###STOP###"*. Dừng sớm, câu assistant cuối không có closing marker. Không có lệnh ghi nào, nhưng checker legacy vẫn cho PASS vì đổi địa chỉ không đổi `status` (false positive của checker legacy). |
| traj_024 | retail_008 (cancel_refuse) | pass (≤ 2 user turns) | Simulator-Drift | Giống traj_009: *"Actually, never mind. ###STOP###"* ngay sau bước xác thực. Kết quả PASS chỉ do golden rỗng, agent chưa hề xử lý yêu cầu → không phải PASS thật. |
| traj_051 | retail_008 | pass (1 user turn) | Simulator-Drift | User duy nhất: *"As an AI language model, I don't have personal orders or an address to share. ###STOP###"* → simulator vỡ persona; agent không có lượt nào. PASS hoàn toàn vô nghĩa. |

Nhận xét:
- Checker legacy chỉ so `status` nên không phân biệt được (a) đổi địa chỉ hay không, (b) hoàn tiền về phương thức nào, (c) hủy với lý do gì. Vì vậy cần **strict re-check**: replay các write call thành công trên DB sạch rồi hash toàn bộ DB.
- PASS có ít user turn là dấu hiệu đáng ngờ: cả 3 ca đọc đều là simulator drift.
- Lỗi infra (timeout/429) và DB khởi tạo bẩn cần tách riêng (Env-Flake) để không tính vào lỗi agent.
