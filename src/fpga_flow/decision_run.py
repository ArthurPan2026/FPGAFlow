"""Execute the exact reviewed DAG under one project lock and one shared resource budget."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextvars import copy_context
import json
import math
from . import execution_book as book
from .authority import authorized
import os
import socket
import time
from uuid import uuid4

from .config import topological_order
from .decision import _read, validate_plan
from .engine import FlowError
from .fingerprint import sha256_json
from .iteration import _state_dir, IterationError, PlanBlocked, load_plan
from .locking import ProjectRunLock





def _action(plan):
    return "decision-"+plan["execution_key"]+"-"+plan["plan_id"]


def inspect(engine, plan_id):
    plan = load_plan(_state_dir(engine), plan_id)
    if sha256_json({k:v for k,v in plan.items() if k not in ("plan_id","timing","telemetry")})[:24] != plan_id:
        raise IterationError("Plan decisions changed after review")
    state = book.read(engine, plan)
    owner = ProjectRunLock.read_owner(engine.store.lock_path) or {}
    if state.get("status") == "running":
        if (owner.get("action") != _action(dict(plan,plan_id=state["plan_id"])) or owner.get("pid") != state["pid"]
                or state["host"] != socket.gethostname()
                or book.token(state["pid"]) != state.get("owner_token")):
            state.update(status="incomplete", next_action="inspect interrupted work before resuming")
        else:
            state["next_action"] = "observe owner, do not resubmit"
            state["remaining_seconds"] = max(0, state["remaining_seconds"] - (time.time()-state["updated"]))
    summary = {"budget_scope":"sibling-projects" if book._shared(plan) else "project",
               "required":plan.get("required",[]),"remaining":plan.get("remaining",[]),
               "runnable_now":plan.get("runnable_now",[]),"minimum_budget":plan.get("minimum_budget"),
               "next_action":state.get("next_action",plan.get("next_action")),
               "completed":state.get("completed",[]),"active":state.get("active",[])}
    return {"brief":summary,"plan_id":plan_id, "status":plan["status"], "limits":plan["limits"],
            "blockers":plan["blockers"], "goal":plan["goal"], "signoff":False,
            "commands_launched":False, **state, "requested_plan_id":plan_id}


def _proof(engine, node, args, deadline):
    from .proof import prove
    from .sim_history import record
    output = engine.store._safe_output_path("lab")
    output.mkdir(exist_ok=True, parents=True)
    identity = node["identity"]
    cache = output/("proof-"+sha256_json(identity))
    # The pinned SBY / EQY recipe uses three external steps, each capped at 120 s.
    # Never start a new proof if the full worst-case command allowance is unavailable.
    if not cache.exists() and node.get("reuse_only"):
        return {"status":"incomplete","reason":"proof cache no longer available","commands_launched":False}
    if not cache.exists() and deadline - time.monotonic() < 360:
        return {"status":"incomplete", "reason":"uncached proof requires 360 seconds", "commands_launched":False}
    config = _read(engine.profile.root, args["proof_campaign"])
    result = prove(engine.profile.root, output, config, args["proof_variant"])
    if result["identity"] != identity:
        raise IterationError("Proof differs from planned identity")
    if result["status"] == "passed":
        from .study_review import _proof as audit
        variant = args["proof_variant"]
        audit(engine.profile.root, result["path"], {"config":config, "sources":{variant:identity["sources"]},
              "code":{"proof":identity["adapter"]}, "tools":identity["tools"]}, variant)
    from .proof_outcome import classify_proof
    outcome = classify_proof(engine.profile.root, result)
    uid = record(engine, "proof", args["proof_campaign"], "sby+eqy", sha256_json(identity),
                 dict(result,raw_status=result["status"],**outcome))
    return {k:result[k] for k in ("status","path","cache_hit","step","witnesses") if k in result} | {
        "id":uid, "commands_launched":not result["cache_hit"], **outcome}


def _compare(engine, nodes, done, node):
    from .sim_history import record, fetch
    from .sim_compare import compare_runs
    from .sim_contract import load
    rows = [fetch(engine, done[k]["id"]) for k in node["needs"]]
    root = engine.profile.root
    trace = load(root, rows[0]["suite"])["spec"]["trace"]
    pairs = compare_runs(root, rows, trace)
    for pair, other in zip(pairs, rows[1:]):
        pair.update(baseline_suite=rows[0]["suite"], candidate_suite=other["suite"],
                    subjects=[nodes[k]["subject"] for k in node["needs"]
                              if nodes[k]["suite"] in (rows[0]["suite"], other["suite"])])
        pair["id"] = record(engine, "candidate_comparison", other["suite"], other["backend"],
                            node["contract"], pair)
    return {"status":"passed" if pairs and all(p["status"]=="passed" for p in pairs) else "failed",
            "pairs":pairs, "commands_launched":False}


def _one(engine, node, nodes, args, deadline, done, completed):
    kind = node["kind"]
    if kind == "proof":
        return _proof(engine, node, args, deadline)
    if kind == "compare":
        return _compare(engine, nodes, done, node)
    if kind == "simulation":
        from .simulation import simulate
        from .sim_history import fetch
        result = simulate(engine, "run", suite=node["suite"], backend=node["backend"],
                          seeds=[args["seed"]], jobs=1, memory=node["reserve_mib"],
                          guarded=True, deadline=deadline)
        rows = result["executions"]
        if rows and fetch(engine, rows[0]["id"])["keys"] != node["keys"]:
            raise IterationError("Run differs from planned identity")
        return {"status":result["status"], "commands_launched":result["commands_launched"],
                "suite":node["suite"], "backend":node["backend"], "subject":node["subject"],
                "id":rows[0]["id"] if rows else None, "detail":rows[0].get("detail") if rows else None}
    name = node["stage"]
    order = topological_order(engine.profile, [name])
    records = engine._execute_schedule(order, [name], target=engine.profile.default_target,
                force=False, allow_side_effects=False, reuse_only=[name] if node["reuse_only"] or completed else [])
    if engine.profile.stages[name].kind == "test":
        engine._record_validations(records)
    row = records[0]
    return {"status":"passed" if row["status"]=="succeeded" else "failed", "id":row["run_id"],
            "stage":name, "cache_hit":row["cache_hit"], "commands_launched":not row["cache_hit"]}


def _tracked_one(engine, attempt_id, node, *args):
    with book.worker(engine,attempt_id,node["id"]):
        return _one(engine,node,*args)


def _forecast(engine, pid):
    path = _state_dir(engine)/"forecasts"/(pid+".json")
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        data = json.loads(path.read_text())
        if (not isinstance(data, dict) or data.pop("digest", None) != sha256_json(data)
                or data.get("plan_id") != pid or not isinstance(data.get("estimates"), dict)):
            return {}
        return data
    except (ValueError, OSError):
        return {}


def admission(engine, plan, completed, seconds):
    """Reprice serialized project stages under the lock, before any setup is launched."""
    from .decision import dispatch_policy, capabilities, admission_cost
    guarded = set(dispatch_policy(engine.profile).get("guard_stages", ()))
    if not guarded:
        return {}
    caps = capabilities(engine.profile.root)
    costs = {}
    for node in plan["nodes"]:
        name = node.get("stage")
        if name not in guarded or node["id"] in completed or node["reuse_only"]:
            continue
        target = engine.profile.stages[name].target or engine.profile.default_target
        history = [r for r in engine.store.list_runs(stage=name, limit=64) if r.get("target") == target]
        cost, source = admission_cost(history, caps[name])
        costs[name] = dict(seconds=cost, source=source, covers=caps[name].get("covers", []))
    total = sum(c["seconds"] for c in costs.values())
    if costs and not (plan["limits"].get("budget_id") or plan.get("task_id")):
        return dict(status="incomplete", reason="Use one --budget-id or --task-id for guarded work",
                    plan_id=plan["plan_id"], remaining_seconds=seconds, estimated_seconds=total,
                    deferred=costs, commands_launched=False, signoff=False)
    if total > seconds:
        return dict(status="incomplete", reason="estimated stage time exceeds remaining budget",
                    plan_id=plan["plan_id"], remaining_seconds=seconds, estimated_seconds=total,
                    deferred=costs, commands_launched=False, signoff=False)
    return {}


def _run(engine, plan, old):
    pid = plan["plan_id"]
    args = plan["limits"]
    now = time.monotonic()
    seconds = old.get("remaining_seconds", args["budget_seconds"])
    implementations = old.get("remaining_implementations", args["max_implementations"])
    deadline = now + seconds
    forecast = _forecast(engine, pid)
    engine._iteration_deadline = deadline
    nodes = {n["id"]:n for n in plan["nodes"]}
    pending = set(nodes)
    completed = set(old.get("completed", []))
    done, active = {}, {}
    worker_count = min(args["jobs"], getattr(os, "process_cpu_count", os.cpu_count)() or 1)
    if any(n.get("workers", 1) > worker_count for n in nodes.values()):
        del engine._iteration_deadline
        raise IterationError("Worker budget no longer fits host capacity")
    state = dict(plan_id=pid, execution_key=plan["execution_key"], account=book.account(plan),
                 attempt_id=uuid4().hex, pid=os.getpid(), host=socket.gethostname(),
                 owner_token=book.token(os.getpid()), forecast=forecast,
                 status="running", results=done, previous_attempt=old.get("attempt_id"))
    def save(*,initial=False,terminal=False):
        state.update(active=sorted(active.values()), pending=sorted(pending),
                     completed=sorted(completed), updated=time.time(),
                     remaining_seconds=max(0, round(deadline-time.monotonic(), 5)),
                     remaining_implementations=implementations)
        snapshot = dict(state, status=state["status"] if terminal else "running")
        book.save(engine,plan,snapshot,initial=initial)

    def priority(k):
        n = nodes[k]
        costly = n["kind"]=="stage" and (n["action"] == "ooc" or
                                        engine.profile.stages[n["stage"]].kind=="build")
        rank = 3 if n.get("action")=="ooc" else 2 if costly else 1 if n["kind"]=="stage" else 0
        # Hints may order independent work within a class, never change the DAG.
        cost = forecast.get("estimates",{}).get("node_costs",{}).get(k,{}).get("estimate_seconds")
        if type(cost) not in (float,int) or not math.isfinite(cost) or cost < 0:
            cost = None
        return rank, cost if cost is not None else float("inf"), k

    try:
        save(initial=True)
    except Exception:
        del engine._iteration_deadline
        raise
    try:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            while pending or active:
                if time.monotonic() >= deadline:
                    state.update(status="incomplete", reason="wall-time budget exhausted")
                ready = sorted((k for k in pending if set(nodes[k]["needs"]) <= done.keys()), key=priority)
                if state["status"] == "running":
                    for key in ready:
                        n = nodes[key]
                        if len(active) >= worker_count:
                            break
                        # Project adapters own their internal resource locks. Admit one at a
                        # time, after independent simulators and proof checks have finished.
                        if active and (n["kind"]=="stage" or any(nodes[k]["kind"]=="stage" for k in active.values())):
                            break
                        if n["reserve_mib"] + sum(nodes[k]["reserve_mib"] for k in active.values()) > args["memory_mib"]:
                            continue
                        if not active:
                            validate_plan(engine, plan)
                        if time.monotonic() >= deadline:
                            state.update(status="incomplete", reason="deadline reached before dispatch")
                            break
                        if n.get("action")=="ooc" and not n["reuse_only"] and key not in completed:
                            if not implementations:
                                state.update(status="blocked", reason="implementation budget exhausted")
                                break
                            implementations -= 1
                        pending.remove(key)
                        state["dispatching"] = key
                        save()
                        job = pool.submit(copy_context().run, _tracked_one, engine, state["attempt_id"],
                                          n, nodes, args, deadline, dict(done), key in completed)
                        active[job] = key
                        del state["dispatching"]
                        save()
                if not active:
                    if pending and state["status"] == "running":
                        raise IterationError("No admissible node")
                    break
                finished, _ = wait(active, return_when=FIRST_COMPLETED)
                for job in finished:
                    key = active.pop(job)
                    value = done[key] = job.result()
                    if value["status"] != "passed":
                        state["status"] = value["status"]
                    else:
                        completed.add(key)
                    save()
        validate_plan(engine, plan)
        if state["status"] == "running":
            state["status"] = "passed" if time.monotonic() <= deadline else "incomplete"
            if plan.get("remaining"):
                state.update(status="incomplete", diagnostic_status="passed", remaining=plan["remaining"])
    except Exception as ex:
        state.update(status="failed", reason=str(ex)[:500])
        raise
    finally:
        del engine._iteration_deadline
        state.update(elapsed_seconds=round(time.monotonic()-now, 6),
                     next_action="review remaining requirements" if state.get("diagnostic_status")=="passed"
                     else "review evidence" if state["status"]=="passed" else "review failure or budget")
        save(terminal=True)
    result = dict(state, mode="fast", goal=plan["goal"], signoff=False,
                  commands_launched=any(v.get("commands_launched") for v in done.values()),
                  run_ids=[v["id"] for v in done.values() if v.get("id")])
    if plan["task_id"]:
        from .task_journal import TaskJournal
        TaskJournal(_state_dir(engine)).update(plan["task_id"], {
            "run_ids":result["run_ids"], "acceptance":[{"mode":"fast", "plan_id":pid, "status":result["status"]}],
            "next_action":state["next_action"]}, event="fast_iteration_completed")
    return result


def execute(engine, plan, approval_id):
    if plan["status"] != "ready":
        raise PlanBlocked(plan["blockers"])
    pid = plan["plan_id"]
    action = _action(plan)
    try:
        with engine._mutation_guard(action):
            validate_plan(engine, plan)
            old = book.read(engine, plan)
            if old.get("status") == "running":
                return {"status":"incomplete", "reason":"Interrupted commands require owner review",
                        "plan_id":pid, "previous":old, "commands_launched":False, "signoff":False}
            refused = admission(engine, plan, old.get("completed", []),
                                old.get("remaining_seconds", plan["limits"]["budget_seconds"]))
            if refused:
                return refused
            if engine.profile.iteration_policy.get("strict_mode") or engine.profile.release_policy.get("strict_mode"):
                from .approvals import consume_plan_approval
                consume_plan_approval(_state_dir(engine), pid, approval_id)
            with authorized(engine, plan):
                return _run(engine, plan, old)
    except FlowError as ex:
        if ex.code != "FLOW-LOCK-BUSY":
            raise
        owner = ProjectRunLock.read_owner(engine.store.lock_path) or {}
        if not str(owner.get("action")).startswith("decision-"+plan["execution_key"]+"-"):
            raise
        return {"status":"running", "plan_id":owner["action"].rsplit("-",1)[1], "owner":owner,
                "commands_launched":False,
                "next_action":"plan-status", "signoff":False}
