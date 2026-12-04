"""Block 3.3 — 5-bucket MECE failure breakdown of the dev-baseline run.

Every FAILED trial (final attempt status 'fail' or 'error') gets exactly ONE bucket: the first rule that fires.

  5a Harness / Infra Error        status == 'error' OR termination_reason in {'infra_error', 'max_turns'}
  4 Simulator / Ambiguity Breakdown   audit.sim_drift_evidence(...) fires OR audit.has_uncertainty(...)
  2 Tool Schema / Arg Error       a WRITE tool call returned "Error: ..." and no LATER call to the same tool name
                                  succeeded (the agent never recovered)
  1 Policy / Reasoning Violation  replaying the successful write calls in order on a fresh env, at least one
                                  violates policy_rules.check_action (evaluated on the DB *before* that call)
  5b Harness / Infra Error        some TOOL message contains "[truncated by harness]" AND the trajectory has no
                                  successful write call (the agent never saw the data it needed)
  3 Context / State Tracking Loss  the agent performed FEWER successful write calls than the golden answer has,
                                  or wrote to an order that no golden action touches
  Other                           none of the above (should stay < 15 %)

Evaluation order: 5a -> 4 -> 2 -> 1 -> 5b -> 3 -> Other (MECE by construction).
"""
from __future__ import annotations

from collections import Counter

from benchmarks.tau2_bench_lite import RetailEnv, WRITE_TOOLS, load_fresh_db

from . import audit
from .common import FAILURE_BUCKETS, OTHER_BUCKET, tool_calls_with_results
from .ofat import final_attempts
from .policy_rules import check_action

TRUNC = "[truncated by harness]"


def classify_failure(rec: dict, task: dict, rules: dict, fresh_db: dict | None = None) -> tuple[str, str]:
    """Return (bucket, evidence) for ONE failed final attempt."""
    fresh_db = fresh_db or load_fresh_db()
    calls = tool_calls_with_results(rec)
    good_writes = audit.successful_write_calls(rec)
    import copy

    # Rule 5a: Harness / Infra Error
    if rec.get("status") == "error" or rec.get("termination_reason") in {"infra_error", "max_turns"}:
        return (
            FAILURE_BUCKETS[4],
            f"status={rec.get('status')}, termination_reason={rec.get('termination_reason')}",
        )

    # Rule 4: Simulator / Ambiguity Breakdown
    sim_ev = audit.sim_drift_evidence(rec, task, fresh_db, rules)
    if sim_ev is not None:
        return FAILURE_BUCKETS[3], sim_ev
    if audit.has_uncertainty(rec, rules):
        return FAILURE_BUCKETS[3], "user simulator expressed uncertainty"

    # Rule 2: Tool Schema / Arg Error (unrecovered write tool error)
    for index, (tool_call, result_content) in enumerate(calls):
        tool_name = tool_call.get("name", "")
        if tool_name in WRITE_TOOLS and result_content.startswith("Error:"):
            recovered = any(
                later_tc.get("name") == tool_name and not later_res.startswith("Error")
                for later_tc, later_res in calls[index + 1:]
            )
            if not recovered:
                return FAILURE_BUCKETS[1], f"unrecovered write error in {tool_name}: {result_content[:120]}"

    # Rule 1: Policy / Reasoning Violation
    env = RetailEnv(db=copy.deepcopy(fresh_db))
    for tool_call in good_writes:
        tool_name = tool_call["name"]
        arguments = tool_call["arguments"]
        violations = check_action(env.db, tool_name, arguments)
        if violations:
            return FAILURE_BUCKETS[0], f"{tool_name} violates {', '.join(violations)}"
        env.call(tool_name, arguments)

    # Rule 5b: Harness / Infra Error (truncation with no successful write)
    has_truncation = any(
        msg.get("role") == "tool" and TRUNC in msg.get("content", "")
        for msg in rec.get("messages", [])
    )
    if has_truncation and not good_writes:
        return FAILURE_BUCKETS[4], "tool output truncated by harness with no successful write"

    # Rule 3: Context / State Tracking Loss
    golden_writes = [action for action in task.get("golden_actions", []) if action["name"] in WRITE_TOOLS]
    golden_orders = {
        action["arguments"]["order_id"]
        for action in golden_writes
        if "order_id" in action.get("arguments", {})
    }
    agent_orders = {
        tool_call["arguments"]["order_id"]
        for tool_call in good_writes
        if "order_id" in tool_call.get("arguments", {})
    }
    if len(good_writes) < len(golden_writes) or not agent_orders.issubset(golden_orders):
        return (
            FAILURE_BUCKETS[2],
            f"performed {len(good_writes)} writes vs {len(golden_writes)} golden; "
            f"orders {sorted(agent_orders)} vs golden {sorted(golden_orders)}",
        )

    return OTHER_BUCKET, f"unclassified failure (termination={rec.get('termination_reason')})"


def failure_breakdown(records: list[dict], tasks: dict, rules: dict) -> list[dict]:
    """One row per failed trial, sorted by (task_id, trial): task_id, trial, attempt, status, bucket, evidence."""
    fresh = load_fresh_db()
    rows = []
    for (tid, trial), r in sorted(final_attempts(records).items()):
        if r["status"] == "pass":
            continue
        bucket, ev = classify_failure(r, tasks[tid], rules, fresh)
        rows.append({"task_id": tid, "trial": trial, "attempt": r["attempt"], "status": r["status"],
                     "bucket": bucket, "evidence": ev})
    return rows


def prioritise(rows: list[dict], leverage: dict[str, float]) -> list[dict]:
    """Frequency x Fix-Leverage matrix. One row per bucket in FAILURE_BUCKETS + [OTHER_BUCKET] with keys
    bucket, count, share (= count / total failures, round 4), leverage, priority_score (= share * leverage,
    round 4), rank (1 = highest score; ties broken by higher count, then bucket name). Sorted by rank."""
    total = len(rows)
    counts = Counter(row["bucket"] for row in rows)
    items: list[dict] = []
    for bucket in FAILURE_BUCKETS + [OTHER_BUCKET]:
        count = counts.get(bucket, 0)
        share = round(count / total, 4) if total > 0 else 0.0
        lev = float(leverage.get(bucket, 0.0))
        priority_score = round(share * lev, 4)
        items.append({
            "bucket": bucket,
            "count": count,
            "share": share,
            "leverage": lev,
            "priority_score": priority_score,
        })

    items.sort(key=lambda item: (-item["priority_score"], -item["count"], item["bucket"]))
    for rank, item in enumerate(items, start=1):
        item["rank"] = rank
    return items
