# Report C-M1 — NguyenBaoDuy-2A202603890

Frozen at `2026-12-04T20:46:57+07:00` · benchmark `tau2-bench-retail` @ `7c1e4b9a2f05` · harness `dac13471cfe4` (git, dirty=False)

## 0. Pre-flight
- Benchmark pin verified: **True** (tree `f41886b8be0205b2…`)
- Harness matches instructor release `3f9d2c61b8a0`: **True**
- Dependencies match requirements.lock: **True** (Python 3.13.2)
- Slice checksums: retail_dev_task_ids.json=True, bfcl_fallback_task_ids.json=True, reference_score.json=True
- Pilot (3 tasks, n=1, cap $2): problems = none
- Fallback to BFCL multi-turn: **False** — Longest simulator failure streak 12.0 min (<= 15.0 min) and spend $0.00 <= budget $15.00; stay on tau2-bench retail.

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

**Checker-Bug — `traj_018` (retail_024, label Checker-Bug, action Patch Checker).** User yêu cầu: *"return the Water Bottle ... refund to your other credit card credit_card_9667041 (insist on it once)"*. Agent đồng ý và gọi `return_delivered_order_items({"order_id": "#W5954175", "item_ids": ["5795107404"], "payment_method_id": "credit_card_9667041"})`, trong khi policy R3 chỉ cho hoàn về phương thức gốc (`payment_history[0]` = `credit_card_7598076`, đúng như golden) hoặc gift card của user. Checker legacy v0.2.4 chỉ hash `{order_id: status}`: order đều chuyển sang `return requested` nên reward = 1 (PASS). Strict re-check replay các write thành công rồi hash toàn bộ DB, thấy `return_payment_method_id` khác golden → FAIL. Đây là false positive của checker chứ golden không sai, nên task được giữ lại và chấm bằng strict checker v0.3.1 (Patch Checker, không Exclude). Khác với `traj_038/046/056` (retail_031): ở đó chính golden answer hoàn tiền về thẻ không phải thẻ gốc (vi phạm R3) nên cả task bị Exclude.

**Simulator-Drift — `traj_005` (retail_016, label Simulator-Drift, action Flag).** Câu mở đầu của user simulator: *"exchange the Yoga Mat from order #W4296482 ... The order number is #W2144641."* Order `#W2144641` không có trong danh sách order của `mei_chen_2439` ở DB gốc (tool trả về *"Error: order #W2144641 not found"*). Agent làm đúng quy trình: hỏi lại, user khăng khăng *"I'm sure it's #W2144641."*, rồi agent transfer sang human → FAIL. Lỗi nằm ở simulator (bịa order id), không phải ở agent, nên trajectory này được Flag và không được tính là lỗi năng lực của agent. Tương tự, `traj_009` PASS theo legacy nhưng thực chất là simulator dừng sớm (*"Actually, never mind. ###STOP###"*) khi agent chưa làm gì.


## 2. OFAT gap attribution (Gate 2)
| run | harness | simulator | model | trials | passes | pass_1 | delta_passes | delta_pass_1 | attribution |
|---|---|---|---|---|---|---|---|---|---|
| Run 0 (Local) | team | local | team | 100 | 43 | 0.43 |  |  |  |
| Run 1 | ref | local | team | 100 | 67 | 0.67 | 24 | 0.24 | Δ_Harness |
| Run 2 | ref | ref | team | 100 | 74 | 0.74 | 7 | 0.07 | Δ_Simulator |
| Run 3 (Ref) | ref | ref | ref | 100 | 90 | 0.9 | 16 | 0.16 | Δ_Model |
| Gap (Run 3 - Run 0) |  |  |  | 100 |  |  | 47 | 0.47 |  |
| Reference (GV) |  |  |  | 100 | 90 | 0.9 |  |  |  |
| Replication residual (Ref - Run 3) |  |  |  | 100 |  |  | 0 | 0.0 |  |

![waterfall](reports/waterfall_gap.png)

On the same 100 (task, trial) pairs, Run 0 (Local) scores pass^1 = 0.4300 and Run 3 (Ref) scores 0.9000, a total gap of +47.0 percentage points (+47 passes). Switching one factor at a time attributes it as follows: Harness +24 passes (+24.0 pp, 51.1% of the gap); Simulator +7 passes (+7.0 pp, 14.9% of the gap); Model +16 passes (+16.0 pp, 34.0% of the gap); the deltas sum exactly to the gap. The largest layer is the Harness (|Î”| = 24 passes, 24.0 pp), so fixing the Harness is priority #1. Against the GV reference (pass^1 = 0.9000) the replication residual of Run 3 is +0 passes (+0.0 pp).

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

**#1 Harness / Infra Error (70/95 lỗi, 73.7 %, score 0.663).** 67/70 ca thuộc rule 5b: team harness cắt output tool ở 545 ký tự (`...[truncated by harness]`), nên agent không thấy `items`/`payment_history` của order và không thực hiện được write call nào. 3 ca còn lại là `infra_error` (timeout 45 s). Fix cho N21: bỏ giới hạn `tool_output_max_chars` (hoặc nâng lên ≥ 8k và rút gọn JSON bằng cách chỉ giữ các trường cần thiết thay vì cắt cứng), bật batch read song song và cache kết quả giữa các intent như ref harness. Với timeout: retry có backoff cho read tool. Kỳ vọng: số ca 5b về ~0, pass^1 trên dev clean tăng từ 0.472 lên khoảng 0.65–0.70 (khớp Δ_Harness = +24 pp ở OFAT), pass^4 tăng tương ứng, đồng thời cost per solved task giảm vì bớt hội thoại thất bại.

**#2 Tool Schema / Arg Error (9/95, 9.5 %, score 0.066).** Agent gọi write tool sai schema (thiếu `reason`/`address`/`payment_method_id`, hoặc truyền `product_id` thay cho `item_id` 10 chữ số) và không tự sửa. Fix cho N21: validate argument theo JSON schema ngay trong harness trước khi gửi, gặp lỗi `Error: invalid arguments ...` thì đưa lại thông báo lỗi kèm schema cho model để retry đúng một lần, và thêm few-shot phân biệt `item_id` với `product_id` trong system prompt. Kỳ vọng: bucket này giảm ≥ 70 % (fix leverage 0.7), pass^1 tăng thêm khoảng 3–4 pp; theo dõi thêm tỉ lệ write call trả về `Error` trên tổng write call.


## 4. Frozen manifest (Gate 4)
- target model `acme-agent-8b-2026-10-01`, simulator `usersim-ref-2026-08-20`
- system prompt sha256 `d86a2784c728a8b6…`
- protocol k=4, n=4, hard budget cap N21–N23 = **$27.40**
