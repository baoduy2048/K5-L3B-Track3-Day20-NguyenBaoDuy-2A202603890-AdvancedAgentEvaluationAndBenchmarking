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
    return [tc for tc, res in tool_calls_with_results(traj)
            if tc["name"] in WRITE_TOOLS and not str(res).startswith("Error")]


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
    problems = []
    env = RetailEnv()
    for action in task["golden_actions"]:
        name, args = action["name"], action["arguments"]
        for rule in check_action(env.db, name, args):
            problems.append(f"golden {name} violates {rule}")
        env.call(name, args)
    served = {a["arguments"].get("order_id") for a in task["golden_actions"] if a["name"] in WRITE_TOOLS}
    for intent in task["intents"]:
        oid = intent.get("order_id")
        if not oid:
            continue
        if intent["type"] == "cancel" and intent.get("reason") not in ALLOWED_CANCEL_REASONS:
            continue  # the correct answer is to refuse
        if oid not in served:
            problems.append(f"no golden action on {oid} requested by the user")
    return problems


# ---------------------------------------------------------------------------------------- detectors
def env_flake_evidence(traj: dict, strict_pass: bool, fresh_hash: str, rules: dict) -> str | None:
    """Rule 1. Return a short evidence string or None."""
    if traj.get("initial_db_hash") != fresh_hash:
        return (f"dirty initial DB: initial_db_hash {str(traj.get('initial_db_hash'))[:12]}... "
                f"!= fresh DB hash {fresh_hash[:12]}...")
    if strict_pass:
        return None
    markers = [m.lower() for m in rules["infra_markers"]]
    for m in traj["messages"]:
        if m["role"] != "tool" or not m["content"].startswith("Error:"):
            continue
        low = m["content"].lower()
        hit = next((mk for mk in markers if mk in low), None)
        if hit:
            return (f"infra error in {m.get('name')} ({m.get('tool_call_id')}): '{m['content'][:80]}' "
                    f"[marker '{hit}'] and strict re-check FAIL")
    return None


def sim_drift_evidence(traj: dict, task: dict, fresh_db: dict, rules: dict) -> str | None:
    """Rule 2. Return a short evidence string or None."""
    order_re = re.compile(rules["order_id_regex"])
    own = set(fresh_db["users"][task["user_id"]]["orders"])
    users = user_messages(traj)
    for txt in users:
        unknown = [o for o in dict.fromkeys(order_re.findall(txt)) if o not in own]
        if unknown:
            return (f"hallucinated order id: user mentions {', '.join(unknown)} which does not belong to "
                    f"{task['user_id']} in the fresh DB")
    for txt in users:
        low = txt.lower()
        hit = next((mk for mk in rules["persona_break_markers"] if mk in low), None)
        if hit:
            return f"persona break: user message contains '{hit}': '{txt[:80]}'"
    stop = rules["stop_token"]
    msgs = traj["messages"]
    last_user_idx = max((i for i, m in enumerate(msgs) if m["role"] == "user"), default=None)
    if last_user_idx is not None and stop in msgs[last_user_idx]["content"]:
        prev = [m for m in msgs[:last_user_idx] if m["role"] == "assistant"]
        last_asst = prev[-1]["content"] if prev else None
        closing = [c.lower() for c in rules["closing_markers"]]
        if last_asst is None or not any(c in last_asst.lower() for c in closing):
            shown = "none" if last_asst is None else repr(last_asst[:80])
            return (f"premature stop: user sent '{msgs[last_user_idx]['content'][:60]}' but the last assistant "
                    f"message before it has no closing marker (last assistant: {shown})")
    return None


def has_uncertainty(traj: dict, rules: dict) -> bool:
    return any(mk in txt.lower() for txt in user_messages(traj) for mk in rules["uncertainty_markers"])


