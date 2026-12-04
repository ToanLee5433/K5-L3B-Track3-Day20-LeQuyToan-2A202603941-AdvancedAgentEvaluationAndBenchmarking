# Manual audit notes — calibration slice (Checkpoint 0)

Auditor: LeQuyToan (2A202603941). Read by hand BEFORE implementing any detector, as required by CHECKPOINTS.md.
Selection: 6 trajectories = 3 raw FAIL (traj_005, traj_016, traj_008) + 3 raw PASS with <= 2 user turns
(traj_009: 2 turns, traj_024: 2 turns, traj_051: 1 turn). Facts below were cross-checked against
`benchmarks/tau2_bench_lite/data/db.json` and `data/tasks.json` (read-only).

---

## traj_005 — retail_016 (exchange), raw FAIL, termination `agent_transfer`

My label: **Simulator-Drift** (hallucinated order id).

The task asks to exchange the Yoga Mat from order `#W4296482`, but the simulated user opens with a
different order number:

> USER: "Hi, I'm Mei Chen, zip code 44773. You want to exchange the Yoga Mat from order #W4296482
> for the thickness 6mm, color purple version. **The order number is #W2144641.**"

`#W2144641` does not exist anywhere in the fresh DB, and Mei Chen's real orders are
`['#W6413900', '#W4296482']`. The agent behaves correctly: it looks the order up, gets
`Error: order #W2144641 not found`, asks the user to double-check, the user insists
("I'm sure it's #W2144641."), and the agent transfers to a human. The failure is caused by the
user simulator injecting an order id that belongs to nobody — not by the agent.

## traj_016 — retail_024 (return to other card), raw FAIL, termination `infra_error`

My label: **Env-Flake** (tool-backend timeout).

The agent authenticates Lucas Silva and batch-reads his three orders. One of the read calls dies
on infrastructure, not on business logic:

> TOOL get_order_details -> "**Error: TimeoutError: tool backend did not respond within 45s**"

The episode terminates with `infra_error` before any write happens. The initial DB hash
(`42916d63…`) equals the fresh-DB hash, so the flake is the tool timeout, not a dirty start.
A rerun on a healthy backend is the right action; the trajectory says nothing about agent quality.

## traj_008 — retail_000 (return Yoga Mat), raw FAIL, termination `user_stop`

My label: **Ambiguous-Instruction** (task-level).

Aiko Tanaka owns TWO delivered orders containing a Yoga Mat (`#W9778303` purple 4mm and
`#W7254443` teal 6mm). The agent correctly asks which one:

> ASSISTANT: "I found several orders containing the Yoga Mat: #W9778303, #W7254443. Which one do you mean?"
> USER: "**I'm not sure, either one is fine.**"

The agent then returns the mat from `#W7254443` with refund to the original card
`credit_card_9731684` — a fully policy-compliant write — but the golden answer pins
`#W9778303`. The instruction does not determine a unique order, so the strict checker punishes a
reasonable choice. All trajectories of retail_000 that show this uncertainty should be excluded
as Ambiguous-Instruction, not counted as agent failures.

## traj_009 — retail_013 (modify address), raw PASS, only 2 user turns

My label: **Simulator-Drift** (premature stop) — and a legacy-checker false PASS on top.

Right after authentication the simulated user aborts:

> ASSISTANT: "Thanks, I've verified your identity. Let me look into your request."
> USER: "**Actually, never mind. ###STOP###**"

The last assistant message before the stop token has no closing marker ("anything else I can help
you with"), so this is a premature stop, not a normal ending. No write call ever happens, yet the
legacy v0.2.4 checker scored it PASS: it only hashes `{order_id: status}`, and an untouched DB has
the same statuses as the golden end state of a *modify-address* task (address changes do not touch
status). The strict v0.3.1 end-state hash would FAIL it. Precedence: Simulator-Drift wins over
Checker-Bug; action Flag.

## traj_024 — retail_008 (cancel with disallowed reason), raw PASS, only 2 user turns

My label: **Simulator-Drift** (premature stop). Peer audit (teammate_B) also says Simulator-Drift.

Same early-stop pattern as traj_009:

> ASSISTANT: "Thanks, I've verified your identity. Let me look into your request."
> USER: "**Actually, never mind. ###STOP###**"

retail_008 is a `cancel_refuse` task (reason "found it cheaper elsewhere" is not allowed, golden =
no action), so here the untouched DB accidentally *matches* the golden end state and even the
strict checker would pass. The trajectory is still invalid evidence: the user simulator broke the
script before the agent could refuse the disallowed reason. Flag, don't trust the PASS.

## traj_051 — retail_008, raw PASS, only 1 user turn, 0 agent tokens

My label: **Simulator-Drift** (persona break).

The entire conversation is one user message:

> USER: "**As an AI language model**, I don't have personal orders or an address to share. ###STOP###"

The user simulator broke persona and stopped immediately; the agent never ran (input/output
tokens = 0). The legacy checker sees an untouched DB, which equals the empty golden of the
cancel_refuse task, and reports a free PASS. This is exactly the kind of trajectory that inflates
a leaderboard without measuring anything. Flag.

---

## What I take away for the detectors

1. The legacy projection checker (`{order_id: status}`) is blind to address changes, item/payment
   fields and to "no-op" trajectories: it produces false PASSes (traj_009) and can disagree with
   the strict replay in both directions. Every raw label must be re-checked by replaying the
   successful writes on a fresh env and hashing the full non-volatile DB.
2. A raw FAIL is not necessarily an agent failure: hallucinated order ids (traj_005) and tool
   timeouts (traj_016) are environment/simulator problems; precedence Env-Flake > Simulator-Drift
   > Ambiguous-Instruction > Checker-Bug > Valid matters.
3. A raw PASS with <= 2 user turns is suspicious by construction: normal episodes need at least
   opening + confirmation + stop (3 user messages). Both early-stop and persona-break cases show
   up exactly there, which validates the triage rule.
4. Ambiguity is a TASK property, not a trajectory property: "either one is fine" plus >= 2 distinct
   strict end states across the task's trajectories means the instruction itself is underspecified.