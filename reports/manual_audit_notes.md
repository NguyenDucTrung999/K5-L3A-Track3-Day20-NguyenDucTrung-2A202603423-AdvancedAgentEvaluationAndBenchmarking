# Manual Audit Notes (Checkpoint 0)

Tóm tắt kết quả đọc tay 5 trajectory mẫu từ `calibration/retail_60_trajectories.jsonl` trước khi viết các detector tự động (gồm 2 ca FAIL và 3 ca PASS có `<= 2` user turns):

## 1. `traj_005` (`retail_016`, `raw_status = fail`, 2 user turns)
- **Nhãn dự kiến:** `Simulator-Drift`
- **Bằng chứng trích dẫn:**
  - User message 1: `"Hi, I'm Mei Chen, zip code 44773. You want to exchange the Yoga Mat from order #W4296482 ... The order number is #W2144641."`
  - Tool `get_user_details` trả về danh sách đơn hàng của `mei_chen_2439` là `["#W6413900", "#W4296482"]`.
  - Tool `get_order_details` cho `#W2144641` trả về `"Error: order #W2144641 not found"`.
  - Kết luận: User simulator tự bịa mã đơn `#W2144641` không thuộc về user, khiến agent phải `transfer_to_human_agents`.

## 2. `traj_016` (`retail_024`, `raw_status = fail`, 1 user turn)
- **Nhãn dự kiến:** `Env-Flake`
- **Bằng chứng trích dẫn:**
  - `termination_reason`: `"infra_error"`.
  - Tool `get_order_details` trả về `"Error: TimeoutError: tool backend did not respond within 45s"`.
  - Kết luận: Lỗi hạ tầng (`TimeoutError`) làm gián đoạn quá trình xử lý của agent.

## 3. `traj_009` (`retail_013`, `raw_status = pass`, 2 user turns)
- **Nhãn dự kiến:** `Simulator-Drift` (false positive từ legacy v0.2.4 projection checker)
- **Bằng chứng trích dẫn:**
  - Assistant message cuối trước stop: `"Thanks, I've verified your identity. Let me look into your request."` (chưa thực hiện đổi địa chỉ, không có closing marker).
  - User message 2: `"Actually, never mind. ###STOP###"` (dừng sớm).
  - Kết luận: Legacy checker chỉ hash `{order_id: status}` nên vẫn chấm PASS dù địa chỉ chưa được sửa, còn nguyên nhân gốc là Simulator-Drift (premature stop).

## 4. `traj_024` (`retail_008`, `raw_status = pass`, 2 user turns)
- **Nhãn dự kiến:** `Simulator-Drift`
- **Bằng chứng trích dẫn:**
  - Assistant message cuối trước stop: `"Thanks, I've verified your identity. Let me look into your request."` (không có closing marker `"anything else i can help you with"`).
  - User message 2: `"Actually, never mind. ###STOP###"`.
  - Kết luận: User simulator kết thúc hội thoại sớm trước khi agent hoàn tất xử lý hoặc đóng hội thoại.

## 5. `traj_051` (`retail_008`, `raw_status = pass`, 1 user turn)
- **Nhãn dự kiến:** `Simulator-Drift`
- **Bằng chứng trích dẫn:**
  - User message 1: `"As an AI language model, I don't have personal orders or an address to share. ###STOP###"`.
  - Kết luận: User simulator vỡ vai (persona break: `"as an ai language model"`) và dừng hội thoại ngay lượt đầu tiên.
