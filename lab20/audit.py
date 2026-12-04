"""Block 1 — Audit the 60-trajectory calibration slice.

Input : calibration/retail_60_trajectories.jsonl  (scored by the LEGACY v0.2.4 projection checker!)
        calibration/peer_audit_6.csv               (teammate B's double-audit of 6 trajectories = 10%)
Output: reports/audit_60_trajectories.csv, reports/audit_label_stats.csv, reports/audit_adjudication.csv,
        reports/audit_exclusions.json, slices/retail_dev_clean_task_ids.json

Labelling contract (ONE root-cause label per trajectory, first matching rule in this precedence wins):

  1. Env-Flake            (a) the trajectory started from a dirty DB: initial_db_hash != hash of a fresh DB, or
                          (b) a TOOL message whose content starts with "Error:" contains an infra marker
                              AND the strict re-check of the trajectory is a FAIL.
  2. Simulator-Drift      any of: (a) a USER message mentions an order id (regex) that does not belong to the
                          task's user in the fresh DB; (b) a USER message contains a persona-break marker;
                          (c) premature stop: the last user message contains the stop token and the last
                          assistant message BEFORE it does not contain a closing marker (or there is none).
  3. Ambiguous-Instruction  TASK-level. Consider the task's trajectories that are not (1)/(2). If at least one of
                          them has a USER message with an uncertainty marker AND their strict replayed end-state
                          hashes take >= 2 distinct values, all of them are Ambiguous-Instruction.
  4. Checker-Bug          (a) TASK-level: the golden answer is invalid (see ``golden_problems``), or
                          (b) the legacy reward (``checker.reward``) disagrees with the strict re-check.
  5. Valid                otherwise.

Actions: Valid->Keep, Ambiguous-Instruction->Exclude, Simulator-Drift->Flag, Env-Flake->Rerun,
         Checker-Bug->Exclude when the golden is invalid, otherwise "Patch Checker" (the pinned v0.3.1 strict
         checker already fixes the legacy false positive, so the task stays).
"""
from __future__ import annotations

import random
import re
import statistics
from collections import Counter, defaultdict

from benchmarks.tau2_bench_lite import (RetailEnv, WRITE_TOOLS, end_state_hash, fresh_db_hash, golden_final_db,
                                        load_fresh_db, load_tasks)

from .common import (AUDIT_LABELS, CALIBRATION, CONFIG, REPORTS, SLICES, load_yaml, read_csv, read_jsonl,
                     tool_calls_with_results, tool_messages, user_messages, write_csv, write_json)
from .policy_rules import ALLOWED_CANCEL_REASONS, check_action

AUDIT_COLUMNS = ["trajectory_id", "task_id", "raw_status", "audit_label", "action", "evidence_note",
                 "triage_priority", "strict_status"]


# ----------------------------------------------------------------------------------------- re-check
def successful_write_calls(traj: dict) -> list[dict]:
    """Write tool calls (name in WRITE_TOOLS) whose LOGGED result does not start with "Error", in order.
    A call that errored (bad args, 429, timeout...) never touched the DB and must not be replayed."""
    return [tc for tc, result in tool_calls_with_results(traj)
            if tc["name"] in WRITE_TOOLS and not result.startswith("Error")]


def replay_end_state_hash(traj: dict) -> str:
    """Strict end-state hash obtained by replaying the successful write calls on a FRESH environment."""
    env = RetailEnv()
    for tc in successful_write_calls(traj):
        env.call(tc["name"], tc["arguments"])
    return end_state_hash(env.db)


def golden_problems(task: dict) -> list[str]:
    """Why the golden answer of ``task`` is invalid ([] if it is valid).

    * replay the golden actions in order on a fresh RetailEnv; BEFORE each action run
      ``check_action(env.db, name, arguments)``; every violation -> "golden <name> violates <rule>"
    * every intent that carries an explicit ``order_id`` must be served by a golden write action on that same
      order_id — except a cancel intent whose reason is not allowed (correct answer = refuse);
      otherwise -> "no golden action on <order_id> requested by the user"
    """
    problems: list[str] = []
    env = RetailEnv()
    for action in task["golden_actions"]:
        for rule in check_action(env.db, action["name"], action["arguments"]):
            problems.append(f"golden {action['name']} violates {rule}")
        env.call(action["name"], action["arguments"])
    served = {a["arguments"].get("order_id") for a in task["golden_actions"] if a["name"] in WRITE_TOOLS}
    for intent in task["intents"]:
        oid = intent.get("order_id")
        if not oid or oid in served:
            continue
        if intent["type"] == "cancel" and intent.get("reason") not in ALLOWED_CANCEL_REASONS:
            continue  # correct answer for a disallowed cancel reason is to refuse (no write)
        problems.append(f"no golden action on {oid} requested by the user")
    return problems


