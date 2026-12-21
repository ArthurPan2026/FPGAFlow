"""Evidence-bound optimization of registered standalone RTL variants.

The only edit this adapter emits is a local review bundle. Deployment, commits
and changes to the baseline are outside the scope of an optimization plan.
"""
from __future__ import annotations

import difflib
import json
import math
from pathlib import Path
import re
import tempfile
import time

from .candidate import _controls, _inspect, _read, review
from .comparison import decide, recommend
from .decision import proof_identity
from .decision_run import _proof
from .fingerprint import _safe_relative, sha256_file, sha256_json
from .iteration import _atomic_json, _state_dir
from .sim_contract import RAM, identities, load
from .sim_history import eligibility
from .simulation import simulate
from .study_review import study

SCHEMA = Path(__file__).with_name("schema")/"optimization-v1.schema.json"
DIRECTIONS = {k: ("minimize" if k in ("lut","ff","bram","dsp") else "maximize")
              for k in ("lut","ff","bram","dsp","wns_ns","whs_ns","wpws_ns")}


def _require(ok, text):
    if not ok:
        raise ValueError(text)


def _inputs(engine, manifest, maximum, seconds):
    from jsonschema import Draft202012Validator
    root = engine.profile.root
    goal = _read(root,manifest)
    error = next(Draft202012Validator(json.loads(SCHEMA.read_text())).iter_errors(goal), None)
    if error:
        raise ValueError(f"Goal {error.json_path}: {error.message[:150]}")
    _require(math.isfinite(goal["minimum_gain"]) and
             all(math.isfinite(v) for v in goal.get("allowed_increase",{}).values()) and
             all(math.isfinite(v) for rule in goal["limits"].values() for v in rule.values()),
             "Nonfinite optimization policy")
    _require(type(maximum) is int and 0 <= maximum <= goal["implementation_ceiling"], "Budget exceeds project ceiling")
    _require(type(seconds) is int and 1 <= seconds <= 7200, "Expected 1..7200 seconds")
    spec = _read(root,goal["matrix"])
    from .candidate import SCHEMA as matrix_schema
    err = next(Draft202012Validator(json.loads(matrix_schema.read_text())).iter_errors(spec), None)
    _require(not err and spec.get("kind")=="compare" and "campaign" in spec, "Expected a comparison campaign")
    baseline = spec["baseline"]
    names = [baseline, *spec["candidates"]]
    _require(len(names) == len(set(names)) and set(goal["bindings"])==set(names), "Bind every variant once")
    _require(goal["bindings"][baseline] is not None, "Missing baseline campaign")
    sim = spec.get("simulation","simulation.json")
    subjects, controls, ids = {}, set(), set()
    sources = {manifest, goal["matrix"], spec["campaign"], sim}
    _require(all(rule.get("min",0)<=rule.get("max",math.inf) for rule in goal["limits"].values()),
             "Contradictory resource limits")
    primary = _read(root,spec["campaign"])
    for name in names:
        cfg = load(root,name,sim)
        controls.add(_controls(cfg))
        _require(len(cfg["subject_sources"])==1, "Use one standalone DUT or a checked source-unit projection per variant")
        dut, digest = next(iter(cfg["subject_sources"].items()))
        _require(digest not in ids, "Duplicate design contents")
        ids.add(digest)
        if name == baseline:
            _require(primary["reference"] == dut, "Study baseline differs from verification baseline")
        backends = cfg["spec"]["backends"]
        _require(len(backends) >= 2 and set(goal["require_backends"]) <= set(backends), "Required backend missing")
        _require(max(RAM[k] for k in backends) <= goal["memory_mib"], "Insufficient memory reservation")
        keys = {b:identities(cfg,b,spec["seed"]) for b in backends}
        item = dict(path=dut, digest=digest, design_id=cfg["design_id"], keys=keys)
        binding = goal["bindings"][name]
        if binding:
            path, variant = binding["campaign"], binding["variant"]
            conf = _read(root,path)
            _require(conf["variants"][variant]==dut and all(
                primary[k]==conf[k] for k in ("reference","constraints","top","part","properties")),
                "Formal or implementation context differs")
            sources.update([path,conf["properties"],conf["constraints"]])
            item["proof"] = proof_identity(root, dict(proof_campaign=path,proof_variant=variant))
        subjects[name] = item
    _require(len(controls)==1, "Candidate changes the testbench or trace contract")
    from .source_unit import bind
    units=bind(root,goal,subjects)
    for unit in units.values():
        sources.update(m["path"] for m in unit["members"])
    from .proof import tools
    code = {n:sha256_file(Path(__file__).with_name(n)) for n in (
            "source_unit.py","decision.py","decision_run.py","exploration.py","advisor.py","sim_compare.py","sim_backend.py",
            "optimization.py","candidate.py","study_review.py","study.py","study.tcl","proof.py",
            "transfer.py","simulation.py","sim_history.py","sim_contract.py","staged.py","staged.tcl",
            "proof_outcome.py","comparison.py","delivery_audit.py","staged_session.py","staged_session.tcl")}
    plan = dict(schema_version=3, mode="optimization", project=engine.profile.project_id,
                manifest=manifest, project_sha256=sha256_file(engine.profile.config_path), goal=goal,
                audit_version=2, output_root=engine.profile.output_dir.relative_to(root).as_posix(),
                subjects=subjects, seed=spec["seed"], baseline=baseline, matrix=spec,
                inputs={p:sha256_file(_safe_relative(root,p,must_exist=True)) for p in sorted(sources)},
                tools=tools(("vivado",)), code=code, budget_seconds=seconds, max_implementations=maximum,
                commands_launched=False, signoff=False, status="planned")
    from .experiment_budget import policy
    plan["implementation_budget"]=policy(engine)
    if units:
        _require(all(plan["inputs"][m["path"]]==m["sha256"] for v in units.values() for m in v["members"]),
                 "Source unit changed while planning")
        plan["source_units"]=units
    return dict(plan,plan_id=sha256_json(plan)[:24])


