"""Block 3.4 — build, validate and freeze baseline_manifest.yaml (Gate 4)."""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .common import BENCH_DIR, CONFIG, HARNESS_DIR, ROOT, SLICES, load_yaml
from .preflight import check_lockfile, sha256_file, tree_sha256, verify_harness_pin

SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ICT = timezone(timedelta(hours=7))


def harness_commit_sha(path: Path = HARNESS_DIR) -> dict:
    """Commit SHA of the team harness.
    * inside a git work tree whose top level is this lab folder: ``git rev-parse HEAD`` + ``dirty`` =
      (``git status --porcelain -- <path>`` non-empty), source "git";
    * otherwise (e.g. a zip hand-out, or the lab unpacked inside some unrelated outer repository whose HEAD says
      nothing about this harness): sha1 of the tree_sha256 string of the harness folder, source "content-sha1",
      dirty False.
    Return {"sha": 40-hex, "source": ..., "dirty": bool}."""
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True,
                             check=True).stdout.strip()
        if Path(top).resolve() != ROOT.resolve():
            raise subprocess.CalledProcessError(1, "git")
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "."], cwd=path, capture_output=True,
                               text=True, check=True).stdout.strip() != ""
        if SHA1_RE.match(sha):
            return {"sha": sha, "source": "git", "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        pass
    return {"sha": hashlib.sha1(tree_sha256(path).encode()).hexdigest(), "source": "content-sha1", "dirty": False}


def compute_budget_cap(full_run_cost_usd: float, sprint_plan: dict) -> float:
    """Hard budget cap for N21-N23 = full_run_cost x (sum of sprint full_runs + regression_runs) x (1 + safety_margin),
    rounded UP to the next cent (beware float noise: round to 6 decimals before the ceiling)."""
    total_runs = sum(s["full_runs"] for s in sprint_plan["sprints"].values()) + sprint_plan["regression_runs"]
    raw_cost = full_run_cost_usd * total_runs * (1.0 + sprint_plan["safety_margin"])
    rounded = round(raw_cost, 6)
    return math.ceil(rounded * 100.0) / 100.0


def build_manifest(team_name: str, baseline: dict, exclusions: list[dict], k: int, n_trials: int,
                   harness: str = "team", simulator: str = "ref", model: str = "team",
                   frozen_at: str | None = None) -> dict:
    """Assemble the manifest following the template in the lab guide (same keys, same order).

    * benchmark.repo_commit_sha  <- PIN.json commit_sha (only if the tree hash still matches PIN.json, else raise)
    * benchmark.task_ids_sha256  <- sha256 of the ORIGINAL slices/retail_dev_task_ids.json (must match SHA256SUMS)
    * benchmark.total_tasks      <- number of ids in that file; also add evaluated_tasks (after exclusions)
    * harness.git_commit_sha     <- harness_commit_sha() (the team's own commit) + sha_source + dirty
    * harness.release_sha / release_tree_match <- agent_harness/PIN.json and verify_harness_pin(HARNESS_DIR)
    * harness.system_prompt_sha256 <- sha256 of the prompt file of the harness used for the baseline
    * models.*                   <- SNAPSHOT ids (never aliases) + params from config/models.yaml
    * protocol.hard_budget_cap_usd_n21_n23 <- compute_budget_cap(baseline full_run_cost_usd, sprint_plan)
    * baseline_metrics           <- rounded: rates 4 d.p., USD 4 d.p., seconds 2 d.p.
    * environment                <- python version, requirements.lock sha256 and the INSTALLED versions
                                    (check_lockfile); refuse to build if the lockfile check fails
    """
    registry = load_yaml(CONFIG / "models.yaml")
    guard = load_yaml(CONFIG / "eval_config.yaml")["guardrails"]
    pin = json.loads((BENCH_DIR / "PIN.json").read_text())
    rel = baseline["reliability"]
    econ = baseline["economics"]
    from .preflight import verify_checksums, verify_pin

    pin_check = verify_pin(BENCH_DIR)
    if not pin_check["ok"]:
        raise ValueError("benchmark tree does not match benchmarks/tau2_bench_lite/PIN.json")

    checksums = verify_checksums(SLICES / "SHA256SUMS")
    if not checksums.get("retail_dev_task_ids.json", False):
        raise ValueError("slices/retail_dev_task_ids.json failed SHA256SUMS verification")

    lock_check = check_lockfile(ROOT / "requirements.lock")
    if not lock_check["ok"]:
        raise ValueError("requirements.lock check failed: " + "; ".join(lock_check["mismatches"]))

    task_ids_path = SLICES / "retail_dev_task_ids.json"
    task_ids_data = json.loads(task_ids_path.read_text(encoding="utf-8"))
    total_tasks = len(task_ids_data["task_ids"] if isinstance(task_ids_data, dict) else task_ids_data)

    h_info = harness_commit_sha(HARNESS_DIR)
    h_pin = verify_harness_pin(HARNESS_DIR)
    prompt_rel_path = registry["harnesses"][harness]["system_prompt"]
    prompt_sha = sha256_file(ROOT / prompt_rel_path)

    target_entry = registry["targets"][model]
    sim_entry = registry["simulators"][simulator]
    sprint_plan = load_yaml(CONFIG / "sprint_plan.yaml")
    budget_cap = compute_budget_cap(econ["full_run_cost_usd"], sprint_plan)

    timestamp = frozen_at if frozen_at is not None else datetime.now(ICT).isoformat(timespec="seconds")

    return {
        "team_name": team_name,
        "frozen_at": timestamp,
        "benchmark": {
            "name": "tau2-bench-retail",
            "repo_commit_sha": pin["commit_sha"],
            "tree_sha256": pin["tree_sha256"],
            "task_ids_file": "slices/retail_dev_task_ids.json",
            "task_ids_sha256": sha256_file(task_ids_path),
            "total_tasks": total_tasks,
            "evaluated_tasks": rel["N_tasks"],
            "audit_exclusions": exclusions,
        },
        "harness": {
            "git_commit_sha": h_info["sha"],
            "sha_source": h_info["source"],
            "dirty": h_info["dirty"],
            "release_sha": h_pin["release_sha"],
            "release_tree_match": h_pin["ok"],
            "system_prompt_file": prompt_rel_path,
            "system_prompt_sha256": prompt_sha,
        },
        "models": {
            "target_model": target_entry["snapshot"],
            "target_params": target_entry["params"],
            "user_simulator": sim_entry["snapshot"],
            "simulator_params": sim_entry["params"],
        },
        "protocol": {
            "k": k,
            "n_trials": n_trials,
            "guardrails": guard,
            "hard_budget_cap_usd_n21_n23": budget_cap,
        },
        "baseline_metrics": {
            "pass_1": round(rel["pass_1"], 4),
            "pass_k": round(rel["pass_k"], 4),
            "ci_95_pass_k": [round(x, 4) for x in rel["pass_k_bootstrap_ci"]],
            "cost_per_solved_task_usd": round(econ["cost_per_solved_task_usd"], 4),
            "latency_per_solved_task_sec": round(econ["latency_per_solved_task_sec"], 2),
            "p95_latency_sec": round(econ["p95_latency_sec"], 2),
            "eval_overhead_usd": round(econ["eval_overhead_usd"], 4),
        },
        "environment": {
            "python": lock_check["python"],
            "requirements_lock_sha256": sha256_file(ROOT / "requirements.lock"),
            "packages": lock_check["packages"],
        },
    }


def validate_manifest(m: dict) -> list[str]:
    """Gate 4 checks. Return problems (empty == OK):
      * team_name set and not a template placeholder (contains '<' or '>');
      * frozen_at parses as ISO-8601 WITH a timezone offset;
      * benchmark.repo_commit_sha and harness.git_commit_sha are 40 lowercase hex;
        benchmark.task_ids_sha256 and harness.system_prompt_sha256 are 64 lowercase hex;
      * models.target_model / models.user_simulator present and contain neither 'latest' nor 'preview';
      * protocol: 1 <= k <= n_trials (ints) and hard_budget_cap_usd_n21_n23 > 0;
      * baseline_metrics: pass_1, pass_k in [0, 1]; ci_95_pass_k = [lo, hi] with lo <= pass_k <= hi;
        cost/latency/overhead values >= 0;
      * every audit_exclusions entry has id and reason in {Ambiguous-Instruction, Checker-Bug}.
      * harness.dirty is not True: a manifest frozen from uncommitted harness changes is not reproducible.
    """
    problems: list[str] = []

    team_name = m.get("team_name")
    if not isinstance(team_name, str) or not team_name.strip() or "<" in team_name or ">" in team_name:
        problems.append("team_name is missing or still a template placeholder")

    frozen_at = m.get("frozen_at")
    if not isinstance(frozen_at, str):
        problems.append("frozen_at must be an ISO-8601 string with timezone offset")
    else:
        try:
            dt = datetime.fromisoformat(frozen_at)
            if dt.tzinfo is None or dt.utcoffset() is None:
                problems.append("frozen_at must include a timezone offset")
        except ValueError:
            problems.append(f"frozen_at is not valid ISO-8601: {frozen_at!r}")

    bench = m.get("benchmark")
    if not isinstance(bench, dict):
        problems.append("missing 'benchmark' section")
    else:
        if not SHA1_RE.match(str(bench.get("repo_commit_sha", ""))):
            problems.append("benchmark.repo_commit_sha must be 40 lowercase hex chars")
        if not SHA256_RE.match(str(bench.get("task_ids_sha256", ""))):
            problems.append("benchmark.task_ids_sha256 must be 64 lowercase hex chars")
        excl = bench.get("audit_exclusions")
        if not isinstance(excl, list):
            problems.append("benchmark.audit_exclusions must be a list")
        else:
            for item in excl:
                if not isinstance(item, dict) or not item.get("id") or item.get("reason") not in {
                    "Ambiguous-Instruction",
                    "Checker-Bug",
                }:
                    problems.append(f"invalid audit_exclusions entry: {item!r}")

    harness = m.get("harness")
    if not isinstance(harness, dict):
        problems.append("missing 'harness' section")
    else:
        if not SHA1_RE.match(str(harness.get("git_commit_sha", ""))):
            problems.append("harness.git_commit_sha must be 40 lowercase hex chars")
        if not SHA256_RE.match(str(harness.get("system_prompt_sha256", ""))):
            problems.append("harness.system_prompt_sha256 must be 64 lowercase hex chars")
        if harness.get("dirty") is True:
            problems.append("harness.dirty must not be True")

    models = m.get("models")
    if not isinstance(models, dict):
        problems.append("missing 'models' section")
    else:
        for key in ("target_model", "user_simulator"):
            val = models.get(key)
            if not isinstance(val, str) or not val.strip():
                problems.append(f"models.{key} is missing")
            elif "latest" in val.lower() or "preview" in val.lower():
                problems.append(f"models.{key} must be a pinned snapshot, not {val!r}")

    protocol = m.get("protocol")
    if not isinstance(protocol, dict):
        problems.append("missing 'protocol' section")
    else:
        k_val = protocol.get("k")
        n_val = protocol.get("n_trials")
        if (
            not isinstance(k_val, int)
            or isinstance(k_val, bool)
            or not isinstance(n_val, int)
            or isinstance(n_val, bool)
            or not (1 <= k_val <= n_val)
        ):
            problems.append(f"protocol must satisfy 1 <= k <= n_trials (got k={k_val!r}, n_trials={n_val!r})")
        cap = protocol.get("hard_budget_cap_usd_n21_n23")
        if not isinstance(cap, (int, float)) or isinstance(cap, bool) or cap <= 0:
            problems.append(f"protocol.hard_budget_cap_usd_n21_n23 must be > 0 (got {cap!r})")

    bm = m.get("baseline_metrics")
    if not isinstance(bm, dict):
        problems.append("missing 'baseline_metrics' section")
    else:
        p1 = bm.get("pass_1")
        pk = bm.get("pass_k")
        if not isinstance(p1, (int, float)) or isinstance(p1, bool) or not (0.0 <= p1 <= 1.0):
            problems.append(f"baseline_metrics.pass_1 out of [0, 1]: {p1!r}")
        if not isinstance(pk, (int, float)) or isinstance(pk, bool) or not (0.0 <= pk <= 1.0):
            problems.append(f"baseline_metrics.pass_k out of [0, 1]: {pk!r}")
        ci = bm.get("ci_95_pass_k")
        if (
            not isinstance(ci, list)
            or len(ci) != 2
            or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in ci)
            or not isinstance(pk, (int, float))
            or isinstance(pk, bool)
            or not (ci[0] <= pk <= ci[1])
        ):
            problems.append(f"baseline_metrics.ci_95_pass_k invalid for pass_k={pk!r}: {ci!r}")
        for key in (
            "cost_per_solved_task_usd",
            "latency_per_solved_task_sec",
            "p95_latency_sec",
            "eval_overhead_usd",
        ):
            val = bm.get(key)
            if not isinstance(val, (int, float)) or isinstance(val, bool) or val < 0:
                problems.append(f"baseline_metrics.{key} must be >= 0 (got {val!r})")

    return problems


def write_manifest(m: dict, path: Path) -> None:
    problems = validate_manifest(m)
    if problems:
        raise ValueError("manifest invalid:\n - " + "\n - ".join(problems))
    path.write_text("# Frozen baseline contract — Milestone C-M1. Do NOT edit by hand after the freeze.\n"
                    + yaml.safe_dump(m, sort_keys=False, allow_unicode=True), encoding="utf-8")