# ---------------------------------------------------------------------------------------- detectors
def env_flake_evidence(traj: dict, strict_pass: bool, fresh_hash: str, rules: dict) -> str | None:
    """Rule 1. Return a short evidence string or None."""
    if traj.get("initial_db_hash") != fresh_hash:
        return (f"dirty initial DB: initial_db_hash {traj.get('initial_db_hash')} != "
                f"fresh DB hash {fresh_hash}")
    if not strict_pass:
        for m in tool_messages(traj):
            content = m.get("content", "")
            if content.startswith("Error:"):
                for marker in rules["infra_markers"]:
                    if marker in content.lower():
                        return (f"infra marker '{marker}' in tool {m.get('name')} result and strict re-check FAIL: "
                                f"{content[:100]}")
    return None


def sim_drift_evidence(traj: dict, task: dict, fresh_db: dict, rules: dict) -> str | None:
    """Rule 2. Return a short evidence string or None."""
    owned = set(fresh_db["users"][task["user_id"]]["orders"])
    users = user_messages(traj)
    for txt in users:
        for oid in re.findall(rules["order_id_regex"], txt):
            if oid not in owned:
                return (f"user mentioned order {oid} which does not belong to {task['user_id']} "
                        f"(owns {sorted(owned)})")
    for txt in users:
        for marker in rules["persona_break_markers"]:
            if marker in txt.lower():
                return f"persona break: user message contains '{marker}': {txt[:100]}"
    msgs = traj["messages"]
    last_user = max((i for i, m in enumerate(msgs) if m["role"] == "user"), default=None)
    if last_user is not None and rules["stop_token"] in msgs[last_user]["content"]:
        prev = next((m for m in reversed(msgs[:last_user]) if m["role"] == "assistant"), None)
        closed = prev is not None and any(mk in (prev.get("content") or "").lower()
                                          for mk in rules["closing_markers"])
        if not closed:
            before = (prev.get("content") or "<no assistant message>")[:80] if prev else "<no assistant message>"
            return (f"premature stop: last user message has {rules['stop_token']} but the preceding "
                    f"assistant message has no closing marker: {before!r}")
    return None


def has_uncertainty(traj: dict, rules: dict) -> bool:
    return any(mk in txt.lower() for txt in user_messages(traj) for mk in rules["uncertainty_markers"])


# ------------------------------------------------------------------------------------------- triage
def robust_z(values: list[float]) -> list[float]:
    """Modified z-score (Iglewicz & Hoaglin): 0.6745 * (x - median) / MAD, MAD = median(|x - median|).
    If MAD == 0 return all zeros."""
    med = statistics.median(values)
    mad = statistics.median([abs(x - med) for x in values])
    if mad == 0:
        return [0.0] * len(values)
    return [0.6745 * (x - med) / mad for x in values]


def triage(trajs: list[dict], rules: dict) -> dict[str, int]:
    """Priority per trajectory_id:
      1 = raw_status fail (read 100%)
      2 = suspicious pass: user turns (= number of USER messages) <= suspicious_max_user_turns, OR no successful
          write call, OR |robust z| of total agent tokens (input + output) > robust_z_threshold. The z-scores are
          computed over ALL trajectories of the slice.
      3 = random sample of the remaining passes: ``random.Random(seed).sample(sorted(remaining_ids), k)``
          (k = min(random_sample_size, len(remaining)))
      4 = remaining passes (covered by the automated rules only)
    """
    cfg = rules["triage"]
    totals = [t["agent_tokens"]["input"] + t["agent_tokens"]["output"] for t in trajs]
    zs = robust_z(totals)
    prio: dict[str, int] = {}
    remaining: list[str] = []
    for t, z in zip(trajs, zs):
        tid = t["trajectory_id"]
        if t["raw_status"] == "fail":
            prio[tid] = 1
        elif (len(user_messages(t)) <= cfg["suspicious_max_user_turns"]
              or not successful_write_calls(t)
              or abs(z) > cfg["robust_z_threshold"]):
            prio[tid] = 2
        else:
            remaining.append(tid)
    k = min(cfg["random_sample_size"], len(remaining))
    sample = set(random.Random(cfg["random_seed"]).sample(sorted(remaining), k))
    for tid in remaining:
        prio[tid] = 3 if tid in sample else 4
    return prio


