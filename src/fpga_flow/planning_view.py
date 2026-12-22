"""Derive executable coverage, conservative bounds and advisory planning telemetry."""
import math


def _requirements(nodes):
    cold = any(n["kind"] == "proof" and not n["reuse_only"] for n in nodes)
    return {
        "jobs":max((n.get("workers",1) for n in nodes), default=1),
        "memory_mib":max((n["reserve_mib"] for n in nodes), default=0),
        "max_implementations":sum(n.get("action")=="ooc" and not n["reuse_only"] for n in nodes),
        "proof_command_seconds":360 if cold else 0,
        "minimum_dispatch_headroom_seconds":1 if cold else 0,
        "budget_seconds":361 if cold else 1,
        "wall_guarantee":False,
    }


def summarize(nodes, blocked, args, unresolved):
    """Keep all obligations. Only explicit independent simulation is a partial plan."""
    required = list(dict.fromkeys([n["id"] for n in nodes] + unresolved))
    runnable = set()
    remaining_impl = args["max_implementations"]
    reasons = {}
    for n in nodes:
        uid = n["id"]
        stage = n.get("stage")
        problems = [msg for msg in blocked if (
            (stage is not None and msg.endswith(":"+stage)) or
            (n["kind"] == "proof" and msg.startswith("proof-")) or
            msg.endswith(":"+uid))]
        if n["kind"] == "stage" and n["action"] == "ooc" and not n["reuse_only"]:
            if remaining_impl == 0:
                problems.append("implementation-budget")
            elif not problems:
                remaining_impl -= 1
        problems += ["requires:"+k for k in n["needs"] if k not in runnable]
        if problems:
            reasons[uid] = sorted(set(problems))
        else:
            runnable.add(uid)
    for uid in unresolved:
        reasons[uid] = ["missing-compatible-backend"]
    diagnostics = [n for n in nodes if n["kind"] in ("simulation","compare") and n["id"] in runnable]
    if "explicit-candidates-required" in blocked:
        diagnostics = []
    diagnostic_ids = {n["id"] for n in diagnostics}
    remaining = [uid for uid in required if uid not in diagnostic_ids]
    remaining.extend(reason for reason in blocked if reason.startswith(("unmapped:","missing-regression-")))
    return {
        "required":required, "optional":[], "runnable_now":sorted(runnable),
        "blocked":reasons, "minimum_budget":_requirements(nodes),
        "diagnostic_available":bool(diagnostics),
        "diagnostic_nodes":[n["id"] for n in diagnostics],
        "remaining":remaining if args["diagnostic_only"] else [],
        "full_blockers":sorted(set(blocked)),
    }, diagnostics


def telemetry(nodes, jobs, memory):
    """Greedy slot simulation with the same whole-stage exclusivity as execution.

    Estimates omit queueing by other processes. Null denotes a missing observation.
    """
    costs = {}
    estimates = {}
    hits = []
    for n in nodes:
        uid = n["id"]
        costs[uid] = {k:n[k] for k in ("prior","samples","hits","estimate_seconds","eligibility",
                                      "cost_source","covers") if k in n}
        if n.get("reuse_only") or n.get("hits",{}).get("run"):
            hits.append(uid)
            estimates[uid] = 0
        elif n.get("estimate_seconds") is not None:
            estimates[uid] = n["estimate_seconds"]
    missing = sorted(set(n["id"] for n in nodes)-estimates.keys())
    pending = list(nodes)
    done, active = set(), []
    now = 0
    while pending or active:
        for n in list(pending):
            if not set(n["needs"]) <= done:
                continue
            if active and (n["kind"]=="stage" or any(a["kind"]=="stage" for _,a in active)):
                continue
            if (sum(a["reserve_mib"] for _,a in active)+n["reserve_mib"] > memory
                    or len(active)+n.get("workers",1)>jobs):
                continue
            active.append((now+estimates.get(n["id"],0),n))
            pending.remove(n)
        if not active:
            break
        now = min(t for t,_ in active)
        done.update(n["id"] for t,n in active if t <= now)
        active = [(t,n) for t,n in active if t > now]
    return {"node_costs":costs, "reuse":hits, "missing_estimates":missing,
            "predicted_tool_seconds":None if missing else round(math.fsum(estimates.values()),6),
            "predicted_wall_seconds":None if missing or pending else round(now,6),
            "not_modeled":["external-queue","cache-verification","archiving"],
            "estimate_scope":"stage wall and simulator command plus observed overhead",
            "missing_evidence":[n["id"] for n in nodes if n["id"] not in hits]}