def _metrics(m):
    return {k:m[k] for k in DIRECTIONS}


def _accept(reference, candidate, goal):
    for metrics in (reference,candidate):
        if any(type(metrics.get(k)) not in (int,float) or not math.isfinite(metrics[k]) for k in DIRECTIONS):
            return False
        if any(metrics[k]<0 for k in DIRECTIONS):
            return False
        if any(k in metrics and (type(metrics[k]) not in (int,float) or metrics[k]!=0)
               for k in ("tns_ns","ths_ns","tpws_ns")):
            return False
        if any(metrics.get(k)!=0 for k in ("setup_failing","hold_failing","pulse_failing")):
            return False
    for name,rule in goal["limits"].items():
        if not rule.get("min",-math.inf) <= candidate[name] <= rule.get("max",math.inf):
            return False
    def gain(k):
        return (reference[k]-candidate[k])*(1 if DIRECTIONS[k]=="minimize" else -1)
    allowed = goal.get("allowed_increase", {}) if goal.get("policy") in (
        "bounded-tradeoff","pareto-exploration") else {}
    if any(k not in ("lut","ff","dsp","bram") or type(v) not in (float,int)
           or not math.isfinite(v) or v < 0 for k,v in allowed.items()):
        return False
    return (all(gain(k)>=-allowed.get(k,0) for k in DIRECTIONS)
            and gain(goal["priority"][0])>=goal["minimum_gain"])


def _existing_pairs(row, history):
    impl = row["implementation"]
    if impl["status"] != "observed":
        return []
    trials = {r["work"]:r for r in history["trials"] if r["status"]=="passed"}
    pairs = []
    for p in impl["pairs"]:
        _require(p["both_passed"], "Rejected observations cannot qualify")
        a,b = trials[p["reference_work"]], trials[p["candidate_work"]]
        pairs.append(dict(origin="study", context=impl["design"], place=p["place"], route=p["route"],
                          reference=a["metrics"], candidate=b["metrics"],
                          evidence=[a["work"],b["work"]]))
    return pairs


