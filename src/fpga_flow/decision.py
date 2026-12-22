"""Goal-scoped plans. A hint may select a check but cannot authorize an action."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
import re

from .advisor import summarize
from .config import topological_order
from .engine import _runner_name
from .fingerprint import _safe_relative, sha256_file, sha256_json, request_snapshot
from .impact import _scope
from .iteration import _atomic_json, _hash_path, _review_inputs, _state_dir, IterationError

GOALS = {"quick-validation", "diagnose", "compare-candidates", "regression"}
DEFAULTS = {"sim_suites": [], "backend": "auto", "seed": 0, "jobs": 1, "memory_mib": 4096,
            "budget_seconds": 300, "max_implementations": 0, "no_xsim": False,
            "proof_campaign": None, "proof_variant": None, "budget_id": None, "diagnostic_only": False}


def options(raw):
    if raw is not None and (not isinstance(raw, dict) or set(raw) - DEFAULTS.keys()):
        raise IterationError("Unknown verification budget or option")
    args = DEFAULTS | (raw or {})
    for name, low, high in (("seed", 0, 2**31-1), ("jobs", 1, 16), ("memory_mib", 128, 65536),
                            ("budget_seconds", 1, 86400), ("max_implementations", 0, 1)):
        if type(args[name]) is not int or not low <= args[name] <= high:
            raise IterationError(f"{name} requires an integer in {low}..{high}")
    if args["budget_id"] is not None and not (
            isinstance(args["budget_id"], str) and re.fullmatch(r"(?:workspace\.)?[a-zA-Z0-9_-]{1,64}", args["budget_id"])):
        raise IterationError("Invalid budget ID")
    if type(args["diagnostic_only"]) is not bool:
        raise IterationError("Expected a boolean diagnostic_only")
    suites = args["sim_suites"]
    if not isinstance(suites, list) or not all(isinstance(k, str) for k in suites) or len(suites) > 64:
        raise IterationError("Invalid simulation suites")
    if type(args["no_xsim"]) is not bool or args["backend"] not in ("auto","iverilog","ghdl","verilator","xsim"):
        raise IterationError("Invalid simulator options")
    proof = (args["proof_campaign"], args["proof_variant"])
    if any(x is not None for x in proof) and not all(isinstance(x, str) and x for x in proof):
        raise IterationError("Supply both proof_campaign and proof_variant")
    return args


def _read(root, filename):
    path = _safe_relative(root, filename, must_exist=True)
    if path.stat().st_size > 1024*1024:
        raise IterationError("Oversized plan input")
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise IterationError(f"Expected object in {filename}")
    return obj


def capabilities(root):
    if not (root/"verification.json").exists():
        return {}
    data = _read(root, "verification.json")
    from jsonschema import Draft202012Validator
    schema = Path(__file__).with_name("schema")/"verification-v1.schema.json"
    error = next(Draft202012Validator(json.loads(schema.read_text())).iter_errors(data), None)
    if error:
        raise IterationError(f"verification.json {error.json_path}: {error.message[:180]}")
    if not set(data.get("negative_suites", ())) <= set(data.get("explicit_suites", ())):
        raise IterationError("Negative suites require explicit selection")
    for cap in data["stages"].values():
        if data.get("shared_scripts", {}).keys() & cap.get("scripts", {}).keys():
            raise IterationError("Duplicate stage and shared script bindings")
        cap["scripts"] = data.get("shared_scripts", {}) | cap.get("scripts", {})
    return data["stages"]


def simulation_nodes(engine, names, goal, args):
    from .sim_contract import load, RAM, identities
    from .simulation import plan
    cfgs, candidates = {}, {}
    for name in names:
        cfg = cfgs[name] = load(engine.profile.root, name)
        report = plan(engine, cfg, [args["seed"]], args["backend"], args["memory_mib"])
        candidates[name] = {k: v for k,v in report["candidates"].items()
                            if not v["blocked"] and (not args["no_xsim"] or k != "xsim")
                            and args["backend"] in ("auto", k)}
        if not candidates[name]:
            raise IterationError(f"No compatible backend within budget for {name}")
    shared = None
    if goal == "compare-candidates":
        if len(cfgs) < 2:
            raise IterationError("Choose at least two distinct simulation suites")
        common = set.intersection(*(set(c) for c in candidates.values()))
        if not common:
            raise IterationError("No common approved backend")
        shared = min(sorted(common), key=lambda k: sum(c[k]["estimate_seconds"] for c in candidates.values()))
    nodes, contracts, designs = [], set(), set()
    for name, cfg in cfgs.items():
        allowed = candidates[name]
        backend = shared or min(allowed, key=lambda k: allowed[k]["estimate_seconds"])
        costs = allowed[backend]
        spec = cfg["spec"]
        dut = spec.get("design_sources", spec["sources"])
        subject = cfg['design_id']
        designs.add(subject)
        if shared:
            if "design_sources" not in spec or spec.get("trace", {}).get("version") != 2:
                raise IterationError("Candidate comparisons require explicit design_sources and v2 trace")
            bench = [(s, digest) for s, digest in cfg["sources"].items() if s not in dut]
            if not bench:
                raise IterationError("Missing independent bench")
            contracts.add(sha256_json([bench, list(cfg["vectors"].items()), spec["trace"],
                                       spec["top"], spec["pass"], spec.get("seed_port")]))
        nodes.append(dict(id="sim/"+name, kind="simulation", suite=name, backend=backend, needs=[],
                          reserve_mib=RAM[backend], subject=subject, design_sources=dut,
                          keys=identities(cfg, backend, args["seed"]), contract=cfg["contract"],
                          estimate_seconds=costs["estimate_seconds"], prior=costs["uses_cold_start_prior"],
                          samples=costs["measured"].get("run", {}).get("samples", 0),
                          eligibility=costs["eligibility"][0]["status"], hits=costs["hits"]))
    if shared:
        if len(contracts) != 1 or len(designs) != len(nodes):
            raise IterationError("Need distinct DUTs and identical bench, stimulus and trace contracts")
        nodes.append(dict(id="compare", kind="compare", needs=[n["id"] for n in nodes],
                          reserve_mib=64, contract=contracts.pop()))
    return nodes


def proof_identity(root, args):
    from . import proof
    data = _read(root, args["proof_campaign"])
    try:
        sources = proof.inputs(root, data, args["proof_variant"])
        binaries = proof.tools(("sby","eqy","yosys","yosys-smtbmc","bitwuzla"))
        return dict(sources={k: sha256_file(v) for k,v in sources.items()}, tools=binaries,
                    adapter=sha256_file(Path(proof.__file__)), top=data["top"])
    except (KeyError, TypeError) as ex:
        raise IterationError("Invalid proof campaign") from ex


def capability_draft(engine, stages):
    """Describe the current commands for human review. Never write or authorize an action."""
    profile = engine.profile
    names = sorted(set(stages))
    if not names or set(names) - profile.stages.keys():
        raise IterationError("Select known project stages for review")
    pinned = _review_inputs(profile, names)
    old = capabilities(profile.root)
    rows = {}
    for name in names:
        stage = profile.stages[name]
        prior = old.get(name, {})
        paths = set(prior.get("scripts", {}))
        workers = None
        for i, token in enumerate(stage.command):
            if Path(token).suffix.lower() in (".py", ".tcl", ".sh", ".bat", ".ps1"):
                paths.add(token)
            if token.startswith("--jobs=") and token[7:].isdigit():
                workers = int(token[7:])
            if i and stage.command[i-1] in ("--jobs", "-j") and token.isdigit():
                workers = int(token)
        rows[name] = {"command":list(stage.command), "contract":pinned[name]["contract"],
                      "outputs":list(stage.outputs), "toolchains":list(stage.toolchains),
                      "observed_workers_option":workers, "previously_declared":prior or None,
                      "scripts":{p:_hash_path(profile.root,p) for p in sorted(paths)},
                      "requires_review":["nested programs","action","workers","reserve_mib","outputs"]}
    return {"status":"review-required", "commands_launched":False, "authorized":False, "draft":rows}


def _proof_ready(engine, args, identity):
    """An existing directory alone is not a receipt for proof, cover and equivalence."""
    from .study_review import _proof
    folder = engine.store._safe_output_path("lab", "proof-" + sha256_json(identity))
    if not folder.exists():
        return False
    variant = args["proof_variant"]
    root = engine.profile.root
    config = _read(root, args["proof_campaign"])
    _proof(root, folder.relative_to(root).as_posix(), {
        "config":config, "sources":{variant:identity["sources"]},
        "code":{"proof":identity["adapter"]}, "tools":identity["tools"]}, variant)
    return True


def _check_capability(root, stage, cap, blocked):
    # The reviewed action also pins the adapter programs. A stage name or kind
    # cannot turn a route script into a cheap simulation.
    tokens = [str(x) for x in stage.command]
    action = cap.get("action", "unknown")
    if (any(re.fullmatch(r"(?:synth|route|place|impl|implementation|ooc)(?:_design)?", t.lower())
            for t in tokens) and action != "ooc"):
        blocked.append(f"implementation-action:{stage.name}")
    scripts = cap.get("scripts", {})
    for t in tokens:
        if Path(t).suffix.lower() in (".py",".tcl",".sh",".bat",".ps1") and t not in scripts:
            blocked.append(f"unreviewed-script:{stage.name}")
    for i, token in enumerate(tokens):
        workers = (token[7:] if token.startswith("--jobs=")
                   else token if i and tokens[i-1] in ("-j", "--jobs") else None)
        if workers is not None and (not workers.isdigit() or int(workers) > cap.get("workers", 1)):
            blocked.append(f"unreserved-workers:{stage.name}")
    for path, expected in scripts.items():
        file = _safe_relative(root,path)
        if not file.is_file() or sha256_file(file) != expected:
            blocked.append(f"adapter-changed:{stage.name}")
    for pattern in cap.get("script_globs", []):
        if ".." in Path(pattern).parts or Path(pattern).is_absolute():
            raise IterationError("Expected local script glob")
        for path in root.glob(pattern):
            if path.is_file() and path.relative_to(root).as_posix() not in scripts:
                blocked.append(f"unreviewed-script:{stage.name}")
                break
    if cap.get("workers", 1) < 1:
        raise IterationError("Invalid worker reservation")
    return scripts


def dispatch_policy(profile):
    path = profile.root / "verification.json"
    if not path.is_file():
        return {}
    policy = _read(profile.root, path.name)
    if "dispatch" not in policy:
        return {}
    caps = capabilities(profile.root)
    dispatch = policy["dispatch"]
    for key in ("guard_stages", "separate_builds"):
        for name in dispatch.get(key, ()):
            if name not in profile.stages or (key == "separate_builds" and profile.stages[name].kind != "build"):
                raise IterationError(f"Invalid {key} stage: {name}")
            if key == "guard_stages" and not caps.get(name, {}).get("cold_seconds"):
                raise IterationError(f"Missing cold cost for {name}")
    for name in dispatch.get("focus_rules", ()):
        if not profile.iteration_policy.get("rules", {}).get(name, {}).get("suites"):
            raise IterationError(f"Missing mandatory suite for focus rule: {name}")
    return dispatch


def admission_cost(records, cap):
    """Use conservative observed costs for planning. Never treat a cache hit as a timing sample."""
    samples = sorted(r["elapsed_seconds"] for r in records
                     if r.get("status") == "succeeded" and not r.get("cache_hit")
                     and type(r.get("elapsed_seconds")) in (int, float) and r["elapsed_seconds"] > 0)
    if not samples:
        return cap.get("cold_seconds"), "cold"
    if len(samples) < 5:
        return max(samples), "observed-max"
    return samples[(9 * len(samples) - 1) // 10], "p90"


def stage_nodes(engine, required, args, blocked):
    if not required:
        return [], {}
    profile = engine.profile
    actions = capabilities(profile.root)
    order = topological_order(profile, sorted(required))
    reviewed = _review_inputs(profile, order)
    nodes = []
    for name in order:
        stage = profile.stages[name]
        cap = actions.get(name, {})
        action = cap.get("action", "unknown")
        resource = cap.get("reserve_mib", 0)
        scripts = _check_capability(profile.root, stage, cap, blocked)
        if cap.get("workers", 1) > args["jobs"]:
            blocked.append(f"worker-budget:{name}")
        if (stage.kind not in ("test","build") or stage.side_effects or stage.destructive
                or stage.external_inputs or _runner_name(stage) != "command"
                or stage.target and stage.target != profile.default_target):
            blocked.append(f"unsupported-stage:{name}")
        if action == "unknown" or cap.get("contract") != reviewed[name]["contract"]:
            blocked.append(f"unreviewed-action:{name}")
        if (args["no_xsim"] and action == "xsim") or resource > args["memory_mib"]:
            blocked.append(f"budget:{name}")
        records = [r for r in engine.store.list_runs(stage=name, limit=64)
                   if r.get("target") == (stage.target or profile.default_target)]
        history = summarize(records)
        estimate, source = admission_cost(records, cap)
        hit = engine._cache_state(name, target=stage.target or profile.default_target)[0]
        nodes.append(dict(id="stage/"+name, kind="stage", stage=name, action=action, scripts=scripts,
                          workers=cap.get("workers", 1),
                          needs=["stage/"+d for d in stage.needs], reserve_mib=resource, reuse_only=hit,
                          estimate_seconds=0 if hit else estimate,
                          cost_source="cache" if hit else source,
                          covers=cap.get("covers", []),
                          samples=history["successful_samples"]))
    if sum(n["action"]=="ooc" and not n["reuse_only"] for n in nodes) > args["max_implementations"]:
        blocked.append("implementation-budget")
    return nodes, reviewed

def _selection(engine, paths, goal, args, stages, suites):
    profile = engine.profile
    impact = _scope(profile, paths, {"linked_files": []})
    explicit = set(suites) | set(impact["rule_suites"])
    required = set(stages) | set(impact["rule_stages"])
    root = profile.root
    policy = _read(root, "verification.json") if (root/"verification.json").is_file() else {}
    if policy:
        capabilities(root)
    available = _read(root, "simulation.json").get("suites", {}) if (root/"simulation.json").exists() else {}
    if not isinstance(available, dict) or not all(isinstance(v, dict) for v in available.values()):
        raise IterationError("Invalid simulation suites")
    selected = list(dict.fromkeys(args["sim_suites"]))
    if not selected:
        for name, item in available.items():
            if name not in policy.get("explicit_suites", []) and set(paths).intersection(item.get("sources", ())):
                selected.append(name)
    bound = {p for name in selected for p in available.get(name, {}).get("sources", ())}
    uncovered = set(paths) - bound
    remaining = _scope(profile, sorted(uncovered), {"linked_files": []})
    suggested = impact["candidate_suites"] if goal == "regression" else remaining["candidate_suites"]
    dispatch = dispatch_policy(profile)
    if dispatch and goal in ("quick-validation", "diagnose"):
        # Exclude advisory fan-out per path. A second changed path can still
        # require the same suite, as can an explicit request or a mandatory rule.
        focused = set(dispatch.get("focus_rules", ()))
        other = [p for p in sorted(uncovered)
                 if not focused.intersection(_scope(profile, [p], {"linked_files":[]})["matching_rules"])]
        narrowed = _scope(profile, other, {"linked_files":[]})["candidate_suites"]
        impact["deferred_advisory"] = sorted(set(suggested) - set(narrowed) - explicit)
        suggested = narrowed
        separate = required.intersection(dispatch.get("separate_builds", ())) - set(stages)
        required.difference_update(separate)
        impact["separate_builds"] = sorted(separate)
    # Explicit requirements survive a simulator match. Never expand every owning suite.
    selected_suites = explicit | set(suggested)
    if selected_suites - profile.suites.keys():
        raise IterationError(f"Unknown suites: {sorted(selected_suites - profile.suites.keys())}")
    for suite in selected_suites:
        required.update(profile.suites[suite])
    if required - profile.stages.keys():
        raise IterationError(f"Unknown stages: {sorted(required - profile.stages.keys())}")
    blocked = []
    closure = set(topological_order(profile, sorted(required))) if required else set()
    if "separate_builds" in impact:
        impact["separate_builds"] = sorted(set(impact["separate_builds"]) - closure)
    if args["proof_variant"]:
        from .proof import inputs
        config = _read(root, args["proof_campaign"])
        try:
            verified = inputs(root, config, args["proof_variant"])
        except (KeyError, TypeError) as ex:
            raise IterationError("Invalid proof campaign") from ex
        uncovered -= {p.relative_to(root).as_posix() for p in verified.values()}
    for path in sorted(uncovered):
        match = _scope(profile, [path], {"linked_files": []})
        mandatory = set(match["rule_suites"]) - set(profile.iteration_policy.get("fast_suites", []))
        if (not closure.intersection(match["direct_stages"] + match["rule_stages"])
                and not mandatory and Path(path).suffix.lower() not in (".md", ".rst", ".png", ".svg")):
            blocked.append("unmapped:"+path)
    if not required and not selected and not args["proof_variant"]:
        blocked.append("no-coverage")
    if goal == "regression" and not selected_suites:
        blocked.append("missing-regression-scope")
    if goal == "compare-candidates" and not args["sim_suites"]:
        blocked.append("explicit-candidates-required")
    return impact, selected, required, sorted(selected_suites), blocked


def _build(engine, paths, *, goal, limits, task_id, stages, suites, rationale):
    from .planning_view import summarize as coverage, telemetry
    if goal not in GOALS:
        raise IterationError("Unsupported plan goal")
    root = engine.profile.root
    args = options(limits)
    phases = {}
    tick = time.monotonic()

    def mark(name):
        nonlocal tick
        now = time.monotonic()
        phases[name] = round(now-tick,6)
        tick = now

    impact, names, required, selected, blocked = _selection(engine, paths, goal, args, stages, suites)
    mark("selection")
    nodes, unresolved = [], []
    for group in ([names] if goal == "compare-candidates" else [[n] for n in names]):
        try:
            nodes.extend(simulation_nodes(engine, group, goal, args))
        except ValueError as exc:
            if not str(exc).startswith(("No eligible simulator", "No compatible backend",
                                        "Cannot run ", "No common approved backend")):
                raise
            blocked.extend("no-backend:sim/"+name for name in group)
            unresolved.extend("sim/"+name for name in group)
            if goal == "compare-candidates":
                unresolved.append("compare")
    for node in nodes:
        if node.get("eligibility") in ("conflict","unknown"):
            blocked.append("frozen-evidence:"+node["id"])
    mark("simulation")
    if args["proof_variant"]:
        identity = proof_identity(root, args)
        dut = _read(root, args["proof_campaign"])["variants"][args["proof_variant"]]
        if names and not any([dut] == n.get("design_sources") for n in nodes):
            blocked.append("proof-subject-mismatch")
        if args["memory_mib"] < 1024:
            blocked.append("proof-memory")
        try:
            ready = _proof_ready(engine, args, identity)
        except (OSError, ValueError, KeyError, TypeError):
            ready = False
            blocked.append("proof-invalid-receipt")
        if not ready and args["budget_seconds"] <= 360:
            blocked.append("proof-time-budget")
        nodes.append(dict(id="proof", kind="proof", needs=[], identity=identity, reserve_mib=1024,
                          reuse_only=ready))
    mark("proof_review")
    planned, reviewed = stage_nodes(engine, required, args, blocked)
    if not any(n["kind"] in ("simulation","proof") for n in nodes) and not any(
            engine.profile.stages[n["stage"]].kind == "test" for n in planned):
        blocked.append("no-check")
    early = [n["id"] for n in nodes]
    for node in planned:
        if node["action"] == "ooc" or engine.profile.stages[node["stage"]].kind == "build":
            node["needs"].extend(early)
    nodes.extend(planned)
    mark("stage_review")
    summary, short = coverage(nodes, blocked, args, unresolved)
    policy = _read(root,"verification.json") if (root/"verification.json").is_file() else {}
    suites_by_name = (_read(root,"simulation.json").get("suites", {})
                      if (root/"simulation.json").is_file() else {})
    summary["explicit_options"] = sorted(name for name in policy.get("explicit_suites",())
        if name in suites_by_name and set(paths).intersection(suites_by_name[name]["sources"])
        and name not in policy.get("negative_suites",()))
    if args["diagnostic_only"]:
        if not short:
            blocked = ["no-independent-diagnostic"]
        else:
            blocked = []
        nodes = short
    mark("coverage")
    estimates = telemetry(nodes, args["jobs"], args["memory_mib"])
    # Timings describe a preview only. Do not issue new approvals or change
    # execution identity when the estimator acquires more samples.
    dry = [{k:v for k,v in node.items() if k not in (
        "estimate_seconds","hits","samples","prior","eligibility","cost_source")} for node in nodes]
    if impact.get("separate_builds"):
        summary["remaining"].extend("stage/" + s for s in impact["separate_builds"])
    identity = {
        "schema_version":4, "mode":"fast", "goal":goal, "limits":args,
        "diagnostic_only":args["diagnostic_only"], **summary,
        "project_id": engine.profile.project_id, "project_root": str(root),
        "manifest_sha256": sha256_file(engine.profile.config_path),
        "policies": {f: _hash_path(root, f) for f in ("simulation.json", "verification.json")},
        "changed_paths": {p: _hash_path(root, p) for p in paths},
        "reviewed_inputs": reviewed, "impact": impact, "nodes": dry,
        "validation_suites": selected, "task_id": task_id, "rationale": rationale,
        "status": "blocked" if blocked else "ready", "blockers": sorted(set(blocked)),
        "commands_launched": False, "signoff": False,
        "next_action": ("plan-diagnostic" if blocked and short else "review-blockers" if blocked
                        else "execute-independent-diagnostic" if args["diagnostic_only"] else "execute-reviewed-plan"),
    }
    from .experiment_budget import policy
    identity["implementation_budget"]=policy(engine)
    identity["execution_key"] = sha256_json([
        identity["project_id"], identity["project_root"], identity["manifest_sha256"], goal,
        {k:v for k,v in args.items() if k != "budget_id"},
        identity["policies"], identity["reviewed_inputs"], identity["changed_paths"],
        [{k:v for k,v in n.items() if k not in ("cache_hit","reuse_only")} for n in dry]])
    plan_id = sha256_json(identity)[:24]
    result = dict(identity, plan_id=plan_id)
    mark("identity")
    return result, phases, estimates


def prepare(engine, paths, *, goal, limits, task_id, stages, suites, rationale, persist=True):
    start = time.monotonic()
    with request_snapshot() as snapshot:
        result, phases, estimates = _build(engine, paths, goal=goal, limits=limits, task_id=task_id,
                                           stages=stages, suites=suites, rationale=rationale)
    reviewed = time.monotonic()
    plan_id = result["plan_id"]
    if persist:
        _atomic_json(_state_dir(engine)/"plans"/(plan_id+".json"), result)
        forecast = dict(plan_id=plan_id, observed_ns=time.time_ns(), estimates=estimates)
        _atomic_json(_state_dir(engine)/"forecasts"/(plan_id+".json"),
                     dict(forecast, digest=sha256_json(forecast)))
        if task_id:
            from .task_journal import TaskJournal
            TaskJournal(_state_dir(engine)).update(task_id, {
                "decisions": [{"type":"bounded_plan", "plan_id":plan_id, "status":result["status"]}],
                "next_action": result["next_action"]}, event="fast_plan_created")
    return dict(result, telemetry=estimates, timing={
        "phases_seconds":phases, "snapshot":snapshot.stats(),
        "persistence_seconds":round(time.monotonic()-reviewed,6),
        "wall_seconds":round(time.monotonic()-start,6)})


def validate_plan(engine, plan):
    from .experiment_budget import policy
    if plan.get("implementation_budget")!=policy(engine):
        raise IterationError("Implementation budget changed after review")
    if plan.get("schema_version") != 4:
        raise IterationError("Legacy plan must be reviewed again")
    if sha256_json({k:v for k,v in plan.items() if k not in ("plan_id","telemetry","timing")})[:24] != plan["plan_id"]:
        raise IterationError("Plan decisions changed after review")
    if (plan["project_root"] != str(engine.profile.root) or plan["project_id"] != engine.profile.project_id
            or plan["manifest_sha256"] != sha256_file(engine.profile.config_path)):
        raise IterationError("Project or manifest changed")
    for path, digest in (plan["changed_paths"] | plan["policies"]).items():
        if _hash_path(engine.profile.root, path) != digest:
            raise IterationError(f"Changed input moved after plan creation: {path}")
    if _review_inputs(engine.profile, plan["reviewed_inputs"]) != plan["reviewed_inputs"]:
        raise IterationError("Stage inputs or configuration changed during pre-build checks")
    args = plan["limits"]
    for node in plan["nodes"]:
        for path, expected in node.get("scripts", {}).items():
            if _hash_path(engine.profile.root, path) != expected:
                raise IterationError("Reviewed adapter changed")
        if node["kind"] == "simulation":
            from .sim_contract import load, identities
            cfg = load(engine.profile.root, node["suite"])
            if (cfg["contract"] != node["contract"] or cfg["design_id"] != node["subject"] or
                    identities(cfg, node["backend"], args["seed"]) != node["keys"]):
                raise IterationError("Simulation input or tool changed")
        elif node["kind"] == "proof" and proof_identity(engine.profile.root, args) != node["identity"]:
            raise IterationError("Formal inputs changed")
        elif node["kind"]=="proof" and node.get("reuse_only") and not _proof_ready(engine, args, node["identity"]):
            raise IterationError("Formal receipt no longer available")
