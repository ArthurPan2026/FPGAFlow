"""Scenario coverage and sensitivity. No estimated row can fill a measured cell."""
from __future__ import annotations

from copy import deepcopy

from .fingerprint import sha256_json


def scenario(pair):
    return sha256_json([pair["origin"],pair["context"],pair["place"],pair["route"]])[:20]


def matrix(evaluated, goal, ranking):
    states = {r["name"]:r["status"] for r in evaluated}
    options = [n for n,s in states.items() if s != "rejected"]
    cells, contexts = {}, {}
    for row in evaluated:
        key = row["name"]
        cells[key] = {}
        for pair in row["pairs"]:
            sid = scenario(pair)
            if sid in cells[key]:
                raise ValueError("Duplicate measurement for candidate / scenario")
            contexts[sid] = {k:pair.get(k) for k in ("origin","context","place","route","environment_verified")}
            cells[key][sid] = {"status":"measured","delta": {
                k:round(pair["candidate"][k]-pair["reference"][k],9)
                for k in goal["priority"]}}
    common = []
    for sid, ctx in contexts.items():
        for name, state in states.items():
            cells[name].setdefault(sid,{"status":"not-applicable" if state=="rejected" else
                                        "conflict" if state=="conflict" else "unmeasured"})
        if options and all(cells[n][sid]["status"]=="measured" for n in options):
            common.append(sid)
    gaps = [{"candidate":n,"scenario":sid} for n in options for sid in contexts
            if cells[n][sid]["status"] != "measured"]
    next_checks = sorted(gaps, key=lambda r:(
        contexts[r["scenario"]]["origin"]!="staged",
        contexts[r["scenario"]]["place"]!="Default",
        contexts[r["scenario"]]["route"]!="Default", r["candidate"]))
    return {"scope":goal.get("comparison_scope","all-observed"), "scenarios":contexts,
            "cells":cells,"common_scenarios":common,"gaps":gaps,
            "next_comparison":next_checks[0] if next_checks else None,
            "leader_in_observations":next(iter(ranking.get("ranked",[])),None),
            "complete":not gaps and all(cells[n] for n in options),
            "cross_strategy_optimality":False}


def decide(evaluated, goal):
    from .optimization import _rank, outcome
    ranking = _rank(evaluated,goal)
    status, selected = outcome(evaluated,ranking)
    comparison = matrix(evaluated,goal,ranking)
    if status == "passed" and not comparison["complete"]:
        status, selected = "incomplete", None
    if status == "conflict":
        ranking["selected"] = []
        comparison["leader_in_observations"] = None
    if status=="passed" and goal.get("policy")=="pareto-exploration":
        status,selected="review-only",None
    if not selected:
        ranking["selected"] = []
    return {"status":status,"selected":selected,"ranking":ranking,"comparison":comparison,
            "provisional_leader":None if selected else comparison["leader_in_observations"]}


def sensitivity(observations, goal):
    """Find a possible flip in discrete resource counts under fixed secondary metrics."""
    from .optimization import _rank
    axis = goal["priority"][0]
    if axis not in ("lut","ff","dsp"):
        return []
    live = [dict(row,status="measured") for row in observations if row["pairs"]]
    order = _rank(live,goal)["ranked"]
    if len(order)<2:
        return []
    leader, alternative = order[:2]
    winning = next(r for r in live if r["name"]==leader)
    own = {scenario(pair) for pair in winning["pairs"]}
    other = next(r for r in live if r["name"]==alternative)
    answers = []
    for missing in other["pairs"]:
        if scenario(missing) in own:
            continue
        pair = deepcopy(winning["pairs"][0])
        pair["reference"] = missing["reference"]
        pivot = round(pair["reference"][axis] - other["worst_gain"][axis])
        choices = []
        for assumed in range(max(0,pivot-1),pivot+2):
            pair["candidate"][axis] = assumed
            cases = [dict(r,status="measured",pairs=r["pairs"]+[pair] if r["name"]==leader else r["pairs"])
                     for r in live]
            result = _rank(cases,goal)["ranked"]
            choices.append({"assumed":assumed,"observed_policy_leader":next(iter(result),None)})
        answers.append({"candidate":leader,"metric":axis,"scenario":scenario(missing),
                        "hypothetical":True,"fixed_secondary_metrics":True,"cases":choices})
    return answers