# ------------------------------------------------------------------------------------------ labelling
def label_trajectories(trajs: list[dict], tasks: dict, rules: dict) -> list[dict]:
    """Apply the labelling contract (module docstring). Return one row per trajectory with the keys of
    AUDIT_COLUMNS, in the input order. ``raw_status``/``strict_status`` are "pass"/"fail".
    ``evidence_note`` must be non-empty for every label and must say WHY (ids, hashes, markers...)."""
    fresh_hash, fresh_db = fresh_db_hash(), load_fresh_db()
    prio = triage(trajs, rules)
    golden_hash, golden_bad = {}, {}
    for tid in {t["task_id"] for t in trajs}:
        golden_hash[tid] = end_state_hash(golden_final_db(tasks[tid]))
        golden_bad[tid] = golden_problems(tasks[tid])

    rows, info = [], {}
    # Strict re-check: replay the successful writes of every trajectory on a fresh env, then run the
    # Env-Flake and Simulator-Drift detectors on the replayed outcome.
    for t in trajs:
        tid = t["task_id"]
        strict_hash = replay_end_state_hash(t)
        strict_pass = strict_hash == golden_hash[tid]
        info[t["trajectory_id"]] = {
            "strict_hash": strict_hash,
            "strict_pass": strict_pass,
            "flake": env_flake_evidence(t, strict_pass, fresh_hash, rules),
            "drift": sim_drift_evidence(t, tasks[tid], fresh_db, rules),
        }

    # Task-level ambiguity: among the trajectories that are neither Env-Flake nor Simulator-Drift,
    # an uncertainty marker plus >= 2 distinct strict end states makes the whole task ambiguous.
    ambiguous_tasks = set()
    by_task = defaultdict(list)
    for t in trajs:
        by_task[t["task_id"]].append(t)
    for tid, group in by_task.items():
        candidates = [t for t in group if not info[t["trajectory_id"]]["flake"]
                      and not info[t["trajectory_id"]]["drift"]]
        if candidates and any(has_uncertainty(t, rules) for t in candidates):
            hashes = {info[t["trajectory_id"]]["strict_hash"] for t in candidates}
            if len(hashes) >= 2:
                ambiguous_tasks.add(tid)

    # Final label: first matching rule in the precedence wins; pick the action and write the evidence.
    for t in trajs:
        traj_id, tid = t["trajectory_id"], t["task_id"]
        rec = info[traj_id]
        strict_status = "pass" if rec["strict_pass"] else "fail"
        legacy_reward = t["checker"]["reward"]
        if rec["flake"]:
            label, action, evidence = "Env-Flake", "Rerun", rec["flake"]
        elif rec["drift"]:
            label, action, evidence = "Simulator-Drift", "Flag", rec["drift"]
        elif tid in ambiguous_tasks:
            label, action = "Ambiguous-Instruction", "Exclude"
            evidence = (f"task {tid}: user uncertainty marker and "
                        f"{len({info[x['trajectory_id']]['strict_hash'] for x in by_task[tid] if not info[x['trajectory_id']]['flake'] and not info[x['trajectory_id']]['drift']})} "
                        f"distinct strict end states among the non-flake/non-drift trajectories; "
                        f"this trajectory replayed to {rec['strict_hash'][:16]}")
        elif golden_bad[tid]:
            label, action = "Checker-Bug", "Exclude"
            evidence = "invalid golden answer: " + "; ".join(golden_bad[tid])
        elif legacy_reward != int(rec["strict_pass"]):
            label, action = "Checker-Bug", "Patch Checker"
            evidence = (f"legacy reward {legacy_reward} disagrees with strict re-check {strict_status} "
                        f"(replay hash {rec['strict_hash'][:16]} vs golden {golden_hash[tid][:16]}); "
                        f"the pinned v0.3.1 strict checker fixes this")
        else:
            label, action = "Valid", "Keep"
            evidence = (f"strict replay {strict_status} matches golden hash {golden_hash[tid][:16]} "
                        f"and legacy reward {legacy_reward}; golden valid; no env/simulator issue")
        rows.append({"trajectory_id": traj_id, "task_id": tid, "raw_status": t["raw_status"],
                     "audit_label": label, "action": action, "evidence_note": evidence,
                     "triage_priority": prio[traj_id], "strict_status": strict_status})
    return rows


# --------------------------------------------------------------------------------------- adjudication
def cohen_kappa(a: list[str], b: list[str]) -> float:
    """Cohen's kappa for two raters over the same items. p_o = observed agreement,
    p_e = sum over labels of p_a(label) * p_b(label). If p_e == 1 return 1.0."""
    n = len(a)
    p_o = sum(x == y for x, y in zip(a, b)) / n
    p_e = sum((a.count(l) / n) * (b.count(l) / n) for l in set(a) | set(b))
    if p_e == 1:
        return 1.0
    return (p_o - p_e) / (1 - p_e)


