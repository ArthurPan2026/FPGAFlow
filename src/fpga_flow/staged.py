"""Budgeted single-clock OOC stages. No fallback beyond the reviewed interval."""
from contextlib import nullcontext
import json
import math
from pathlib import Path
import re
import time

from .fingerprint import _safe_relative, sha256_file, sha256_json
from .physical import identify
from .proof import files_ok, inputs, tools
from . import staged_session as sessions
from .study import metrics
from .study_review import _proof

STAGES = ("synth","opt","place","route","report")
TCL = Path(__file__).with_name("staged.tcl")
SCHEMA = TCL.parent / "schema" / "staged-v1.schema.json"
REPORTS = {"timing.rpt", "utilization.rpt", "routing.rpt", "checks.rpt"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _xdc(path):
    """Allow the single-clock OOC subset only. No Tcl includes or substitutions."""
    _require(path.stat().st_size <= 65536, "Oversized constraints")
    lines = [s.strip() for s in path.read_text().splitlines() if s.strip() and not s.strip().startswith("#")]
    _require(1 <= len(lines) <= 2, "Expected a single OOC clock")
    clock = re.fullmatch(r"create_clock -name [A-Za-z_]\w* -period (\d+(?:\.\d+)?) \[get_ports ([A-Za-z_]\w*)\]",
                         lines[0], re.ASCII)
    _require(clock and 0.01 <= float(clock[1]) <= 10000, "Unsupported OOC clock constraint")
    if len(lines) == 2:
        _require(re.fullmatch(r"set_property HD\.CLK_SRC BUFGCTRL_X\d+Y\d+ \[get_ports " + clock[2] + r"\]",
                              lines[1]), "Unsupported OOC clock source")


def _snapshot(engine, campaign, variant, place, route, report_paths):
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        raise ValueError("Install the simulation extra for JSON schema validation") from exc
    root = engine.profile.root
    path = _safe_relative(root,campaign,must_exist=True)
    _require(path.stat().st_size < 1024*1024, "Campaign too large")
    cfg = json.loads(path.read_text())
    error = next(Draft202012Validator(json.loads(SCHEMA.read_text())).iter_errors(cfg), None)
    if error:
        raise ValueError(f"Staged campaign {error.json_path}: {error.message[:120]}")
    _require(place in cfg["space"]["place"] and route in cfg["space"]["route"], "Directive outside campaign")
    _require(all(math.isfinite(v) for rule in cfg["limits"].values() for v in rule.values()), "Invalid limits")
    source = inputs(root, cfg, variant)
    digests = {k:sha256_file(v) for k,v in source.items()}
    constraint = _safe_relative(root,cfg["constraints"],must_exist=True)
    _xdc(constraint)
    chain = tools(("vivado","sby","eqy","yosys","yosys-smtbmc","bitwuzla"))
    proof = {"sources":digests,"top":cfg["top"],"tools":{k:v for k,v in chain.items() if k!="vivado"},
             "adapter":sha256_file(Path(__file__).with_name("proof.py"))}
    proof_key = sha256_json(proof)
    proof_dir = engine.store._safe_output_path("lab","proof-"+proof_key)
    _require(proof_dir.is_dir(), "Missing exact SBY/EQY proof; verify the variant before requesting OOC")
    _proof(root, proof_dir.relative_to(root).as_posix(),
           {"sources":{variant:digests}, "config":cfg, "tools":chain,"code":{"proof":proof["adapter"]}}, variant)
    tool = chain["vivado"]
    binary = Path(tool["path"]).resolve().parents[1]/"bin/unwrapped/lnx64.o/vivado"
    if binary.is_file():
        tool["binary"] = sha256_file(binary)
    context = {"version":1, "top":cfg["top"], "part":cfg["part"], "tool":tool,
               "xdc":sha256_file(constraint), "script":sha256_file(TCL)}
    opts = {"synth":"Default", "opt":"Default", "place":place, "route":route, "report":str(report_paths)}
    subject = {"top":cfg["top"],"rtl":digests["gate.sv"]}
    return {"campaign":sha256_file(path), "limits":cfg["limits"], "variant":variant,
            "project":engine.profile.project_id, "context":context, "options":opts,
            "design_id":sha256_json(subject), "context_id":sha256_json([context,opts]),
            "rtl_sha256":digests["gate.sv"], "proof_id":proof_key, "proof_receipt":sha256_file(proof_dir/"proof.json"),
            "source":cfg["variants"][variant], "constraints":cfg["constraints"]}


def _identity(snapshot, stage, upstream):
    old = snapshot.get("input_anchor") and STAGES.index(stage)<=2
    context = snapshot["archive_context"] if old else snapshot["context"]
    if context["version"] == 2:
        idx = STAGES.index(stage)
        boundary = "new" if not idx else ("reopened" if STAGES[idx-1] in snapshot["cuts"] else "memory")
        context = dict(context,boundary=boundary,session=snapshot["session"],
                       input_anchor=snapshot.get("input_anchor"))
        if stage=="report":
            context.update(report_mode="audit" if snapshot["audit"] else "normal")
    return dict(context, phase=stage, rtl=snapshot["rtl_sha256"],
                directive=snapshot["options"][stage], upstream=upstream)


def _payload(stage):
    return {"vivado.log"} | ({"input.xdc","gate.sv"} if stage=="synth" else set()) | (
        REPORTS if stage=="report" else {"stage.dcp"})


def _check_log(path, stage):
    text = path.read_text(errors="replace")
    matches = re.findall(r"^STAGED_PASS " + stage + r" ([0-9.]+)$",text,re.M)
    _require(len(matches)==1 and text.splitlines().count("STAGED_BEGIN "+stage)==1 and
             not re.search(r"^(ERROR|CRITICAL WARNING):", text, re.M), f"Unverified Vivado stage {stage}")
    return matches[0]


def _coverage(folder):
    rows = re.findall(r"(?m)^\s*\d+\. checking (\w+) \((\d+)\)\s*$", (folder/"checks.rpt").read_text())
    values = {k:int(n) for k,n in rows}
    required = {"no_clock","constant_clock","pulse_width_clock","unconstrained_internal_endpoints",
                "multiple_clock","generated_clocks","loops","latch_loops","partial_input_delay","partial_output_delay"}
    external = {"no_input_delay","no_output_delay"}
    _require(required | external <= values.keys() and all(values[k]==int(v) for k,v in rows),
             "Incomplete or inconsistent clock coverage")
    _require(not any(values[k] for k in required), "Missing internal timing coverage")
    return {k:values[k] for k in sorted(external)}


def _read_step(engine, identity):
    stage = identity["phase"]
    key = sha256_json(identity)
    folder = engine.store._safe_output_path("lab", "staged", stage, key)
    if not folder.exists():
        return None
    root = engine.profile.root
    path = _safe_relative(folder,"receipt.json",must_exist=True)
    rec = json.loads(path.read_text())
    data = rec["evidence"]
    modern = identity["version"]==2
    _require(rec["identity"] == identity and rec["status"]=="passed" and
             set(data) == _payload(stage)|({"phase.json"} if modern else set()) and files_ok(folder,data) and
             rec["digest"] == sha256_json({k:v for k,v in rec.items() if k!="digest"}),
             f"Invalid {stage} receipt or output")
    version = _check_log(folder/"vivado.log",stage)
    success = rec["execution"].get("phase_completed") is True if modern else rec["execution"]["exit"]==0
    _require(success and rec["execution"]["sha256"]==data["vivado.log"]
             and rec["vivado"] == version, "Inconsistent tool execution")
    if stage == "synth":
        _require(data["gate.sv"]==identity["rtl"] and data["input.xdc"]==identity["xdc"],
                 "Synthesis input mismatch")
    item = {"stage":stage, "path":folder.relative_to(root).as_posix(), "key":key,
            "receipt_sha256":sha256_file(path), "cache_hit":True, "seconds":rec["execution"]["elapsed_seconds"],
            "vivado":version}
    if modern:
        observation = json.loads((folder/"phase.json").read_text())
        _require(observation["phase"]==stage and observation["elapsed_seconds"]==item["seconds"]
                 and observation["observed"]["version"]==version
                 and version==identity["environment"]["version"]
                 and observation["observed"]["threads"]==identity["environment"]["threads"],
                 "Invalid phase observation")
        item["measurement"] = observation
    if stage == "report":
        item["metrics"] = metrics(folder)
        item["ooc_external_io"] = _coverage(folder)
    else:
        _, info = identify(root,item["path"]+"/stage.dcp",sha256=data["stage.dcp"],
                           part=identity["part"],top=identity["top"])
        _require(info["vivado"]==version, "DCP version differs from stage log")
        item["dcp_sha256"] = data["stage.dcp"]
    return item


def _scan(engine, snapshot, stop):
    chain = []
    parent = None
    for stage in STAGES[:STAGES.index(stop)+1]:
        item = _read_step(engine, _identity(snapshot,stage,parent))
        if not item:
            break
        _require(not chain or item["vivado"] == chain[0]["vivado"], "Vivado changed in DCP chain")
        if "measurement" in item and chain and "measurement" in chain[-1]:
            _require(item["measurement"]["observed"]==chain[-1]["measurement"]["observed"],
                     "Effective tool build changed")
        chain.append(item)
        parent = {k:item[k] for k in ("key","receipt_sha256","dcp_sha256") if k in item}
    return chain


def _describe(result, snap, chain):
    steps = [dict(item,cache_hit=item["stage"] not in result["launched_stages"]) for item in chain]
    result.update(steps=steps, cache_hit=len(chain)==STAGES.index(result["stop"])+1 and not result["commands_launched"])
    if chain and chain[-1]["stage"]=="report":
        measured = chain[3:] if snap.get("input_anchor") else chain
        data = dict(chain[-1]["metrics"],seconds=round(sum(s["seconds"] for s in measured),6))
        failures = [k for k in ("setup_failing","hold_failing","pulse_failing") if data[k]]
        for k,rule in snap["limits"].items():
            if not rule.get("min", -math.inf) <= data[k] <= rule.get("max",math.inf):
                failures.append(k)
        result.update(metrics=data, measured_status="rejected" if failures else "passed", violations=failures,
                      evidence_id=sha256_json([s["receipt_sha256"] for s in chain]))


def _audit(root, original, reopened):
    """Compare the full reports for one exact routed checkpoint, excluding only the producer date."""
    from hashlib import sha256
    _require(original[-2]["receipt_sha256"]==reopened[-2]["receipt_sha256"], "Different routed checkpoints")
    records = []
    for name in sorted(REPORTS):
        hashes = []
        for chain in (original,reopened):
            path = _safe_relative(root,chain[-1]["path"]+"/"+name,must_exist=True)
            raw = path.read_bytes()
            body = re.sub(rb"(?m)^\| Date +: [^\r\n]+", b"", raw, count=1)
            hashes.append(sha256(body).hexdigest())
        records.append(dict(file=name, original=hashes[0], reopened=hashes[1], identical=hashes[0]==hashes[1]))
    return {"status":"passed" if all(v["identical"] for v in records) else "failed",
            "reports":records,"normalization":"ignore-first-date-header-only",
            "routed_sha256":original[-2]["dcp_sha256"]}


def staged(engine, campaign, variant, *, mode="plan", start="synth", stop="report", place="Default",
           route="Default", report_paths=10, max_implementations=0, budget_seconds=600, plan_id=None, guarded=False,
           session="separate", split_after=None, placed_sha256=None, audit_reopen=False):
    now = time.monotonic()
    result = {"scope":"ooc", "mode":mode, "status":"blocked", "start":start, "stop":stop,
              "signoff":False, "commands_launched":False, "vivado_invocations":0,
              "implementations":0, "launched_stages":[], "steps":[], "cache_hit":False}
    result.update(session=session,sessions=[],environment_verified=False)
    try:
        _require(session in ("separate","fused","archive") and type(audit_reopen) is bool, "Invalid session")
        _require(split_after is None or (session=="fused" and isinstance(split_after,(tuple,list)) and
                    all(c in STAGES[:-1] for c in split_after)), "Invalid split_after")
        cuts = set(STAGES[:-1] if session=="separate" else split_after or [])
        _require(not audit_reopen or (session=="fused" and start==stop=="report" and
                 "route" not in cuts and max_implementations==0),"Independent report audit only")
        _require(placed_sha256 is None or (session!="archive" and start in ("route","report")
                 and re.fullmatch("[0-9a-f]{64}",placed_sha256)),"Restrict legacy input to route/report only")
        if placed_sha256:
            cuts.add("place")
        _require(session!="archive" or (mode=="plan" and not max_implementations),
                 "Legacy archives are read only")
        _require(mode in ("plan","run") and start in STAGES and stop in STAGES and
                 STAGES.index(start) <= STAGES.index(stop), "Invalid stage interval")
        _require(type(max_implementations) is int and max_implementations in (0,1)
                 and type(budget_seconds) is int and 1<=budget_seconds<=3600
                 and type(report_paths) is int and 1<=report_paths<=100, "Invalid staged budget")
        if mode == "run":
            from .authority import check_action
            check_action(engine, "staged-run")
            _require(isinstance(plan_id,str) and re.fullmatch("[0-9a-f]{64}",plan_id), "Missing plan_id")
            if not guarded:
                _require(not (engine.profile.iteration_policy.get("strict_mode") or
                              engine.profile.release_policy.get("strict_mode")), "Strict project requires reviewed execution")
        deadline = min(now+budget_seconds,getattr(engine,"_iteration_deadline",math.inf))
        lock = engine._mutation_guard("staged") if mode=="run" and not guarded else nullcontext()
        with lock:
            def current():
                snap = _snapshot(engine,campaign,variant,place,route,report_paths)
                if session!="archive":
                    legacy = snap["context"]
                    env = sessions.environment(legacy["tool"])
                    context = dict(legacy,version=2,script=sha256_file(sessions.SCRIPT),environment=env)
                    snap.update(archive_context=legacy,context=context,session=session,cuts=sorted(cuts),
                                audit=audit_reopen,input_anchor=placed_sha256,
                                context_id=sha256_json([context,snap["options"],session,sorted(cuts),
                                                        audit_reopen,placed_sha256]))
                return snap
            snap = current()
            if placed_sha256:
                anchor = _scan(engine,snap,"place")
                _require(len(anchor)==3 and anchor[-1]["dcp_sha256"]==placed_sha256,
                         "Missing or different archived placement")
                result.update(scope="archived-placement-experiment",input_anchor=placed_sha256,
                              anchor_environment_verified=False)
            if audit_reopen:
                original = _scan(engine,dict(snap,audit=False),stop)
                _require(len(original)==5 and original[-1]["measurement"]["first"]!="report",
                         "Missing original fused report for independent audit")
                result["audited_receipt"] = original[-1]["receipt_sha256"]
                cuts.add("route")
                snap = current()
            def revalidate():
                _require(current()==snap,"Design, proof or environment drifted")
            result.update({k:snap[k] for k in ("variant","design_id","context_id","rtl_sha256","proof_id")})
            chain = _scan(engine,snap,stop)
            _describe(result,snap,chain)
            missing = STAGES[len(chain):STAGES.index(stop)+1]
            cost = int(any(stage!="report" for stage in missing))
            while missing and chain and chain[-1]["stage"] not in cuts and session=="fused":
                # Recovery starts a fresh process. Never label the replay as an in-memory result.
                cuts.add(chain[-1]["stage"])
                snap = current()
                chain = _scan(engine,snap,stop)
                missing = STAGES[len(chain):STAGES.index(stop)+1]
                cost = int(any(stage!="report" for stage in missing))
                _describe(result,snap,chain)
            result["context_id"] = snap["context_id"]
            result.update(session_plan=sessions.groups(missing,cuts),effective_splits=sorted(cuts),
                          environment_verified=session!="archive",environment=snap["context"].get("environment"))
            from .experiment_budget import policy,charge
            allocation=policy(engine)
            result["implementation_budget"]=allocation
            key = sha256_json([allocation,snap,sha256_file(Path(sessions.__file__)), str(engine.profile.root), campaign, start, stop, budget_seconds,
                               max_implementations, [s["receipt_sha256"] for s in chain],
                               sha256_file(Path(__file__)),sha256_file(SCHEMA)])
            result.update(plan_id=key, needs=list(missing), required_implementations=cost)
            _require(session!="archive" or not missing, "Archived scope is incomplete")
            _require(len(chain)>=STAGES.index(start), "Missing upstream checkpoint; refusing to expand requested scope")
            _require(cost<=max_implementations, "Implementation not allowed by budget")
            if mode=="plan":
                if audit_reopen and not missing:
                    result["audit"] = _audit(engine.profile.root,original,chain)
                    _require(result["audit"]["status"]=="passed","Independent reports differ")
                result["status"]="planned"
                return result
            _require(plan_id==key, "Plan is stale or scope changed")
            if cost:
                result["implementation_balance"]=charge(engine,allocation,"staged",key)
            sessions.execute(engine,snap,missing,chain,deadline,result,revalidate)
            revalidate()
            _require(_scan(engine,snap,stop)==chain,"Final evidence changed")
            if audit_reopen:
                result["audit"] = _audit(engine.profile.root,original,chain)
                _require(result["audit"]["status"]=="passed","Independent reports differ")
            _require(time.monotonic()<=deadline, "Staged time budget exhausted")
            result["status"] = "failed" if result.get("measured_status")=="rejected" else "passed"
    except (OSError, KeyError, ValueError, TypeError, AttributeError, IndexError) as exc:
        result.update(status="failed" if result["commands_launched"] else "blocked", detail=str(exc)[:900])
    finally:
        result["elapsed_seconds"] = round(time.monotonic()-now,6)
    return result
