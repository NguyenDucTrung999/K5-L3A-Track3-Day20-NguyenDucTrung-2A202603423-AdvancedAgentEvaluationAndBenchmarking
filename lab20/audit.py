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
                     tool_calls_with_results, user_messages, write_csv, write_json)
from .policy_rules import ALLOWED_CANCEL_REASONS, check_action

AUDIT_COLUMNS = ["trajectory_id", "task_id", "raw_status", "audit_label", "action", "evidence_note",
                 "triage_priority", "strict_status"]


# ----------------------------------------------------------------------------------------- re-check
def successful_write_calls(traj: dict) -> list[dict]:
    """Write tool calls (name in WRITE_TOOLS) whose LOGGED result does not start with "Error", in order.
    A call that errored (bad args, 429, timeout...) never touched the DB and must not be replayed."""
    calls: list[dict] = []
    for tool_call, result_content in tool_calls_with_results(traj):
        if tool_call.get("name") in WRITE_TOOLS and not result_content.startswith("Error"):
            calls.append(tool_call)
    return calls


def replay_end_state_hash(traj: dict) -> str:
    """Strict end-state hash obtained by replaying the successful write calls on a FRESH environment."""
    env = RetailEnv()
    for tool_call in successful_write_calls(traj):
        env.call(tool_call["name"], tool_call["arguments"])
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
    touched_order_ids: set[str] = set()

    for action in task.get("golden_actions", []):
        action_name = action["name"]
        arguments = action["arguments"]
        violated_rules = check_action(env.db, action_name, arguments)
        for rule_id in violated_rules:
            problems.append(f"golden {action_name} violates {rule_id}")
        if action_name in WRITE_TOOLS and "order_id" in arguments:
            touched_order_ids.add(arguments["order_id"])
        env.call(action_name, arguments)

    for intent in task.get("intents", []):
        order_id = intent.get("order_id")
        if not order_id:
            continue
        is_disallowed_cancel = (
            intent.get("type") == "cancel"
            and intent.get("reason") not in ALLOWED_CANCEL_REASONS
        )
        if is_disallowed_cancel:
            continue
        if order_id not in touched_order_ids:
            problems.append(f"no golden action on {order_id} requested by the user")

    return problems


# ---------------------------------------------------------------------------------------- detectors
def env_flake_evidence(traj: dict, strict_pass: bool, fresh_hash: str, rules: dict) -> str | None:
    """Rule 1. Return a short evidence string or None."""
    initial_hash = traj.get("initial_db_hash")
    if initial_hash != fresh_hash:
        return f"dirty initial DB ({str(initial_hash)[:12]} != {fresh_hash[:12]})"

    if not strict_pass:
        infra_markers = [marker.lower() for marker in rules["infra_markers"]]
        for message in traj.get("messages", []):
            if message.get("role") == "tool":
                content = message.get("content", "")
                if content.startswith("Error:"):
                    lowered = content.lower()
                    for marker in infra_markers:
                        if marker in lowered:
                            return f"tool infra error '{marker}' caused strict fail"
    return None


def sim_drift_evidence(traj: dict, task: dict, fresh_db: dict, rules: dict) -> str | None:
    """Rule 2. Return a short evidence string or None."""
    user_id = task["user_id"]
    allowed_orders = set(fresh_db.get("users", {}).get(user_id, {}).get("orders", []))
    order_pattern = re.compile(rules["order_id_regex"])
    persona_markers = [marker.lower() for marker in rules["persona_break_markers"]]
    closing_markers = [marker.lower() for marker in rules["closing_markers"]]
    stop_token = rules["stop_token"]

    messages = traj.get("messages", [])
    last_user_index: int | None = None
    for index, message in enumerate(messages):
        if message.get("role") != "user":
            continue
        last_user_index = index
        content = message.get("content", "")
        for order_id in order_pattern.findall(content):
            if order_id not in allowed_orders:
                return f"user mentioned unknown order {order_id} not owned by {user_id}"
        lowered = content.lower()
        for marker in persona_markers:
            if marker in lowered:
                return f"user simulator persona break ('{marker}')"

    if last_user_index is not None and stop_token in messages[last_user_index].get("content", ""):
        last_assistant_before_stop: str | None = None
        for index in range(last_user_index - 1, -1, -1):
            if messages[index].get("role") == "assistant":
                last_assistant_before_stop = messages[index].get("content", "")
                break
        if last_assistant_before_stop is None:
            return "premature stop: no assistant message before stop token"
        lowered_assistant = last_assistant_before_stop.lower()
        has_closing = any(marker in lowered_assistant for marker in closing_markers)
        if not has_closing:
            return "premature stop: assistant did not emit closing marker before stop token"

    return None