def _needed(engine, plan, offered):
    """Probe each distinct current design exactly once. The reference is shared by all pairs."""
    from .staged import staged
    root = plan["baseline"]
    names = [root,*offered] if offered else []
    rows = {}
    price = {}
    for name in names:
        binding = plan["goal"]["bindings"].get(name)
        digest = plan["subjects"][name]["digest"]
        if not binding:
            rows[name] = {"action":"blocked","reason":"no verified implementation recipe"}
            continue
        data = staged(engine,binding["campaign"],binding["variant"],mode="plan",session="separate",
                      guarded=True,max_implementations=1,budget_seconds=600)
        if (data.get("status") != "planned" or not data.get("environment_verified")
                or data.get("rtl_sha256")!=digest or not data.get("context_id")):
            rows[name] = {"action":"blocked","reason":data.get("reason","missing current context")}
            continue
        key = (digest,data["context_id"])
        cost = data["required_implementations"]
        if key in price:
            cost = 0
            action = "shared-input"
        else:
            price[key] = cost
            action = "measure" if cost else ("reuse" if data["cache_hit"] else "report-only")
        rows[name] = dict(action=action, rtl_sha256=digest, context_id=key[1],
                          missing_stages=data.get("needs",[]), implementations=cost)
    cost = sum(price.values())
    valid = not any(r["action"]=="blocked" for r in rows.values()) and len({k[1] for k in price})<=1
    pairs = {}
    if valid:
        for name in offered:
            keys = {(rows[n]["rtl_sha256"],rows[n]["context_id"]) for n in (root,name)}
            pairs[name] = sum(price[k] for k in keys)
    return dict(designs=rows, shared_reference=root, pair_costs=pairs,
                minimum_additional_implementations=cost if valid else None,
                project_ceiling=plan["goal"]["implementation_ceiling"],
                within_project_ceiling=valid and cost<=plan["goal"]["implementation_ceiling"],
                authorized_implementations=0, historical_evidence_credited=False)


def recommend(engine, manifest="optimization.json"):
    """Compare historical coverage separately from current, environment-bound evidence."""
    from .optimization import _inputs, _existing_pairs, _staged_pair
    from .candidate import review
    from .study_review import study
    import time
    plan = _inputs(engine,manifest,0,600)
    goal = plan["goal"]
    history = study(engine,plan["matrix"]["campaign"])
    observed = review(engine,goal["matrix"])
    old, current = [], []
    for row in observed["candidates"]:
        name = row["name"]
        valid = row["status"] not in ("blocked","rejected","conflict","incomplete","review-rejections")
        proof_ok = valid and row["formal"]["status"] == "passed"
        def read(archive):
            return _staged_pair(engine,plan,name,{"left":0},time.monotonic()+120,None,
                                archive=archive) if proof_ok else []
        matched = read(False)
        prior = _existing_pairs(row,history)
        if not prior:
            prior = read(True)
        for pairs, group in ((prior,old),(matched,current)):
            group.append({"name":name, "status":"measured" if proof_ok and pairs else (
                "rejected" if row["status"]=="rejected" else "conflict" if row["status"]=="conflict" else "incomplete"),
                "pairs":pairs})
    fixed = dict(goal,comparison_scope="staged-default")
    target = decide(current,fixed)
    archived = decide(old,dict(goal,comparison_scope="all-observed"))
    next_trial = archived["comparison"]["next_comparison"]
    missing = [r["name"] for r in current if r["status"]=="incomplete"]
    if not missing:
        next_trial = None
    elif next_trial is None or next_trial["candidate"] not in missing:
        next_trial = {"candidate":missing[0]}
    needed = _needed(engine,plan,[r["name"] for r in current if r["status"]!="rejected"])
    from .experiment_budget import balance
    pool=balance(engine)
    if pool:
        needed["implementation_budget"]=pool
    action = ({"action":"check-matching-baseline-before-ooc","candidate":next_trial["candidate"],
               "minimum_pair_implementations":needed["pair_costs"].get(next_trial["candidate"]),
               "place":"Default","route":"Default","required":"matched environment, proof and explicit budget"}
              if next_trial else {"action":"review-evidence"})
    return {"status":"report-only","commands_launched":False,"signoff":False,"selected":None,
            "brief":brief(target,current,needed,goal),
            "plan_id":plan["plan_id"],"baseline":plan["baseline"],"archive":archived["comparison"],
            "current":dict(target["comparison"], requirements=needed),
            "next":action,"sensitivity":sensitivity(old,goal),
            "warning":"Historical rows are diagnostic only. No inferred row qualifies a candidate."}


def brief(verdict, rows, needed, goal):
    """Distinguish decision sufficiency from exhaustive physical coverage."""
    state = verdict["status"]
    cost = needed["minimum_additional_implementations"]
    complete = state in ("passed","no-improvement","review-only")
    if complete:
        action = "review-front" if state=="review-only" else "stop"
    elif state=="conflict" or cost is None:
        action = "resolve-evidence"
    elif (not needed["within_project_ceiling"] or
          cost>needed.get("implementation_budget",{}).get("remaining",cost)):
        action = "stop-insufficient-budget"
    else:
        action = "review-plan" if cost else "check-proof-and-reports"
    from .optimization import _accept
    failed_pairs = {r["name"]:[scenario(p) for p in r["pairs"]
                                if not _accept(p["reference"],p["candidate"],goal)]
                    for r in rows if r["status"]=="retained-baseline"}
    return dict(policy=goal.get("policy","strict-improvement"), status=state,
                failed_scenarios=failed_pairs,
                coverage_complete=verdict["comparison"]["complete"],
                decision_complete=complete, action=action,
                required_implementations=0 if complete else cost,
                candidate_states={r["name"]:r["status"] for r in rows},
                pareto=verdict["ranking"]["pareto"], execution_authorized=False)