def _staged_pair(engine, plan, name, budget, deadline, reserve, *, archive=False):
    from .staged import staged
    if archive and (reserve is not None or budget["left"]):
        raise ValueError("Archive probes must be strictly read-only")
    bindings = plan["goal"]["bindings"]
    pair = [plan["baseline"],name]
    if not all(bindings[n] for n in pair):
        return []
    def call(n, mode, allowance, secs, key=None):
        b = bindings[n]
        return staged(engine,b["campaign"],b["variant"],mode=mode,guarded=True,
                      budget_seconds=secs,max_implementations=allowance,plan_id=key,
                      **({"session":"archive"} if archive else {}))
    secs = min(3600,max(1,int(deadline-time.monotonic())))
    probes = [call(n,"plan",0 if archive else 1,secs) for n in pair]
    if any(p["status"]!="planned" for p in probes):
        return []
    if archive and any(not p["cache_hit"] for p in probes):
        return []
    if sum(p.get("required_implementations",int(not p["cache_hit"])) for p in probes)>budget["left"]:
        return []
    rows = []
    for n,probe in zip(pair,probes):
        if not probe["cache_hit"]:
            if reserve is None:
                return []
            secs = min(3600,int(deadline-time.monotonic()))
            if secs<1:
                return []
            fresh = call(n,"plan",1,secs)
            _require(fresh["status"]=="planned","Cannot plan a staged measurement")
            if fresh.get("required_implementations",1):
                reserve(n)
            outcome = call(n,"run",1,secs,fresh["plan_id"])
            if outcome["status"]!="passed":
                return []
        row = call(n,"plan",0,secs)
        if (not row.get("cache_hit") or row.get("measured_status")!="passed" or
                row.get("rtl_sha256")!=plan["subjects"][n]["digest"]):
            return []
        rows.append(row)
    a,b=rows
    _require(a["context_id"] and a["context_id"]==b["context_id"], "Different OOC contexts")
    return [dict(origin="staged",context=a["context_id"],place="Default",route="Default",
                 reference=a["metrics"],candidate=b["metrics"], environment_verified=not archive,
                 evidence=[r["evidence_id"] for r in rows])]


def _rank(evaluated, goal):
    from .transfer import rank_candidates
    rows = []
    for item in evaluated:
        pairs = item["pairs"]
        if item["status"] != "measured":
            continue
        if not pairs or not all(_accept(p["reference"],p["candidate"],goal) for p in pairs):
            item.update(status="retained-baseline",reason="gain or hard constraint")
            continue
        # Only compare changes against each variant's own matched reference.
        delta = {k: min((p["reference"][k]-p["candidate"][k]) *
                       (1 if DIRECTIONS[k]=="minimize" else -1) for p in pairs) for k in DIRECTIONS}
        item.update(status="eligible", worst_gain=delta)
        rows.append(dict(id=item["name"], status="passed", metrics=delta, cost_seconds=0))
    if not rows:
        return {"pareto":[], "selected":[], "ranked":[]}
    order = list(goal["priority"])
    if goal.get("policy")=="pareto-exploration":
        order.extend(k for k in DIRECTIONS if k not in order)
    return rank_candidates(rows,{k:"maximize" for k in order}, priority=order)

