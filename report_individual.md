# Report C-M1 — NguyenDucTrung

Frozen at `2026-12-04T11:24:02+07:00` · benchmark `tau2-bench-retail` @ `7c1e4b9a2f05` · harness `dac13471cfe4` (git, dirty=False)

## 0. Pre-flight
- Benchmark pin verified: **True** (tree `f41886b8be0205b2…`)
- Harness matches instructor release `3f9d2c61b8a0`: **True**
- Dependencies match requirements.lock: **True** (Python 3.11.18)
- Slice checksums: retail_dev_task_ids.json=True, bfcl_fallback_task_ids.json=True, reference_score.json=True
- Pilot (3 tasks, n=1, cap $2): problems = none
- Fallback to BFCL multi-turn: **False** — Longest simulator failure streak was 12.0 min (<= 15.0 min) and spend $0.00 <= $15.00.

## 1. Audit of the 60-trajectory calibration slice (Gate 1)
| audit_label | count | share |
|---|---|---|
| Valid | 38 | 0.6333 |
| Ambiguous-Instruction | 6 | 0.1 |
| Checker-Bug | 7 | 0.1167 |
| Simulator-Drift | 5 | 0.0833 |
| Env-Flake | 4 | 0.0667 |

Double audit (6 trajectories = 10 %): Cohen's κ = **0.3571**

| trajectory_id | primary_label | peer_label | final_label | rule |
|---|---|---|---|---|
| traj_010 | Valid | Ambiguous-Instruction | Ambiguous-Instruction | ambiguity-wins |
| traj_024 | Simulator-Drift | Simulator-Drift | Simulator-Drift | agree |
| traj_029 | Env-Flake | Simulator-Drift | Env-Flake | evidence-wins |
| traj_035 | Valid | Valid | Valid | agree |
| traj_040 | Ambiguous-Instruction | Ambiguous-Instruction | Ambiguous-Instruction | agree |
| traj_058 | Checker-Bug | Valid | Checker-Bug | evidence-wins |

Exclusion log (task level):

| id | reason | trajectories |
|---|---|---|
| retail_000 | Ambiguous-Instruction | traj_008 traj_040 traj_049 |
| retail_006 | Checker-Bug | traj_027 traj_032 |
| retail_007 | Ambiguous-Instruction | traj_010 |
| retail_011 | Ambiguous-Instruction | traj_033 traj_048 |
| retail_031 | Checker-Bug | traj_038 traj_046 traj_056 |

> TEAM NOTE: explain one Checker-Bug and one Simulator-Drift case in your own words (quote the trajectory).

- **Checker-Bug (`traj_038`, task `retail_031`):** Legacy checker v0.2.4 chấm `raw_status = pass` (`reward = 1`), nhưng strict re-check phát hiện `strict_status = fail` và golden answer của `retail_031` vi phạm quy tắc `R3` (`golden return_delivered_order_items violates R3` vì hoàn tiền về phương thức không phải payment method gốc hoặc gift card hợp lệ của user). Do đó task `retail_031` phải bị loại khỏi tập sạch (`Exclude`). (Ngoài ra ở cấp trajectory đơn lẻ, `traj_018` của `retail_024` cũng là một ca Checker-Bug dạng false positive từ legacy projection checker khi chỉ hash `{order_id: status}` nên bỏ sót sai lệch trường hoàn tiền, cần `Patch Checker`.)
- **Simulator-Drift (`traj_005`, task `retail_016`):** Trong lượt đầu tiên, user simulator yêu cầu: *"You want to exchange the Yoga Mat from order #W4296482 ... The order number is #W2144641."* Trong khi `get_user_details` trả về danh sách đơn hàng của `mei_chen_2439` chỉ gồm `["#W6413900", "#W4296482"]`, khiến `get_order_details("#W2144641")` trả về `"Error: order #W2144641 not found"` và agent buộc phải `transfer_to_human_agents`. Đây là lỗi từ phía user simulator bịa mã đơn không tồn tại nên gán nhãn `Simulator-Drift` (action `Flag`).

## 2. OFAT gap attribution (Gate 2)
| run | harness | simulator | model | trials | passes | pass_1 | delta_passes | delta_pass_1 | attribution |
|---|---|---|---|---|---|---|---|---|---|
| Run 0 (Local) | team | local | team | 100 | 43 | 0.43 |  |  |  |
| Run 1 | ref | local | team | 100 | 67 | 0.67 | 24 | 0.24 | Δ_Harness |
| Run 2 | ref | ref | team | 100 | 74 | 0.74 | 7 | 0.07 | Δ_Simulator |
| Run 3 (Ref) | ref | ref | ref | 100 | 90 | 0.9 | 16 | 0.16 | Δ_Model |
| Gap (Run 3 - Run 0) |  |  |  | 100 |  |  | 47 | 0.47 | Total gap |
| Reference (GV) | ref | ref | ref | 100 | 90 | 0.9 |  |  |  |
| Replication residual (Ref - Run 3) |  |  |  | 100 |  |  | 0 | 0.0 | Residual |

![waterfall](reports/waterfall_gap.png)

