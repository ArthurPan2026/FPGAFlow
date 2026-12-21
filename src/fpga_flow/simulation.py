"""Offline plans and explicitly requested simulation batches."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import os
import time

from .fingerprint import sha256_json
from .sim_backend import cached, execute
from .sim_contract import RAM, identities, load, providers
from .sim_compare import compare_runs
from .sim_history import history, fetch, record, timings, eligibility

# Only ranks unmeasured candidates. Never report these as measurements.
PRIOR = {"iverilog":(.12,0,.05),"verilator":(1,6,.01),"ghdl":(.2,.3,1),"xsim":(3,4,6)}


def _identity(cfg, keys):
    return sha256_json([cfg["suite"],cfg["contract"],keys["elaborate"],list(cfg["vectors"].items())])


def plan(engine, cfg, seeds, backend, memory, fresh=False):
    base = engine.store._safe_output_path("simulation-v1")
    candidates = {}
    for name in cfg["spec"]["backends"]:
        reasons = list(cfg["providers"][name]["blocked"])
        if RAM[name] > memory:
            reasons.append("memory-budget")
        if reasons:
            candidates[name] = {"blocked":reasons}
            continue
        ks = [identities(cfg,name,s) for s in seeds]
        stats = timings(engine, name, _identity(cfg, ks[0]), ks[0])
        states = [eligibility(engine, k["run"]) for k in ks]
        hits, estimate, costs = {}, 0, {}
        for i,stage in enumerate(("compile","elaborate","run")):
            keys = ks if stage=="run" else ks[:1]
            hits[stage] = sum(bool(base.exists() and
                    (stage != "run" or states[j]["status"] == "eligible") and
                    cached(base,stage,key[stage])) for j, key in enumerate(keys))
            misses = len(keys)-hits[stage] if not (stage=="run" and fresh) else len(keys)
            if stage == "elaborate" and name == "iverilog":
                continue
            costs[stage] = misses * stats.get(stage,{}).get("median_seconds",PRIOR[name][i])
        if hits["elaborate"]:
            costs["compile"] = 0
        if fresh or hits["run"] < len(seeds):
            estimate = sum(costs.values())
        overhead = stats.get("overhead", {}).get("median_seconds", 0)
        estimate += overhead * (len(seeds) if fresh else len(seeds)-hits["run"])
        candidates[name] = {"blocked":[],"hits":hits,"measured":stats, "keys":ks, "eligibility":states,
                 "estimate_seconds":round(estimate,5),"reserve_mib":RAM[name],
                 "uses_cold_start_prior":not all(k in stats for k in
                       (("compile","run") if name=="iverilog" else ("compile","elaborate","run")))}
    allowed = [k for k,v in candidates.items() if not v["blocked"]]
    if backend != "auto" and backend not in allowed:
        raise ValueError(f"Cannot run {backend}: {candidates.get(backend, 'outside-contract')}")
    if not allowed:
        raise ValueError(f"No eligible simulator: {candidates}")
    selected = min(allowed,key=lambda k:candidates[k]["estimate_seconds"]) if backend=="auto" else backend
    return {"status":"planned","commands_launched":False,"selected":selected,"suite":cfg["suite"],
            "design_id": cfg["design_id"], "subject_sources": cfg["subject_sources"],
            "trace_scope": cfg["spec"].get("trace", {}).get("mode", "diagnostic"),
            "candidates":candidates,"contract":cfg["contract"],"seeds":seeds,"signoff":False}


def _inspect(engine,cfg,run_id):
    previous = fetch(engine,run_id)
    if previous.get("contract") != cfg["contract"] or previous["suite"] != cfg["suite"]:
        raise ValueError("Replay contract changed")
    if previous["keys"] != identities(cfg,previous["backend"],previous["seed"]):
        raise ValueError("Replay input or tool identity changed")
    return previous


def simulate(engine, operation, *, suite=None, manifest="simulation.json", backend="auto", seeds=None,
             jobs=1, memory=4096, repeat=1, run_id=None, fresh=False, limit=20,
             mode="fast", guarded=False, deadline=None):
    started = time.monotonic()
    if mode not in ("fast", "full"):
        raise ValueError("Simulation mode must be fast or full")
    if operation == "providers":
        return {"providers":providers(),"status":"report-only","commands_launched":False}
    if operation == "history":
        return history(engine,suite,limit)
    if operation not in {"run","plan","compare","benchmark","replay"}:
        raise ValueError("Unknown simulation operation")
    if not (1 <= jobs <= 16 and 128 <= memory <= 65536 and 1 <= repeat <= 20):
        raise ValueError("Expected jobs 1..16, memory 128..65536 MiB and repeat 1..20")
    if operation != "benchmark" and repeat != 1:
        raise ValueError("Only benchmark accepts repeat")
    if operation != "plan":
        from .authority import check_action
        check_action(engine, "sim-"+operation, stage=suite)
    if operation=="replay":
        if not run_id:
            raise ValueError("Supply an experiment ID")
        original = fetch(engine,run_id)
        if "run_ids" in original:
            original = fetch(engine,original["run_ids"][0])
            operation = "compare"
        if "manifest" not in original:
            raise ValueError("Replay a simulation or comparison ID")
        manifest,suite = original["manifest"],original["suite"]
    elif run_id:
        raise ValueError("Only replay accepts a run ID")
    root = engine.profile.root
    cfg = load(root,suite,manifest)
    if run_id:
        old = fetch(engine,run_id)
        replay_rows = [_inspect(engine,cfg,u) for u in old.get("run_ids",[run_id])]
        backend = replay_rows[0]["backend"] if len(replay_rows)==1 else "auto"
        seeds,fresh = [replay_rows[0]["seed"]], True
    seeds = [0] if seeds is None else list(seeds)
    if not 1 <= len(seeds) <= 128 or len(set(seeds)) != len(seeds):
        raise ValueError("Supply 1..128 distinct seeds")
    if operation=="benchmark":
        fresh = True
    if operation=="compare" and (not cfg["spec"].get("trace") or backend!="auto"):
        raise ValueError("Comparison requires a trace contract and all declared backends")
    result = plan(engine,cfg,seeds,backend,memory,fresh)
    result.update(mode=mode, planning_seconds=round(time.monotonic()-started, 6))
    if operation=="plan":
        return result
    many = operation=="compare" or (operation=="benchmark" and backend=="auto")
    names = list(cfg["spec"]["backends"]) if many else [result["selected"]]
    if run_id:
        names = [r["backend"] for r in replay_rows]
    if operation=="compare" and len(names)<2:
        raise ValueError("Need at least two backends")
    for b in names:
        if result["candidates"][b]["blocked"]:
            raise ValueError(f"Required backend blocked: {b} {result['candidates'][b]['blocked']}")
    if len(seeds)*len(names)*repeat>256:
        raise ValueError("Batch limit is 256 runs")
    available = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    workers = min(jobs, available, memory // max(RAM[n] for n in names))
    result.update(worker_limit=workers,reserved_mib_per_worker=max(RAM[n] for n in names),memory_mib=memory)
    base = engine.store._safe_output_path("simulation-v1")
    records = []

    def one(name, seed, cold, queued_at):
        keys = identities(cfg, name, seed)
        if keys != result["candidates"][name]["keys"][seeds.index(seed)]:
            raise ValueError("Simulation recipe changed before dispatch")
        row = execute(root, base, cfg, name, seed, keys, fresh=fresh, cold=cold,
                      engine=engine, deadline=deadline, queued_at=queued_at)
        if run_id:
            row["replay_of"] = run_id
        record(engine, "simulation", suite, name, _identity(cfg, keys), row, row["id"])
        state = eligibility(engine, keys["run"])
        return dict(row, eligibility=state)

    lock = nullcontext() if guarded else engine._mutation_guard("sim-"+operation)
    pairs = []
    problem = None
    groups = [(i, s) for i in range(repeat) for s in seeds]
    with lock, ThreadPoolExecutor(max_workers=workers) as pool:
        base.mkdir(parents=True,exist_ok=True)
        # Compare at the first seed boundary, before issuing more work. The
        # first model for each backend is produced once before parallel use.
        while groups:
            if deadline is not None and time.monotonic() >= deadline:
                problem = "incomplete"
                break
            width = 1 if not records or operation == "compare" else max(1, workers // len(names))
            batch, groups = groups[:width], groups[width:]
            jobs = [pool.submit(one, b, s, operation=="benchmark" and i==0 and s==seeds[0],
                                time.monotonic()) for i, s in batch for b in names]
            rows = [job.result() for job in jobs]
            records.extend(rows)
            for row in rows:
                if row["eligibility"]["status"] == "conflict":
                    problem = "conflict"
                elif row["status"] != "passed" and problem != "conflict":
                    problem = row["status"]
            if operation == "compare" and all("log_sha256" in row for row in rows):
                for pair in compare_runs(root, rows, cfg["spec"]["trace"]):
                    if run_id:
                        pair["replay_of"] = run_id
                    pair["id"] = record(engine, "comparison", suite, "+".join(names), cfg["contract"], pair)
                    pairs.append(pair)
                    if pair["status"] != "passed" and problem is None:
                        problem = "failed"
            if problem and mode == "fast":
                break
    result.update(status=problem or "passed", comparisons=pairs,
                  undispatched=len(groups)*len(names),
                  commands_launched=any(r["commands_launched"] for r in records),
                  executions=[{**{k:v for k,v in row.items() if k not in ("keys","manifest","contract","stages")},
                               "stages":[{k:v for k,v in s.items() if k!="commands"} for s in row["stages"]]}
                              for row in records])
    result["measurements"] = {n:timings(engine,n,_identity(cfg,k),k) for n in names
                              for k in [result["candidates"][n]["keys"][0]]}
    result["wall_seconds"] = round(time.monotonic() - started, 6)
    result["command_seconds"] = round(sum(r["command_seconds"] for r in records), 6)
    return result
