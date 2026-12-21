"""Offline decision replay. No subprocess, Git callback, or untrusted path from a diff."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import shutil
import tempfile

from .fingerprint import _safe_relative, sha256_file, sha256_json
from .proof_outcome import classify_proof, simulation_failure
from .sim_compare import compare_runs
from .study import metrics

REPORTS = ("timing.rpt","routing.rpt","utilization.rpt","checks.rpt")
PHASES = ("synth","opt","place","route","report")


def _check(ok, reason):
    if not ok:
        raise ValueError("Decision audit: "+reason)


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _file(base, relative):
    path = _safe_relative(base,relative)
    if not path.is_file():
        raise FileNotFoundError(str(relative))
    return path


def _apply(original, patch, label):
    """Apply the generated unified diff to an independent byte copy with exact context."""
    lines = patch.splitlines(keepends=True)
    _check(lines[:2] == [b"--- a/"+label+b"\n", b"+++ b/"+label+b"\n"],"unexpected patch target")
    src = original.splitlines(keepends=True)
    out, i, n, hunks = [], 0, 2, 0
    while n < len(lines):
        match = re.fullmatch(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@\n",lines[n])
        _check(match,"invalid hunk header")
        a, before, b, after = (int(v or 1) for v in match.groups())
        start = a - int(before != 0)
        _check(i <= start <= len(src),"overlapping hunk")
        out.extend(src[i:start])
        i, n, hunks = start, n+1, hunks+1
        position = len(out)
        _check(position == b-int(after != 0),"unexpected hunk offset")
        while n < len(lines) and not lines[n].startswith(b"@@ "):
            op, text = lines[n][:1],lines[n][1:]
            _check(op in (b" ",b"-",b"+"),"invalid patch operation")
            n += 1
            if n < len(lines) and lines[n] == b"\\ No newline at end of file\n":
                text = text.removesuffix(b"\n")
                n += 1
            if op != b"+":
                _check(i < len(src) and src[i] == text,"patch context mismatch")
                i += 1
            if op != b"-":
                out.append(text)
        _check(i-start==before and len(out)-position==after,"inconsistent hunk lengths")
    _check(hunks,"empty patch")
    return b"".join(out+src[i:])


def _patch(folder, plan, selected):
    if selected is None:
        _check(not (folder/"proposal.patch").exists(),"patch for unresolved decision")
        return False
    a = plan["subjects"][plan["baseline"]]
    b = plan["subjects"][selected]
    src = _file(folder, "original"+Path(a["path"]).suffix)
    dst = _file(folder, "proposed"+Path(b["path"]).suffix)
    _check(sha256_file(src)==a["digest"] and sha256_file(dst)==b["digest"],"DUT digest differs")
    data = _apply(src.read_bytes(),_file(folder,"proposal.patch").read_bytes(),a["path"].encode())
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp)/"reviewed"
        copy.write_bytes(data)
        _check(sha256_file(copy)==b["digest"],"patch does not reconstruct candidate")
    return True


def _stages(lab, expected):
    """The archived chain ID commits to every phase receipt and its parent."""
    directory = _safe_relative(lab,"staged/report")
    for receipt in directory.glob("*/receipt.json"):
        record = _file(directory, receipt.relative_to(directory))
        chain = []
        try:
            for stage in reversed(PHASES):
                data = _json(record)
                ident = data["identity"]
                if ident.get("phase") != stage:
                    break
                chain.insert(0,(record,data))
                if stage != "synth":
                    parent = ident["upstream"]
                    record = _file(lab,Path("staged")/PHASES[PHASES.index(stage)-1]/parent["key"]/"receipt.json")
                    if sha256_file(record)!=parent["receipt_sha256"]:
                        break
            if len(chain)==5 and sha256_json([sha256_file(f) for f,_ in chain])==expected:
                return chain
        except (FileNotFoundError,KeyError,TypeError,json.JSONDecodeError):
            continue
    raise FileNotFoundError("staged receipts for "+expected)


def _observations(evidence):
    return {r["name"]:r for r in [evidence["baseline"],*evidence["candidates"]]}


def _trial(root, work):
    folder = _safe_relative(root,work)
    for path in folder.parent.glob("attempt-*.json"):
        trial = _json(_file(folder.parent,path.name))
        if trial.get("work")==work:
            return path, trial
    raise FileNotFoundError("study attempt for "+work)


def export_reports(engine, folder, plan, decision, evidence):
    """Include a bounded set of raw reports. Never copy a DCP or run an EDA tool."""
    root = engine.profile.root
    out = engine.profile.output_dir
    lab = out/"lab"
    def include(file):
        relative = file.relative_to(root)
        src = _file(root,relative)
        target = folder/"raw"/relative
        if not target.exists():
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(src,target)
    include(root/plan["matrix"].get("simulation","simulation.json"))
    if plan.get("source_units"):
        for name,unit in plan["source_units"].items():
            include(root/plan["subjects"][name]["path"])
            for m in unit["members"]:
                include(root/m["path"])
        _verify_units(folder/"raw",plan)
    for name, row in _observations(evidence).items():
        subject = plan["subjects"][name]
        if subject.get("proof") and row["status"] not in ("rejected","blocked","incomplete","conflict"):
            proof = lab/("proof-"+sha256_json(subject["proof"]))
            if (proof/"proof.json").is_file():
                for f in ("proof.json","prove.log","cover.log","equivalence.log","prove/model/design_smt2.smt2"):
                    include(proof/f)
        for state in row["evidence"].values():
            uid = state.get("pass_id") or state.get("failed_id")
            if uid:
                directory = out/"simulation-v1/runs"/uid
                for f in ("result.json","run/run0.log"):
                    if (directory/f).is_file():
                        include(directory/f)
    for item in decision["evaluations"]:
        for pair in item["pairs"]:
            for key in pair["evidence"]:
                if pair["origin"]=="staged":
                    chain = _stages(lab,key)
                    for receipt,record in chain:
                        include(receipt)
                        if record["identity"]["version"] == 2:
                            include(receipt.parent/"phase.json")
                    work = chain[-1][0].parent
                else:
                    trial,_ = _trial(root,key)
                    include(trial)
                    include(trial.parent/"identity.json")
                    work = root/key
                for f in REPORTS:
                    include(work/f)


def _proof(root, out, subject):
    key = sha256_json(subject["proof"])
    directory = out/"lab"/("proof-"+key)
    data = _json(_file(root,directory/"proof.json"))
    _check(data["identity"] == subject["proof"] and data["identity"]["sources"]["gate.sv"]==subject["digest"]
           and data["path"] == directory.as_posix(), "proof identity differs")
    for relative in ("prove.log","cover.log","equivalence.log","prove/model/design_smt2.smt2"):
        f = _file(root,directory/relative)
        _check(sha256_file(f)==data["evidence"][relative], "proof output changed")
    state = classify_proof(root,data)
    _check(state["status"]=="passed", "proof did not qualify")
    count = _file(root,directory/"prove/model/design_smt2.smt2").read_text().count("; yosys-smt2-assert ")
    covers = _file(root,directory/"cover.log").read_text().count("Reached cover statement")
    _check(count==state["assertions"] and covers==state["covers"],"assertion or coverage count changed")


def _runs(root, out, name, row, plan, suite):
    subject = plan["subjects"][name]
    _check(subject["design_id"]==row["design_id"] and set(row["evidence"])==set(subject["keys"]),
           "wrong DUT or backend set")
    runs, failures = {}, []
    for backend, state in row["evidence"].items():
        uid = state.get("pass_id") or state.get("failed_id")
        if not uid:
            continue
        folder = out/"simulation-v1/runs"/uid
        run = _json(_file(root,folder/"result.json"))
        _check(run["id"]==uid and run["suite"]==name and run["directory"]==folder.as_posix()
               and run["backend"]==backend and run["seed"]==plan["seed"]
               and run["keys"]==subject["keys"][backend] and run["design_id"]==subject["design_id"]
               and run["contract"]==sha256_json(suite),"mismatched simulation observation")
        if run["status"]=="failed":
            failures.append(simulation_failure(root,run)["status"])
        else:
            _check(run["status"]=="passed" and state["status"]=="eligible","unqualified observation")
            runs[backend]=run
    if "failed" in failures:
        return "rejected", runs
    _check(set(suite["backends"])==set(runs),"incomplete observations")
    _check(all(p["status"]=="passed" for p in compare_runs(root,list(runs.values()),suite["trace"])),
           "backend mismatch")
    return "passed", runs


def _measurement(root, lab, subject, key, pair):
    if pair["origin"]=="study":
        path,trial = _trial(root,key)
        directory = _safe_relative(root,key)
        identity = _json(_file(directory.parent,"identity.json"))
        _check(sha256_json(identity)==trial["design"]==pair["context"] and trial["status"]=="passed"
               and trial["evidence"]["gate.sv"]==subject["digest"]
               and identity["sources"][trial["params"]["variant"]]["gate.sv"]==subject["digest"]
               and all(trial["params"][k]==pair[k] for k in ("place","route")), "different study or trial")
        seconds = trial["execution"]["elapsed_seconds"]
        expected = trial["evidence"]
    elif pair["origin"]=="staged":
        chain = _stages(lab,key)
        directory = chain[-1][0].parent
        expected = chain[-1][1]["evidence"]
        options = {}
        cuts=[]
        for (receipt, record),stage in zip(chain,PHASES):
            ident = record["identity"]
            _check(record["status"]=="passed" and ident["rtl"]==subject["digest"]
                   and record.get("proof_id")==sha256_json(subject["proof"]), "wrong staged DUT or proof")
            _check(record["digest"]==sha256_json({k:v for k,v in record.items() if k!="digest"}),
                   "changed stage receipt")
            if ident["version"] == 2:
                phase = _file(receipt.parent, "phase.json")
                _check(record["execution"]["phase_completed"] is True and
                       sha256_file(phase)==record["evidence"]["phase.json"] and
                       _json(phase)["observed"]["version"]==ident["environment"]["version"],
                       "phase observation differs")
                if ident["boundary"]=="reopened":
                    cuts.append(PHASES[PHASES.index(stage)-1])
            options[stage]=ident["directive"]
        _check(all(options[k]==pair[k] for k in ("place","route")), "mismatched staged directives")
        context = {k:v for k,v in ident.items() if k not in (
            "phase","rtl","directive","upstream","boundary","session","input_anchor","report_mode")}
        key_data = [context,options]
        if ident["version"] == 2:
            _check(not ident["input_anchor"] and ident["report_mode"]=="normal","audit-only physical observation")
            key_data.extend([ident["session"],sorted(cuts),False,None])
        _check(sha256_json(key_data)==pair["context"], "mismatched staged context")
        seconds = round(sum(record["execution"]["elapsed_seconds"] for _,record in chain),6)
    else:
        raise ValueError("Unknown measurement type")
    for f in REPORTS:
        _check(sha256_file(_file(directory,f))==expected[f],"changed implementation report")
    return dict(metrics(directory),seconds=seconds)


def _verify_units(root,plan):
    from .source_unit import bind
    records=bind(root,plan["goal"],plan["subjects"])
    _check(records==plan.get("source_units",{}),"source unit binding differs")
    for record in records.values():
        for m in record["members"]:
            _check(plan["inputs"][m["path"]]==m["sha256"],"source unit member differs")


def _replay(root, plan, decision, evidence):
    _verify_units(root,plan)
    from .optimization import _rank, outcome
    from .comparison import decide
    out = Path(plan.get("output_root","build/fpga-flow"))
    # Resolve archived stage receipts strictly under the selected evidence tree.
    # Never use a same-named lab in the caller's current working directory.
    lab = _safe_relative(root, out/"lab")
    if not lab.is_dir():
        raise FileNotFoundError("missing lab in the evidence tree")
    sim_file = plan["matrix"].get("simulation","simulation.json")
    sim = _file(root,sim_file)
    _check(sha256_file(sim)==plan["inputs"][sim_file],"changed simulation manifest")
    suites = _json(sim)["suites"]
    by_name = _observations(evidence)
    base = plan["baseline"]
    _proof(root,out,plan["subjects"][base])
    state, baseline = _runs(root,out,base,by_name[base],plan,suites[base])
    _check(state=="passed","baseline failed")
    evaluated = []
    for item in decision["evaluations"]:
        name = item["name"]
        spec = suites[name]
        state, observed = _runs(root,out,name,by_name[name],plan,spec)
        measured = []
        if state != "rejected":
            _proof(root,out,plan["subjects"][name])
            for k, row in observed.items():
                matched = compare_runs(root,[baseline[k],row],spec["trace"])[0]
                _check(matched["status"]=="passed","cross-design divergence")
            for pair in item["pairs"]:
                actual = deepcopy(pair)
                _check(len(pair["evidence"])==2,"missing measurement")
                for role,variant,key in zip(("reference","candidate"), (base,name), pair["evidence"]):
                    m = _measurement(root,lab,plan["subjects"][variant],key,pair)
                    _check(m==pair[role],"measured metrics differ")
                    actual[role]=m
                measured.append(actual)
            state = "measured" if measured else "missing-measurement"
        evaluated.append({"name":name,"status":state,"pairs":measured})
    _check(plan.get("audit_version") in (None,1,2),"unknown decision policy")
    if plan.get("audit_version")!=2:
        _check(not {"policy","allowed_increase"}.intersection(plan["goal"]),"policy requires audit format 2")
    if plan.get("audit_version") in (1,2):
        replay = decide(evaluated,plan["goal"])
    else:
        ranking = _rank(evaluated,plan["goal"])
        state, winner = outcome(evaluated,ranking)
        replay = {"status":state,"selected":winner,"ranking":ranking}
    _check(all(decision[k]==replay[k] for k in replay),"recomputed decision differs")
    _check([r["status"] for r in evaluated]==[r["status"] for r in decision["evaluations"]],
           "recomputed candidate status differs")
    return replay


def audit(folder, receipt, info, decision, level, evidence_root):
    """Independently verify the archived conclusion. Replay requires explicit compute authorization."""
    try:
        plan = _json(_file(folder,"plan.json"))
        evidence = _json(_file(folder,"evidence.json"))
        pid = plan["plan_id"]
        _check(pid==decision["plan_id"]==info["plan_id"]
               and pid==sha256_json({k:v for k,v in plan.items() if k!="plan_id"})[:24],"plan identity")
        _check(set(plan["subjects"])==set(_observations(evidence)) and
               [i["name"] for i in decision["evaluations"]]==plan["matrix"]["candidates"],
               "missing or unexpected candidate")
        result = {"status":"incomplete","scope":"offline-"+level,"integrity":"passed",
                  "commands_launched":False,"receipt_sha256":receipt,"plan_id":pid,"signoff":False,
                  "patch_reconstructed":_patch(folder,plan,decision["selected"]),
                  "historical_only":True,"selected":None,"archived_selected":decision["selected"],
                  "policy":("scenario-v2" if plan.get("audit_version")==2 else
                            "v2.1" if plan.get("audit_version")==1 else "v2.0")}
        root = Path(evidence_root).resolve(strict=True) if evidence_root else folder/"raw"
        if not root.is_dir():
            return dict(result,missing=["simulation observations","formal proofs","implementation reports"])
        replay = _replay(root,plan,decision,evidence)
        result.update(decision_verified=True, archived_ranking=replay["ranking"]["ranked"],
                      archived_pareto=replay["ranking"]["pareto"])
        if level=="behavior":
            return dict(result,missing=["fresh simulation, proof and implementation replay under a reviewed plan"])
        return dict(result,status="passed")
    except FileNotFoundError as exc:
        if "result" not in locals():
            raise ValueError("Missing required decision files") from exc
        return dict(result,missing=[str(exc)])
    except (KeyError,TypeError,IndexError,AttributeError) as exc:
        raise ValueError(f"Malformed optimization decision: {exc}") from exc