Run 0 (Local) achieved pass^1 = 43.00% vs Run 3 (Ref) pass^1 = 90.00%, a total gap of +47.00 pp (+47 passes). Layer attributions: Δ_Harness (Harness) = +24 (+24.00 pp, 51.1% of gap); Δ_Simulator (Simulator) = +7 (+7.00 pp, 14.9% of gap); Δ_Model (Model) = +16 (+16.00 pp, 34.0% of gap). The largest contributor is Harness, so fixing Harness is priority #1. Against the GV reference (90.00%), the replication residual is +0.00 pp (+0 passes).

## 3. Dev baseline (Gate 3)
Metadata: domain/SHA = `tau2-bench-retail`/`7c1e4b9a2f05`, N = 45, k = 4, n = 4, simulator = `usersim-ref-2026-08-20`, config = {'harness': 'team', 'simulator': 'ref', 'model': 'team'}

| metric | value | 95% CI |
|---|---|---|
| pass^1 | 0.4722 | Wilson [0.4006, 0.545] |
| pass^4 | 0.3333 | bootstrap [0.2, 0.4667] |

pass^j curve: j=1: 0.472, j=2: 0.415, j=3: 0.372, j=4: 0.333

| unit economics | value |
|---|---|
| attempts (incl. retries) / trials / solved | 190 / 180 / 85 |
| target-agent cost, all attempts (USD) | 1.3636 |
| **cost per solved task (USD)** | 0.0160 |
| **latency per solved task (s)** | 25.89 |
| P50 / P95 latency of solved trials (s) | 12.62 / 19.39 |
| eval overhead — user simulator (USD) | 1.0714 |

### 5-bucket failure breakdown
| rank | bucket | count | share | leverage | priority_score |
|---|---|---|---|---|---|
| 1 | Harness / Infra Error | 70 | 0.7368 | 0.9 | 0.6631 |
| 2 | Tool Schema / Arg Error | 9 | 0.0947 | 0.7 | 0.0663 |
| 3 | Policy / Reasoning Violation | 7 | 0.0737 | 0.6 | 0.0442 |
| 4 | Context / State Tracking Loss | 8 | 0.0842 | 0.4 | 0.0337 |
| 5 | Simulator / Ambiguity Breakdown | 1 | 0.0105 | 0.2 | 0.0021 |
| 6 | Other | 0 | 0.0 | 0.0 | 0.0 |

'Other' share = 0.0% (gate: ≤ 15 %). Top-2 for sprint N21: **Harness / Infra Error**, **Tool Schema / Arg Error**.

> TEAM NOTE: for each of the top-2 buckets, describe the concrete fix you will ship in N21 and the metric you expect to move.

1. **Harness / Infra Error (70/95 failures, 73.68%, priority score 0.6631):**
   - **Nguyên nhân quan sát được:** Phần lớn các ca thất bại (ví dụ `retail_001` trials 0–2) bị dính `[truncated by harness]` ở kết quả tool trả về (như `get_user_details` / `get_order_details`), làm agent mất dữ liệu `item_id` hoặc `payment_method_id` và không thực hiện được write call nào.
   - **Giải pháp dự kiến trong N21:** Tăng giới hạn độ dài tool output trong `agent_harness` (hoặc lọc bỏ các trường không cần thiết trước khi nhét vào context) để không cắt cụt danh sách items/orders, đồng thời đảm bảo retry/backoff xử lý triệt để lỗi 429/timeout.
   - **Metric kỳ vọng cải thiện:** Giảm mạnh tỷ lệ `Harness / Infra Error` từ 73.68% xuống gần 0%, kéo `pass^1` tăng đáng kể (tương tự mức nhảy `+24 pp` khi chuyển từ `team` harness sang `ref` harness trong OFAT) và giảm `pass^4` variance.
2. **Tool Schema / Arg Error (9/95 failures, 9.47%, priority score 0.0663):**
   - **Nguyên nhân quan sát được:** Agent gọi write tool thiếu tham số bắt buộc hoặc sai schema (ví dụ `retail_004` trials 0, 1, 3 gọi `modify_pending_order_address` bị lỗi `"Error: invalid arguments for modify_pending_order_address: missing 1 required positional argument: 'address'"`) và không tự sửa sau khi nhận thông báo lỗi.
   - **Giải pháp dự kiến trong N21:** Bổ sung mô tả JSON schema rõ ràng cùng ví dụ đầy đủ các khóa bắt buộc (`address1`, `address2`, `city`, `state`, `country`, `zip`) trong system prompt / tool definition của `agent_harness`, và thêm hướng dẫn retry sửa tham số khi tool trả về `Error: invalid arguments`.
   - **Metric kỳ vọng cải thiện:** Giảm bucket `Tool Schema / Arg Error` từ 9.47% xuống `< 2%`, tăng `pass^1` và `pass^4`, đồng thời giảm chi phí retry lãng phí (`cost_per_solved_task_usd`).

## 4. Frozen manifest (Gate 4)
- target model `acme-agent-8b-2026-10-01`, simulator `usersim-ref-2026-08-20`
- system prompt sha256 `d86a2784c728a8b6…`
- protocol k=4, n=4, hard budget cap N21–N23 = **$27.40**