def _screen(engine, plan, name, deadline, events):
    spec=plan["matrix"]
    cfg=load(engine.profile.root, name, spec.get("simulation","simulation.json"))
    entry=plan["subjects"][name]
    for b,keys in entry["keys"].items():
        _require(identities(cfg,b,plan["seed"])==keys, "Simulation input drift")
        state=eligibility(engine, keys["run"])
        prior=state["status"]
        if prior=="conflict":
            return "conflict"
        if prior=="failed":
            verdict = _inspect(engine,cfg,plan["seed"])[0]
            return "rejected" if verdict["status"]=="failed" else verdict["status"]
        if prior == "eligible":
            continue
        if time.monotonic() >= deadline:
            return "incomplete"
        out=simulate(engine,"run",manifest=spec.get("simulation","simulation.json"),suite=name,
                     backend=b,seeds=[plan["seed"]],guarded=True,deadline=deadline,
                     memory=plan["goal"]["memory_mib"])
        events.append({"suite":name,"backend":b,"status":out["status"],
                       "commands_launched":out["commands_launched"]})
        if out["status"]!="passed":
            if out["status"] == "failed":
                verdict = _inspect(engine,cfg,plan["seed"])[0]
                return "rejected" if verdict["status"]=="failed" else verdict["status"]
            return out["status"]
    obs,_=_inspect(engine,cfg,plan["seed"])
    if obs["status"]!="passed":
        return obs["status"]
    binding=plan["goal"]["bindings"][name]
    if not binding:
        return "unbound"
    try:
        proof=_proof(engine, {"identity":entry["proof"]},
                     {"proof_campaign":binding["campaign"],"proof_variant":binding["variant"]}, deadline)
    except (ValueError, OSError) as exc:
        proof={"status":"conflict" if "changed" in str(exc).lower() else "incomplete",
               "conclusive":False,"reason":str(exc)[:240]}
    events.append({"suite":name,"proof":proof})
    if proof["status"]=="failed":
        return "rejected" if proof.get("conclusive") and proof.get("witness_sha256") else "incomplete"
    return proof["status"] if proof["status"] in ("passed","conflict") else "incomplete"


def _snapshot(path):
    _require(path.is_dir() and not path.is_symlink(), "Not a delivery directory")
    files = {}
    for f in path.rglob("*"):
        _require(not f.is_symlink(),"Symlink in delivery")
        if f.is_file():
            files[f.relative_to(path).as_posix()]=sha256_file(f)
    return files


def check_bundle(folder, receipt_sha256, level="integrity", evidence_root=None):
    """Verify all delivered bytes offline against a separately supplied receipt hash."""
    path=Path(folder)
    receipt=_safe_relative(path,"receipt.json",must_exist=True)
    _require(sha256_file(receipt)==receipt_sha256, "Delivery receipt changed")
    info=json.loads(receipt.read_text(encoding="utf-8"))
    _require(isinstance(info,dict) and isinstance(info.get("files"),dict)
             and isinstance(info.get("plan_id"),str),"Malformed delivery receipt")
    contents=_snapshot(path)
    contents.pop("receipt.json",None)
    _require(contents==info["files"] and {"plan.json","decision.json","evidence.json"}<=contents.keys(),
             "Delivery payload changed")
    decision=json.loads((path/"decision.json").read_text(encoding="utf-8"))
    _require(isinstance(decision,dict) and "selected" in decision and
             decision.get("plan_id",info["plan_id"])==info["plan_id"],"Malformed or mismatched decision")
    _require(level in ("integrity","decision","behavior"), "Unknown verification level")
    if level != "integrity":
        from .delivery_audit import audit
        return audit(path, receipt_sha256, info, decision, level, evidence_root)
    return {"status":"passed","scope":"offline-integrity","signoff":False,"commands_launched":False,
            "plan_id":info["plan_id"],"selected":decision["selected"],"files":len(contents),
            "receipt_sha256":receipt_sha256}


