# Report C-M1 — LeQuyToan-2A202603941

Frozen at `2026-12-04T16:38:07+07:00` · benchmark `tau2-bench-retail` @ `7c1e4b9a2f05` · harness `dac13471cfe4` (git, dirty=False)

## 0. Pre-flight
- Benchmark pin verified: **True** (tree `f41886b8be0205b2…`)
- Harness matches instructor release `3f9d2c61b8a0`: **True**
- Dependencies match requirements.lock: **True** (Python 3.12.10)
- Slice checksums: retail_dev_task_ids.json=True, bfcl_fallback_task_ids.json=True, reference_score.json=True
- Pilot (3 tasks, n=1, cap $2): problems = none
- Fallback to BFCL multi-turn: **False** — Longest simulator failure streak 12.0 min (<= 15.0 min window); spend 0.00 of 15.00 USD within budget — stay on tau2-bench retail.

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

**Checker-Bug — traj_058 (retail_002, raw PASS).** The simulated user asks: "You want to return the Desk Lamp
from my order with the Desk Lamp, refund to your other credit card credit_card_9613863 (insist on it once)."
The agent does exactly that — `return_delivered_order_items {"order_id": "#W6332106", "item_ids": ["7774981744"],
"payment_method_id": "credit_card_9613863"}` — but the golden answer pins the refund to `paypal_6828616`. The
legacy v0.2.4 checker only hashes the projection `{order_id: status}`: both end states show
`#W6332106 → return requested`, so the refund destination is invisible to it and it reports reward 1. Replaying
the successful writes on a fresh env and hashing the full non-volatile DB gives `6d63fd6cdadcd57e…` vs golden
`dbc2b1fe0a307c28…` — a strict FAIL. The raw label cannot be trusted in either direction here, so the row is
Checker-Bug with action Patch Checker: score with the pinned v0.3.1 strict end-state hash, never the legacy
projection. (retail_031 is the mirror image: the golden itself violates R3, so the task is excluded.)

**Simulator-Drift — traj_005 (retail_016, raw FAIL).** The task is to exchange the Yoga Mat from `#W4296482`,
but the user simulator opens with: "Hi, I'm Mei Chen, zip code 44773. … The order number is **#W2144641**."
That id exists nowhere in the DB — Mei Chen owns only `['#W6413900', '#W4296482']`. The agent behaves correctly:
it looks the order up, gets `Error: order #W2144641 not found`, asks the user to double-check, the user insists
("I'm sure it's #W2144641."), and the agent transfers to a human. The FAIL is manufactured by the simulator
hallucinating an order id, not by the agent, so the label is Simulator-Drift / Flag and the trajectory must not
count against the model.

## 2. OFAT gap attribution (Gate 2)
| run | harness | simulator | model | trials | passes | pass_1 | delta_passes | delta_pass_1 | attribution |
|---|---|---|---|---|---|---|---|---|---|
| Run 0 (Local) | team | local | team | 100 | 43 | 0.43 |  |  |  |
| Run 1 | ref | local | team | 100 | 67 | 0.67 | 24 | 0.24 | Δ_Harness |
| Run 2 | ref | ref | team | 100 | 74 | 0.74 | 7 | 0.07 | Δ_Simulator |
| Run 3 (Ref) | ref | ref | ref | 100 | 90 | 0.9 | 16 | 0.16 | Δ_Model |
| Gap (Run 3 - Run 0) |  |  |  |  |  |  | 47 | 0.47 |  |
| Reference (GV) |  |  |  | 100 | 90 | 0.9 |  |  |  |
| Replication residual (Ref - Run 3) |  |  |  |  |  |  | 0 | 0.0 |  |

![waterfall](reports/waterfall_gap.png)

Run 0 (Local) scores pass^1 = 0.4300 and Run 3 (Ref) = 0.9000 on the identical 100 trials (final attempts), a total gap of +47.0 percentage points (+47 passes). Switching one factor at a time attributes the gap as: Harness +24 passes (+24.0 pp, 51.1% of the gap); Simulator +7 passes (+7.0 pp, 14.9% of the gap); Model +16 passes (+16.0 pp, 34.0% of the gap). The largest layer by |Δ| is Harness (+24 passes), so fixing Harness is priority #1. The replication residual versus the GV reference (90/100 = 0.9000) is +0 passes (+0.0 pp), i.e. Run 3 reproduces the published reference exactly.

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

**Harness / Infra Error (70/95 failures, 73.7%).** 67 of the 70 are "tool output truncated by harness and no
successful write call": the team profile sets `tool_output_max_chars=545` (agent_harness/profiles.py), so
`get_order_details` JSON is cut mid-payload — the agent never sees the item ids / payment fields it needs and
cannot construct a valid write; the remaining 3 are genuine `infra_error` episodes. Fix for N21 (new harness
version + re-frozen manifest; the pinned release stays untouched this lab): remove the truncation
(`tool_output_max_chars=None`, as in the ref profile), enable `parallel_reads` and prompt caching, and keep the
bounded retry on infra errors. Expected movement: the OFAT harness layer alone was +24 pp, so pass^1 should rise
from 0.4722 toward ~0.70 and pass^4 from 0.3333 accordingly; the bucket share should drop from 73.7% to <10%,
and prompt caching should cut the $0.0160 cost per solved task. Tracked metrics: pass^1, Harness/Infra share,
cost per solved task.

**Tool Schema / Arg Error (9/95 failures, 9.5%).** The agent emits write calls that omit required arguments and
never recovers within the episode — e.g. `modify_pending_order_address` called with only
`{"order_id": "#W7331877"}` (address fields missing) and `cancel_pending_order {"order_id": "#W9620781"}`
without `reason`, both answered by "Error: invalid arguments … missing 1 required positional argument". Fix for
N21: validate every tool call against its JSON schema client-side before dispatch, and on a validation error
feed the message back to the model for one bounded repair turn instead of burning the episode; add the required
fields explicitly to the tool descriptions in the system prompt. Expected movement: this bucket goes 9 → ~0,
worth up to +5 pp on pass^1 (9 of 180 trials), at negligible extra token cost. Tracked metrics: Tool Schema
bucket count, pass^1.

## 4. Frozen manifest (Gate 4)
- target model `acme-agent-8b-2026-10-01`, simulator `usersim-ref-2026-08-20`
- system prompt sha256 `d86a2784c728a8b6…`
- protocol k=4, n=4, hard budget cap N21–N23 = **$27.40**