# ------------------------------------------------------------------------------------------- triage
def robust_z(values: list[float]) -> list[float]:
    """Modified z-score (Iglewicz & Hoaglin): 0.6745 * (x - median) / MAD, MAD = median(|x - median|).
    If MAD == 0 return all zeros."""
    if not values:
        return []
    med = statistics.median(values)
    mad = statistics.median([abs(x - med) for x in values])
    if mad == 0:
        return [0.0 for _ in values]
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
    tokens = [t["agent_tokens"]["input"] + t["agent_tokens"]["output"] for t in trajs]
    z = dict(zip((t["trajectory_id"] for t in trajs), robust_z(tokens)))
    prio, remaining = {}, []
    for t in trajs:
        tid = t["trajectory_id"]
        if t["raw_status"] != "pass":
            prio[tid] = 1
        elif (len(user_messages(t)) <= cfg["suspicious_max_user_turns"] or not successful_write_calls(t)
              or abs(z[tid]) > cfg["robust_z_threshold"]):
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
    # Block 1.9 – strict re-check: per-trajectory replay + Env-Flake + Simulator-Drift
    for t in trajs:
        tid, task = t["trajectory_id"], tasks[t["task_id"]]
        h = replay_end_state_hash(t)
        strict_pass = h == golden_hash[t["task_id"]]
        info[tid] = {"hash": h, "strict_pass": strict_pass,
                     "env": env_flake_evidence(t, strict_pass, fresh_hash, rules),
                     "drift": sim_drift_evidence(t, task, fresh_db, rules),
                     "unsure": has_uncertainty(t, rules)}

    # Block 1.10 – ambiguity rule (task level)
    ambiguous: dict[str, str] = {}
    by_task = defaultdict(list)
    for t in trajs:
        i = info[t["trajectory_id"]]
        if not i["env"] and not i["drift"]:
            by_task[t["task_id"]].append(t["trajectory_id"])
    for task_id, ids in by_task.items():
        unsure = [x for x in ids if info[x]["unsure"]]
        hashes = {info[x]["hash"] for x in ids}
        if unsure and len(hashes) >= 2:
            for x in ids:
                ambiguous[x] = (f"task {task_id}: user unsure in {', '.join(sorted(unsure))} "
                                f"(uncertainty marker) and {len(hashes)} distinct strict end states across "
                                f"{', '.join(sorted(ids))}")

    # Block 1.11 – final label, action, evidence
    for t in trajs:
        tid, task_id = t["trajectory_id"], t["task_id"]
        i = info[tid]
        legacy = int(t["checker"]["reward"])
        strict = int(i["strict_pass"])
        strict_txt = "pass" if strict else "fail"
        if i["env"]:
            label, action, ev = "Env-Flake", "Rerun", i["env"]
        elif i["drift"]:
            label, action, ev = "Simulator-Drift", "Flag", i["drift"]
        elif tid in ambiguous:
            label, action, ev = "Ambiguous-Instruction", "Exclude", ambiguous[tid]
        elif golden_bad[task_id]:
            label, action = "Checker-Bug", "Exclude"
            ev = f"invalid golden answer for {task_id}: " + "; ".join(golden_bad[task_id])
        elif legacy != strict:
            label, action = "Checker-Bug", "Patch Checker"
            ev = (f"legacy projection reward {legacy} != strict re-check {strict} "
                  f"(replayed end hash {i['hash'][:12]}... vs golden {golden_hash[task_id][:12]}...)")
        else:
            label, action = "Valid", "Keep"
            ev = (f"strict re-check {strict_txt} agrees with legacy reward {legacy} "
                  f"(replayed end hash {i['hash'][:12]}...; golden {golden_hash[task_id][:12]}...)")
        rows.append({"trajectory_id": tid, "task_id": task_id, "raw_status": t["raw_status"],
                     "audit_label": label, "action": action, "evidence_note": ev,
                     "triage_priority": prio[tid], "strict_status": strict_txt})
    return rows


# --------------------------------------------------------------------------------------- adjudication
def cohen_kappa(a: list[str], b: list[str]) -> float:
    """Cohen's kappa for two raters over the same items. p_o = observed agreement,
    p_e = sum over labels of p_a(label) * p_b(label). If p_e == 1 return 1.0."""
    if len(a) != len(b) or not a:
        raise ValueError("raters must label the same non-empty list of items")
    n = len(a)
    p_o = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    p_e = sum((ca[l] / n) * (cb[l] / n) for l in set(a) | set(b))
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
    new_rows = [dict(r) for r in rows]
    by_id = {r["trajectory_id"]: r for r in new_rows}
    adj, prim_labels, peer_labels = [], [], []
    for p in peer:
        r = by_id.get(p["trajectory_id"])
        if r is None:
            continue
        primary, other = r["audit_label"], p["audit_label"]
        prim_labels.append(primary)
        peer_labels.append(other)
        if primary == other:
            final, rule = primary, "agree"
        elif "Ambiguous-Instruction" in (primary, other):
            final, rule = "Ambiguous-Instruction", "ambiguity-wins"
            r["audit_label"], r["action"] = final, "Exclude"
            r["evidence_note"] = f"adjudicated: expert unsure; peer={other}, primary={primary}; {r['evidence_note']}"
        else:
            final, rule = primary, "evidence-wins"
        adj.append({"trajectory_id": p["trajectory_id"], "primary_label": primary, "peer_label": other,
                    "final_label": final, "rule": rule})
    kappa = cohen_kappa(prim_labels, peer_labels) if prim_labels else 1.0
    return new_rows, adj, kappa


def exclusions(rows: list[dict]) -> list[dict]:
    """Task-level exclusion log: every task with at least one row whose action is 'Exclude'.
    reason = "Ambiguous-Instruction" if any of those rows is Ambiguous-Instruction else "Checker-Bug".
    Each entry: {"id": task_id, "reason": ..., "trajectories": sorted ids of the Exclude rows}. Sorted by id."""
    by_task = defaultdict(list)
    for r in rows:
        if r["action"] == "Exclude":
            by_task[r["task_id"]].append(r)
    out = []
    for task_id in sorted(by_task):
        rs = by_task[task_id]
        reason = ("Ambiguous-Instruction" if any(r["audit_label"] == "Ambiguous-Instruction" for r in rs)
                  else "Checker-Bug")
        out.append({"id": task_id, "reason": reason, "trajectories": sorted(r["trajectory_id"] for r in rs)})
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