def _deliver(engine, directory, plan, decision, evidence):
    import shutil
    root=engine.profile.root
    base=plan["subjects"][plan["baseline"]]
    variant=decision["selected"]
    with tempfile.TemporaryDirectory(dir=directory.parent) as tmp:
        path=Path(tmp)/"bundle"
        path.mkdir()
        for filename, data in (("plan",plan),("decision",decision),("evidence",evidence)):
            _atomic_json(path/(filename+".json"),data)
        if variant:
            choice=plan["subjects"][variant]
            src=_safe_relative(root,base["path"],must_exist=True)
            other=_safe_relative(root,choice["path"],must_exist=True)
            for key, original, file in (("original",src,base),("proposed",other,choice)):
                target=path/(key+original.suffix)
                shutil.copyfile(original,target)
                _require(sha256_file(target)==file["digest"],"RTL changed during delivery")
            lines=difflib.diff_bytes(difflib.unified_diff,src.read_bytes().splitlines(True),
                  other.read_bytes().splitlines(True),("a/"+base["path"]).encode(),("b/"+base["path"]).encode())
            with (path/"proposal.patch").open("wb") as stream:
                for line in lines:
                    stream.write(line)
                    if not line.endswith(b"\n"):
                        stream.write(b"\n\\ No newline at end of file\n")
            _require(sha256_file(src)==base["digest"] and sha256_file(other)==choice["digest"],
                     "Design changed during patch generation")
        if plan.get("matrix"):
            from .delivery_audit import export_reports
            export_reports(engine,path,plan,decision,evidence)
        _atomic_json(path/"receipt.json",dict(plan_id=plan["plan_id"],files=_snapshot(path)))
        digest=sha256_file(path/"receipt.json")
        check_bundle(path,digest)
        path.rename(directory)
    return digest


def outcome(evaluated, ranking):
    states = {item["status"] for item in evaluated}
    if "conflict" in states:
        return "conflict", None
    if not states or states - {"eligible", "retained-baseline", "rejected"}:
        return "incomplete", None
    if not ranking["ranked"]:
        return "no-improvement", None
    return "passed", ranking["ranked"][0]


def _current(engine, plan, result):
    # An archive proves only what was observed then. A new request must
    # still meet eligibility, formal evidence and physical-context checks.
    if result["status"] in ("conflict","incomplete"):
        return result["status"]
    for subject in plan["subjects"].values():
        for keys in subject["keys"].values():
            if eligibility(engine,keys["run"])["status"] == "conflict":
                return "conflict"
    evidence = review(engine,plan["goal"]["matrix"])
    if evidence["baseline"]["status"] != "passed":
        return "incomplete"
    observations = {r["name"]:r for r in evidence["candidates"]}
    history = study(engine,plan["matrix"]["campaign"])
    for item in result["evaluations"]:
        name = item["name"]
        obs = observations[name]
        if item["status"]=="rejected":
            if obs["status"]!="rejected":
                return "incomplete"
            continue
        if obs["formal"]["status"] != "passed" or obs["status"] in (
                "conflict","blocked","rejected","incomplete","review-rejections"):
            return "incomplete"
        pairs = (_existing_pairs(obs,history) if not history.get("archive_only")
                 and plan["goal"].get("comparison_scope")!="staged-default" else [])
        if not pairs and item["pairs"] and item["pairs"][0]["origin"] == "staged":
            pairs = _staged_pair(engine,plan,name,{"left":0},time.monotonic()+30,None)
        if not pairs or pairs != item["pairs"]:
            return "incomplete"
    return result["status"]