def has_uncertainty(traj: dict, rules: dict) -> bool:
    return any(mk in txt.lower() for txt in user_messages(traj) for mk in rules["uncertainty_markers"])


# ------------------------------------------------------------------------------------------- triage
def robust_z(values: list[float]) -> list[float]:
    """Modified z-score (Iglewicz & Hoaglin): 0.6745 * (x - median) / MAD, MAD = median(|x - median|).
    If MAD == 0 return all zeros."""
    if not values:
        return []
    median_val = statistics.median(values)
    abs_devs = [abs(value - median_val) for value in values]
    mad = statistics.median(abs_devs)
    if mad == 0:
        return [0.0 for _ in values]
    return [0.6745 * (value - median_val) / mad for value in values]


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
    triage_cfg = rules["triage"]
    max_user_turns = triage_cfg["suspicious_max_user_turns"]
    z_threshold = triage_cfg["robust_z_threshold"]
    sample_size = triage_cfg["random_sample_size"]
    seed = triage_cfg["random_seed"]

    total_tokens = [
        float(traj["agent_tokens"]["input"] + traj["agent_tokens"]["output"])
        for traj in trajs
    ]
    z_scores = robust_z(total_tokens)

    priorities: dict[str, int] = {}
    remaining_pass_ids: list[str] = []

    for traj, z_score in zip(trajs, z_scores):
        traj_id = traj["trajectory_id"]
        if traj.get("raw_status") == "fail":
            priorities[traj_id] = 1
        else:
            n_user_turns = len(user_messages(traj))
            has_good_write = len(successful_write_calls(traj)) > 0
            if n_user_turns <= max_user_turns or not has_good_write or abs(z_score) > z_threshold:
                priorities[traj_id] = 2
            else:
                remaining_pass_ids.append(traj_id)

    sample_count = min(sample_size, len(remaining_pass_ids))
    sampled_ids = set(random.Random(seed).sample(sorted(remaining_pass_ids), sample_count))
    for traj_id in remaining_pass_ids:
        if traj_id in sampled_ids:
            priorities[traj_id] = 3
        else:
            priorities[traj_id] = 4

    return priorities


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
    by_task: dict[str, list[dict]] = defaultdict(list)
    for traj in trajs:
        traj_id = traj["trajectory_id"]
        task_id = traj["task_id"]
        replayed_hash = replay_end_state_hash(traj)
        strict_pass = replayed_hash == golden_hash[task_id]
        env_ev = env_flake_evidence(traj, strict_pass, fresh_hash, rules)
        sim_ev = sim_drift_evidence(traj, tasks[task_id], fresh_db, rules)
        entry = {
            "traj": traj,
            "replayed_hash": replayed_hash,
            "strict_pass": strict_pass,
            "env_ev": env_ev,
            "sim_ev": sim_ev,
            "ambig_ev": None,
        }
        info[traj_id] = entry
        by_task[task_id].append(entry)

    for task_id, entries in by_task.items():
        clean_entries = [e for e in entries if e["env_ev"] is None and e["sim_ev"] is None]
        if not clean_entries:
            continue
        distinct_hashes = {e["replayed_hash"] for e in clean_entries}
        uncertain_present = any(has_uncertainty(e["traj"], rules) for e in clean_entries)
        if uncertain_present and len(distinct_hashes) >= 2:
            ev_msg = (
                f"task {task_id}: user uncertainty marker with {len(distinct_hashes)} "
                f"distinct replayed end-state hashes"
            )
            for entry in clean_entries:
                entry["ambig_ev"] = ev_msg

    for traj in trajs:
        traj_id = traj["trajectory_id"]
        task_id = traj["task_id"]
        entry = info[traj_id]
        strict_pass = entry["strict_pass"]
        strict_status = "pass" if strict_pass else "fail"
        legacy_reward = traj.get("checker", {}).get("reward")
        golden_issues = golden_bad[task_id]

        if entry["env_ev"] is not None:
            label = "Env-Flake"
            action = "Rerun"
            evidence = entry["env_ev"]
        elif entry["sim_ev"] is not None:
            label = "Simulator-Drift"
            action = "Flag"
            evidence = entry["sim_ev"]
        elif entry["ambig_ev"] is not None:
            label = "Ambiguous-Instruction"
            action = "Exclude"
            evidence = entry["ambig_ev"]
        elif golden_issues:
            label = "Checker-Bug"
            action = "Exclude"
            evidence = "invalid golden answer: " + "; ".join(golden_issues)
        elif legacy_reward != int(strict_pass):
            label = "Checker-Bug"
            action = "Patch Checker"
            evidence = (
                f"legacy reward {legacy_reward} disagrees with strict re-check {int(strict_pass)} "
                f"(replayed {entry['replayed_hash'][:12]} vs golden {golden_hash[task_id][:12]})"
            )
        else:
            label = "Valid"
            action = "Keep"
            evidence = (
                f"strict re-check matches legacy ({strict_status}, hash {entry['replayed_hash'][:12]})"
            )

        rows.append({
            "trajectory_id": traj_id,
            "task_id": task_id,
            "raw_status": traj["raw_status"],
            "audit_label": label,
            "action": action,
            "evidence_note": evidence,
            "triage_priority": prio[traj_id],
            "strict_status": strict_status,
        })
    return rows


