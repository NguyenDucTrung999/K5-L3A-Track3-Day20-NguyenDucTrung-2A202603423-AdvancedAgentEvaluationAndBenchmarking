"""Section 2 — Pre-flight Quick-Check (Steps 1-4).

Step 1  version pinning (PROVIDED): benchmark tree hash == benchmarks/.../PIN.json, harness tree hash ==
        agent_harness/PIN.json (the instructor's release), slice checksums == SHA256SUMS, installed packages ==
        requirements.lock
Step 2  guardrails present and sane in config/eval_config.yaml
Step 3  pilot of 3 tasks: log schema + DB reset verified
Step 4  fallback rule (BFCL multi-turn) evaluated on the simulator health log
"""
from __future__ import annotations

import hashlib
import json
import platform
from datetime import datetime
from importlib import metadata
from pathlib import Path

from benchmarks.tau2_bench_lite import fresh_db_hash

from .common import read_jsonl

TREE_IGNORE_NAMES = {"PIN.json", ".DS_Store"}
TREE_IGNORE_DIRS = {"__pycache__"}
TREE_IGNORE_SUFFIXES = {".pyc"}


def sha256_file(path: str | Path) -> str:
    """Hex sha256 of the raw bytes of a file (identical to `sha256sum <file>`)."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_sha256(root: str | Path) -> str:
    """Content hash of a directory tree (used to pin vendored repos without .git).

    Algorithm (must match the instructor's PIN.json exactly):
      1. collect every *file* below ``root`` recursively, skipping files named in TREE_IGNORE_NAMES,
         files with a suffix in TREE_IGNORE_SUFFIXES and anything inside a dir named in TREE_IGNORE_DIRS;
      2. for each file take its path relative to ``root`` in POSIX form (``a/b.json``);
      3. sort by that relative path;
      4. feed ``f"{relpath}\\0{sha256_file(file)}\\n".encode()`` for each file, in order, to ONE sha256;
      5. return the hex digest.
    """
    root = Path(root)
    files = []
    for p in root.rglob("*"):
        if not p.is_file() or p.name in TREE_IGNORE_NAMES or p.suffix in TREE_IGNORE_SUFFIXES:
            continue
        if any(part in TREE_IGNORE_DIRS for part in p.relative_to(root).parts):
            continue
        files.append((p.relative_to(root).as_posix(), p))
    h = hashlib.sha256()
    for rel, p in sorted(files):
        h.update(f"{rel}\0{sha256_file(p)}\n".encode())
    return h.hexdigest()


def verify_pin(bench_dir: str | Path) -> dict:
    pin = json.loads((Path(bench_dir) / "PIN.json").read_text())
    computed = tree_sha256(bench_dir)
    return {"commit_sha": pin["commit_sha"], "expected_tree_sha256": pin["tree_sha256"],
            "computed_tree_sha256": computed, "ok": computed == pin["tree_sha256"]}


def verify_harness_pin(harness_dir: str | Path) -> dict:
    """Does the harness folder still match the release published by the instructor (agent_harness/PIN.json)?
    At C-M1 it must: the baseline is measured on the released harness. From N21 on, the team changes the harness
    and the manifest records the team's own git commit plus the release it started from."""
    pin = json.loads((Path(harness_dir) / "PIN.json").read_text())
    computed = tree_sha256(harness_dir)
    return {"release_sha": pin["release_sha"], "expected_tree_sha256": pin["tree_sha256"],
            "computed_tree_sha256": computed, "ok": computed == pin["tree_sha256"]}


def _norm(name: str) -> str:
    return name.lower().replace("_", "-")


def check_lockfile(lock_path: str | Path) -> dict:
    """Offline equivalent of `uv sync --frozen`: every ``package==version`` line of the lockfile must match the
    installed distribution. Returns {"ok", "python", "packages": {name: installed}, "mismatches": [...]}."""
    packages, mismatches = {}, []
    for line in Path(lock_path).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if "==" not in line:
            mismatches.append(f"{line}: not pinned with '=='")
            continue
        name, want = (x.strip() for x in line.split("==", 1))
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            have = None
        packages[_norm(name)] = have
        if have != want:
            mismatches.append(f"{name}: lockfile {want}, installed {have or 'MISSING'}")
    return {"ok": not mismatches, "python": platform.python_version(), "packages": packages,
            "mismatches": mismatches}


def verify_checksums(sums_file: str | Path) -> dict[str, bool]:
    """Parse a `sha256sum`-style file (``<hex>  <relative path>`` per line; blank lines and lines starting
    with '#' ignored; paths are relative to the SUMS file's folder) and return {relative_path: ok}.
    A file listed but missing on disk is reported as False (never raise)."""
    base = Path(sums_file).parent
    out = {}
    for line in Path(sums_file).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, rel = line.split(maxsplit=1)
        rel = rel.lstrip("*")
        p = base / rel
        out[rel] = p.is_file() and sha256_file(p) == digest.lower()
    return out


def validate_guardrails(cfg: dict) -> list[str]:
    """Return a list of human-readable problems (empty list == OK).

    Required under ``cfg["guardrails"]``:
      max_turns           int, 1 <= x <= 50
      max_budget_usd      number (int/float, NOT bool), 0 < x <= 50
      request_timeout_sec number, 0 < x <= 120
      max_retries         int, 0 <= x <= 5
    A missing ``guardrails`` section is itself a problem.
    """
    problems = []
    g = cfg.get("guardrails") if isinstance(cfg, dict) else None
    if not isinstance(g, dict):
        return ["missing 'guardrails' section"]

    def num(x):
        return isinstance(x, (int, float)) and not isinstance(x, bool)

    def isint(x):
        return isinstance(x, int) and not isinstance(x, bool)

    specs = {"max_turns": (isint, 1, 50, True), "max_budget_usd": (num, 0, 50, False),
             "request_timeout_sec": (num, 0, 120, False), "max_retries": (isint, 0, 5, True)}
    for key, (typ, lo, hi, lo_inclusive) in specs.items():
        if key not in g:
            problems.append(f"missing guardrails.{key}")
        elif not typ(g[key]):
            problems.append(f"guardrails.{key} has wrong type: {g[key]!r}")
        elif not ((g[key] >= lo if lo_inclusive else g[key] > lo) and g[key] <= hi):
            problems.append(f"guardrails.{key} out of range: {g[key]!r}")
    return problems


PILOT_REQUIRED = {"task_id": str, "trial": int, "attempt": int, "status": str, "agent_tokens": dict,
                  "sim_tokens": dict, "wall_clock_sec": (int, float), "initial_db_hash": str, "messages": list}


def verify_pilot(out_dir: str | Path, expected_tasks: int = 3) -> list[str]:
    """Sanity-check a pilot run directory. Returns a list of problems (empty == OK).

    Checks:
      * results.jsonl exists and contains exactly ``expected_tasks`` distinct task ids;
      * every record has every field of PILOT_REQUIRED with the right type, ``status`` in {pass, fail, error},
        and ``agent_tokens`` has int keys input / cached_input / output, ``sim_tokens`` has input / output;
      * every record started from a CLEAN database: ``initial_db_hash == fresh_db_hash()``
        (report the offending task_id/trial/attempt);
      * no record ended with an environment problem: status 'error' or termination_reason 'infra_error'.
    """
    problems: list[str] = []
    results_path = Path(out_dir) / "results.jsonl"
    if not results_path.is_file():
        return [f"missing results.jsonl in {out_dir}"]

    records = read_jsonl(results_path)
    distinct_task_ids = {record.get("task_id") for record in records if isinstance(record.get("task_id"), str)}
    if len(distinct_task_ids) != expected_tasks:
        problems.append(f"expected {expected_tasks} distinct task_ids, found {len(distinct_task_ids)}")

    expected_fresh_hash = fresh_db_hash()
    allowed_statuses = {"pass", "fail", "error"}

    for index, record in enumerate(records):
        task_id = record.get("task_id", f"row_{index}")
        trial = record.get("trial", "?")
        attempt = record.get("attempt", "?")
        label = f"{task_id}/trial={trial}/attempt={attempt}"

        for field_name, expected_type in PILOT_REQUIRED.items():
            if field_name not in record:
                problems.append(f"{label}: missing field '{field_name}'")
                continue
            value = record[field_name]
            if not isinstance(value, expected_type):
                problems.append(f"{label}: field '{field_name}' has wrong type {type(value).__name__}")
            elif expected_type is int and isinstance(value, bool):
                problems.append(f"{label}: field '{field_name}' must be int, not bool")

        status = record.get("status")
        if status not in allowed_statuses:
            problems.append(f"{label}: invalid status {status!r}")

        agent_tokens = record.get("agent_tokens")
        if isinstance(agent_tokens, dict):
            for key in ("input", "cached_input", "output"):
                token_value = agent_tokens.get(key)
                if not isinstance(token_value, int) or isinstance(token_value, bool):
                    problems.append(f"{label}: agent_tokens.{key} must be int")

        sim_tokens = record.get("sim_tokens")
        if isinstance(sim_tokens, dict):
            for key in ("input", "output"):
                token_value = sim_tokens.get(key)
                if not isinstance(token_value, int) or isinstance(token_value, bool):
                    problems.append(f"{label}: sim_tokens.{key} must be int")

        if record.get("initial_db_hash") != expected_fresh_hash:
            problems.append(f"{label}: dirty initial_db_hash {record.get('initial_db_hash')!r}")

        if status == "error" or record.get("termination_reason") == "infra_error":
            problems.append(f"{label}: environment problem (status={status!r}, termination_reason={record.get('termination_reason')!r})")

    return problems


def should_fallback(health_events: list[dict], spent_usd: float, budget_usd: float,
                    window_min: float = 15.0) -> tuple[bool, str]:
    """Step 4 rule: switch to BFCL multi-turn IFF
       (a) the user-simulator API has been failing *continuously* for MORE than ``window_min`` minutes, or
       (b) the spend has exceeded the budget (``spent_usd > budget_usd``).

    ``health_events``: dicts ``{"ts": ISO-8601 str, "ok": bool, "error": str|None}`` in ANY order.
    A failure streak is a maximal run of consecutive (by time) events with ok == False; its duration is
    ts(last failure of the streak) - ts(first failure of the streak). One ok event breaks the streak.
    Return (decision, reason) where reason is a short English sentence that mentions the longest streak in
    minutes (1 decimal) or the budget figures.
    """
    sorted_events = sorted(health_events, key=lambda event: datetime.fromisoformat(event["ts"]))
    longest_streak_minutes = 0.0
    streak_start_time: datetime | None = None

    for event in sorted_events:
        event_time = datetime.fromisoformat(event["ts"])
        if not event["ok"]:
            if streak_start_time is None:
                streak_start_time = event_time
            streak_duration = (event_time - streak_start_time).total_seconds() / 60.0
            if streak_duration > longest_streak_minutes:
                longest_streak_minutes = streak_duration
        else:
            streak_start_time = None

    budget_exceeded = spent_usd > budget_usd
    streak_exceeded = longest_streak_minutes > window_min
    decision = budget_exceeded or streak_exceeded

    if budget_exceeded and streak_exceeded:
        reason = (
            f"Budget exceeded (${spent_usd:.2f} > ${budget_usd:.2f}) and "
            f"simulator failure streak lasted {longest_streak_minutes:.1f} min (> {window_min:.1f} min)."
        )
    elif budget_exceeded:
        reason = f"Spend ${spent_usd:.2f} exceeded budget ${budget_usd:.2f}."
    elif streak_exceeded:
        reason = f"Simulator failure streak lasted {longest_streak_minutes:.1f} min (> {window_min:.1f} min)."
    else:
        reason = (
            f"Longest simulator failure streak was {longest_streak_minutes:.1f} min "
            f"(<= {window_min:.1f} min) and spend ${spent_usd:.2f} <= ${budget_usd:.2f}."
        )

    return decision, reason