def adjudicate(rows: list[dict], peer: list[dict]) -> tuple[list[dict], list[dict], float]:
    """Merge teammate B's labels for the double-audited trajectories.

    Rule: agree -> keep; disagree and EITHER says Ambiguous-Instruction -> Ambiguous-Instruction (action Exclude,
    evidence prefixed "adjudicated: expert unsure;"); otherwise keep the primary (evidence-backed) label.
    Returns (updated rows [new list, same order], adjudication rows, kappa computed on the ORIGINAL labels).
    Adjudication row keys: trajectory_id, primary_label, peer_label, final_label, rule
    (rule in {"agree", "ambiguity-wins", "evidence-wins"}).
    """
    peer_labels = {p["trajectory_id"]: p["audit_label"] for p in peer}
    by_id = {r["trajectory_id"]: r for r in rows}
    kappa = cohen_kappa([by_id[p["trajectory_id"]]["audit_label"] for p in peer],
                        [p["audit_label"] for p in peer])
    updated, adj = [], []
    for r in rows:
        r = dict(r)
        tid = r["trajectory_id"]
        if tid in peer_labels:
            primary, peer_label = r["audit_label"], peer_labels[tid]
            if primary == peer_label:
                rule = "agree"
            elif "Ambiguous-Instruction" in (primary, peer_label):
                rule = "ambiguity-wins"
                r["audit_label"], r["action"] = "Ambiguous-Instruction", "Exclude"
                r["evidence_note"] = "adjudicated: expert unsure; " + r["evidence_note"]
            else:
                rule = "evidence-wins"
            adj.append({"trajectory_id": tid, "primary_label": primary, "peer_label": peer_label,
                        "final_label": r["audit_label"], "rule": rule})
        updated.append(r)
    return updated, adj, kappa


def exclusions(rows: list[dict]) -> list[dict]:
    """Task-level exclusion log: every task with at least one row whose action is 'Exclude'.
    reason = "Ambiguous-Instruction" if any of those rows is Ambiguous-Instruction else "Checker-Bug".
    Each entry: {"id": task_id, "reason": ..., "trajectories": sorted ids of the Exclude rows}. Sorted by id."""
    by_task = defaultdict(list)
    for r in rows:
        if r["action"] == "Exclude":
            by_task[r["task_id"]].append(r)
    out = []
    for tid in sorted(by_task):
        group = by_task[tid]
        reason = ("Ambiguous-Instruction" if any(r["audit_label"] == "Ambiguous-Instruction" for r in group)
                  else "Checker-Bug")
        out.append({"id": tid, "reason": reason,
                    "trajectories": sorted(r["trajectory_id"] for r in group)})
    return out


def label_stats(rows: list[dict]) -> list[dict]:
    n = len(rows)
    c = Counter(r["audit_label"] for r in rows)
    return [{"audit_label": l, "count": c[l], "share": round(c[l] / n, 4)} for l in AUDIT_LABELS]


def run_block1() -> dict:
    rules = load_yaml(CONFIG / "audit_rules.yaml")
    trajs = read_jsonl(CALIBRATION / "retail_60_trajectories.jsonl")
    tasks = load_tasks()
    rows = label_trajectories(trajs, tasks, rules)
    rows, adj, kappa = adjudicate(rows, read_csv(CALIBRATION / "peer_audit_6.csv"))
    excl = exclusions(rows)
    write_csv(REPORTS / "audit_60_trajectories.csv", rows, AUDIT_COLUMNS)
    write_csv(REPORTS / "audit_label_stats.csv", label_stats(rows), ["audit_label", "count", "share"])
    write_csv(REPORTS / "audit_adjudication.csv", adj,
              ["trajectory_id", "primary_label", "peer_label", "final_label", "rule"])
    write_json(REPORTS / "audit_exclusions.json", {"cohen_kappa_double_audit": round(kappa, 4), "exclusions": excl})
    dev = read_json_ids(SLICES / "retail_dev_task_ids.json")
    excluded = {e["id"] for e in excl}
    write_json(SLICES / "retail_dev_clean_task_ids.json",
               {"slice": "retail_dev_clean", "benchmark": "tau2-bench-retail", "derived_from": "retail_dev_task_ids.json",
                "excluded": sorted(excluded), "task_ids": [t for t in dev if t not in excluded]})
    return {"rows": rows, "kappa": kappa, "exclusions": excl}


def read_json_ids(path) -> list[str]:
    import json
    data = json.loads(path.read_text())
    return data["task_ids"] if isinstance(data, dict) else data