# --------------------------------------------------------------------------------------- adjudication
def cohen_kappa(a: list[str], b: list[str]) -> float:
    """Cohen's kappa for two raters over the same items. p_o = observed agreement,
    p_e = sum over labels of p_a(label) * p_b(label). If p_e == 1 return 1.0."""
    n = len(a)
    if n == 0 or n != len(b):
        raise ValueError("a and b must be non-empty lists of equal length")
    observed_agreement = sum(1 for x, y in zip(a, b) if x == y) / n
    labels = set(a) | set(b)
    expected_agreement = sum((a.count(label) / n) * (b.count(label) / n) for label in labels)
    if expected_agreement == 1.0:
        return 1.0
    return (observed_agreement - expected_agreement) / (1.0 - expected_agreement)


def adjudicate(rows: list[dict], peer: list[dict]) -> tuple[list[dict], list[dict], float]:
    """Merge teammate B's labels for the double-audited trajectories.

    Rule: agree -> keep; disagree and EITHER says Ambiguous-Instruction -> Ambiguous-Instruction (action Exclude,
    evidence prefixed "adjudicated: expert unsure;"); otherwise keep the primary (evidence-backed) label.
    Returns (updated rows [new list, same order], adjudication rows, kappa computed on the ORIGINAL labels).
    Adjudication row keys: trajectory_id, primary_label, peer_label, final_label, rule
    (rule in {"agree", "ambiguity-wins", "evidence-wins"}).
    """
    peer_labels_by_id = {item["trajectory_id"]: item["audit_label"] for item in peer}
    primary_list: list[str] = []
    peer_list: list[str] = []
    adjudication_rows: list[dict] = []
    updated_rows: list[dict] = []

    for row in rows:
        new_row = dict(row)
        traj_id = new_row["trajectory_id"]
        if traj_id in peer_labels_by_id:
            primary_label = new_row["audit_label"]
            peer_label = peer_labels_by_id[traj_id]
            primary_list.append(primary_label)
            peer_list.append(peer_label)
            if primary_label == peer_label:
                final_label = primary_label
                rule = "agree"
            elif "Ambiguous-Instruction" in (primary_label, peer_label):
                final_label = "Ambiguous-Instruction"
                rule = "ambiguity-wins"
                new_row["audit_label"] = final_label
                new_row["action"] = "Exclude"
                new_row["evidence_note"] = f"adjudicated: expert unsure; {new_row['evidence_note']}"
            else:
                final_label = primary_label
                rule = "evidence-wins"
            adjudication_rows.append({
                "trajectory_id": traj_id,
                "primary_label": primary_label,
                "peer_label": peer_label,
                "final_label": final_label,
                "rule": rule,
            })
        updated_rows.append(new_row)

    kappa = cohen_kappa(primary_list, peer_list) if primary_list else 1.0
    return updated_rows, adjudication_rows, kappa


def exclusions(rows: list[dict]) -> list[dict]:
    """Task-level exclusion log: every task with at least one row whose action is 'Exclude'.
    reason = "Ambiguous-Instruction" if any of those rows is Ambiguous-Instruction else "Checker-Bug".
    Each entry: {"id": task_id, "reason": ..., "trajectories": sorted ids of the Exclude rows}. Sorted by id."""
    excluded_by_task: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if row.get("action") == "Exclude":
            excluded_by_task[row["task_id"]].append(row)

    result: list[dict] = []
    for task_id in sorted(excluded_by_task):
        task_rows = excluded_by_task[task_id]
        has_ambig = any(r.get("audit_label") == "Ambiguous-Instruction" for r in task_rows)
        reason = "Ambiguous-Instruction" if has_ambig else "Checker-Bug"
        trajectories = sorted(r["trajectory_id"] for r in task_rows)
        result.append({"id": task_id, "reason": reason, "trajectories": trajectories})
    return result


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