def _run(engine, plan, output):
    start=time.monotonic()
    deadline=start+plan["budget_seconds"]
    spec,goal=plan["matrix"],plan["goal"]
    base=plan["baseline"]
    events=[]
    budget={"left":plan["max_implementations"],"reserved":[]}
    def reserve(name):
        _require(budget["left"]>0, "Implementation limit reached")
        budget["left"]-=1
        budget["reserved"].append(name)
        _atomic_json(output/"budget.json",budget)
    _atomic_json(output/"budget.json",budget)
    ok=_screen(engine,plan,base,deadline,events)
    _require(ok=="passed",f"Baseline unavailable: {ok}")
    history=study(engine,spec["campaign"])
    screened={}
    for name in spec["candidates"]:
        if time.monotonic()>=deadline:
            break
        screened[name]=_screen(engine,plan,name,deadline,events)
    evidence=review(engine,goal["matrix"])
    _require(evidence["baseline"]["status"]=="passed","Baseline conflict")
    evaluated=[]
    for obs in evidence["candidates"]:
        name=obs["name"]
        item={"name":name,"status":screened.get(name,"incomplete"),"pairs":[]}
        evaluated.append(item)
        if item["status"]!="passed":
            continue
        if (obs["status"] not in ("local-improvement","no-observed-gain","tradeoff","verified-no-ooc","simulation-only")
                or obs["formal"]["status"]!="passed"):
            item.update(status="blocked",reason=obs["status"])
            continue
        pairs=(_existing_pairs(obs,history) if not history.get("archive_only")
               and goal.get("comparison_scope")!="staged-default" else [])
        if not pairs and time.monotonic()<deadline:
            pairs=_staged_pair(engine,plan,name,budget,deadline,reserve)
        item.update(status="measured" if pairs else "missing-measurement",pairs=pairs)
    verdict=decide(evaluated,goal)
    _require(time.monotonic()<=deadline, "Goal deadline expired")
    _require(_inputs(engine,plan["manifest"],plan["max_implementations"],plan["budget_seconds"])==plan,
             "Plan inputs changed during execution")
    result={"scope":"standalone-ooc","plan_id":plan["plan_id"],**verdict,
            "evaluations":evaluated,"budget":budget,"events":events,
            "elapsed_seconds":round(time.monotonic()-start,4),"production_changed":False,"signoff":False,
            "commands_launched":bool(budget["reserved"]) or any(
                e.get("commands_launched") or e.get("proof",{}).get("commands_launched") for e in events),
            "remaining":["integrated implementation","project signoff","board validation"]}
    result["receipt_sha256"]=_deliver(engine,output/"bundle",plan,result,evidence)
    result["directory"]=(output/"bundle").relative_to(engine.profile.root).as_posix()
    _atomic_json(output/"result.json",result)
    return result


def optimize(engine, mode="plan", *, manifest="optimization.json", plan_id=None, max_implementations=0,
             budget_seconds=600, approval_id=None, persist=False):
    if mode=="plan":
        from .fingerprint import request_snapshot
        with request_snapshot() as snap:
            plan=_inputs(engine,manifest,max_implementations,budget_seconds)
        if persist:
            _atomic_json(_state_dir(engine)/"plans"/(plan["plan_id"]+".json"),plan)
        return plan
    _require(mode in ("run","show","verify") and re.fullmatch("[a-f0-9]{24}",plan_id or ""), "Invalid plan ID")
    output=engine.store._safe_output_path("optimization",plan_id)
    if mode in ("show","verify"):
        result=_read(output,"result.json")
        verified=check_bundle(output/"bundle",result["receipt_sha256"])
        _require(verified["plan_id"]==plan_id,"Wrong delivery")
        if mode=="verify":
            return verified
        decision=_read(output/"bundle","decision.json")
        return dict(decision, receipt_sha256=result["receipt_sha256"], directory=result["directory"],
                    original_launch=decision["commands_launched"], commands_launched=False)
    with engine._mutation_guard("optimize-"+plan_id):
        stored=_read(_state_dir(engine),"plans/"+plan_id+".json")
        _require(stored.get("mode")=="optimization" and stored.get("plan_id")==plan_id,"Wrong plan")
        plan=_inputs(engine,stored["manifest"],stored["max_implementations"],stored["budget_seconds"])
        _require(plan==stored,"Plan inputs or toolchain changed")
        if (output/"result.json").exists():
            result=optimize(engine,"show",plan_id=plan_id)
            current=_current(engine,plan,result)
            if current!=result["status"]:
                return {"status":current,"plan_id":plan_id,"selected":None,"signoff":False,
                        "commands_launched":False,"reason":"Evidence changed after delivery"}
            return dict(result,scope="revalidated-archive",reused=True)
        if output.exists():
            raise ValueError("Interrupted attempt. Review the budget journal before planning a new experiment")
        if engine.profile.iteration_policy.get("strict_mode") or engine.profile.release_policy.get("strict_mode"):
            from .approvals import consume_plan_approval
            consume_plan_approval(_state_dir(engine),plan_id,approval_id)
        output.mkdir(parents=True)
        from .authority import authorized
        with authorized(engine,plan):
            return _run(engine,plan,output)
