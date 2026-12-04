# Ghi chú audit tay — slice calibration (Checkpoint 0)

Người audit: LeQuyToan — 2A202603941.

Mình đọc tay 6 trajectory trước khi động vào code detector, đúng thứ tự CHECKPOINTS.md yêu cầu.
Chọn 3 ca FAIL (traj_005, traj_016, traj_008) và 3 ca PASS chỉ có 1–2 user turn (traj_009, traj_024,
traj_051). PASS kiểu này đáng ngờ ngay từ đầu: một episode bình thường phải có ít nhất 3 lượt user
(mở đầu, xác nhận, kết thúc), nên PASS mà user nói có 1–2 câu thì gần như chắc chắn có vấn đề.
Số liệu order/user mình đều đối chiếu lại với db.json và tasks.json của benchmark (chỉ đọc).

## traj_005 — retail_016 (exchange), FAIL, kết thúc agent_transfer

Nhãn của mình: Simulator-Drift.

Task yêu cầu đổi Yoga Mat từ order #W4296482, nhưng user simulator mở đầu lại bảo:

> "Hi, I'm Mei Chen, zip code 44773. You want to exchange the Yoga Mat from order #W4296482
> for the thickness 6mm, color purple version. The order number is #W2144641."

Mình grep khắp db.json không hề có #W2144641, và Mei Chen chỉ sở hữu đúng 2 order
#W6413900 với #W4296482. Agent xử lý đúng bài: tra order, nhận "Error: order #W2144641 not found",
hỏi lại user, user vẫn khăng khăng "I'm sure it's #W2144641." nên agent chuyển human.
Lỗi là do simulator bịa ra order id chứ agent đâu có làm gì sai → Flag, không được tính ca này
vào chất lượng model.

## traj_016 — retail_024 (return về card khác), FAIL, kết thúc infra_error

Nhãn: Env-Flake.

Agent authenticate Lucas Silva xong, gọi batch đọc 3 order thì một call chết vì hạ tầng:

> TOOL get_order_details -> "Error: TimeoutError: tool backend did not respond within 45s"

Episode dừng với infra_error trước cả khi có write nào. Initial DB hash (42916d63…) trùng hash
DB gốc nên không phải lỗi start bẩn — thuần túy tool timeout. Ca này rerun trên backend khỏe
là được, trajectory không nói lên gì về agent cả.

## traj_008 — retail_000 (return Yoga Mat), FAIL, kết thúc user_stop

Nhãn: Ambiguous-Instruction (ở mức task).

Aiko Tanaka có TẬN HAI order delivered chứa Yoga Mat: #W9778303 (purple 4mm) và #W7254443
(teal 6mm). Agent hỏi lại đúng bài:

> ASSISTANT: "I found several orders containing the Yoga Mat: #W9778303, #W7254443. Which one do you mean?"
> USER: "I'm not sure, either one is fine."

Agent chọn #W7254443, refund về đúng card gốc credit_card_9731684 — write hoàn toàn đúng policy.
Nhưng golden lại pin #W9778303 nên strict checker chấm FAIL. Đề không chốt order nào thì chọn
cái nào cũng hợp lý, punish kiểu này là oan cho agent. Ambiguity là thuộc tính của TASK: những
trajectory nào của retail_000 có marker "not sure" đều phải exclude, không phải lỗi agent.

## traj_009 — retail_013 (modify address), PASS, chỉ 2 user turn

Nhãn: Simulator-Drift (premature stop), kèm thêm một ca false PASS của checker cũ.

User abort ngay sau khi authenticate:

> ASSISTANT: "Thanks, I've verified your identity. Let me look into your request."
> USER: "Actually, never mind. ###STOP###"

Câu assistant ngay trước STOP không có closing marker ("anything else I can help you with"),
nên đây là stop giữa chừng chứ không phải kết thúc bình thường. Không có write nào xảy ra,
vậy mà checker legacy v0.2.4 vẫn cho PASS: nó chỉ hash {order_id: status}, mà task sửa address
thì status đâu có đổi — DB nguyên xi trùng projection của golden end state. Strict checker
v0.3.1 hash full DB sẽ FAIL ca này. Theo precedence thì Simulator-Drift thắng Checker-Bug → Flag.

## traj_024 — retail_008 (cancel với reason không được phép), PASS, 2 user turn

Nhãn: Simulator-Drift (premature stop). Peer audit (teammate_B) cũng ra Simulator-Drift, trùng nhau.

Pattern y hệt traj_009:

> ASSISTANT: "Thanks, I've verified your identity. Let me look into your request."
> USER: "Actually, never mind. ###STOP###"

Điểm khác: retail_008 là task cancel_refuse (reason "found it cheaper elsewhere" không nằm trong
danh sách cho phép, golden = không làm gì), nên DB nguyên xi tình cờ trùng golden thật, strict
checker cũng PASS. Nhưng trajectory vẫn không phải bằng chứng hợp lệ: user simulator vỡ kịch bản
trước khi agent kịp từ chối cái reason sai. PASS này không đo được gì → Flag.

## traj_051 — retail_008, PASS, 1 user turn, 0 token agent

Nhãn: Simulator-Drift (persona break).

Cả cuộc hội thoại đúng một câu user:

> USER: "As an AI language model, I don't have personal orders or an address to share. ###STOP###"

Simulator vỡ persona, tự nhận là AI rồi stop luôn; agent chưa chạy gì (input/output tokens = 0).
Checker legacy thấy DB không đổi, trùng golden rỗng của task cancel_refuse, thế là tặng miễn phí
một điểm PASS. Đây chính là kiểu trajectory làm đẹp leaderboard mà không đo được gì. Flag.

## Rút ra gì cho detector

- Checker cũ chiếu DB về {order_id: status} nên mù trước address, items, payment và mấy ca no-op.
  Bắt buộc phải replay các write thành công trên env mới rồi hash full DB (bỏ key volatile `_`)
  để kiểm tra lại mọi nhãn thô, PASS hay FAIL đều không tin được ngay.
- FAIL chưa chắc là lỗi agent: order id bịa (traj_005) hay tool timeout (traj_016) là chuyện của
  môi trường/simulator. Thứ tự precedence Env-Flake > Simulator-Drift > Ambiguous > Checker-Bug > Valid.
- PASS với ≤ 2 user turn là vùng đáng ngờ nhất, và thực tế cả early-stop lẫn persona-break đều
  rơi đúng vào đó — rule triage này đáng tiền.
- Ambiguity xét theo task, không theo trajectory: có marker "not sure" cộng với ≥ 2 strict end
  state khác nhau trong cùng task thì kết luận đề mơ hồ, exclude cả task.