"""Audit proof-to-implementation links and explain equal objective vectors."""
from collections import defaultdict
import json
from pathlib import Path

from .advisor import _critical_paths
from .fingerprint import _safe_relative, sha256_file, sha256_json
from .proof import files_ok
from .study import study as _execute


def _proof(root, folder, identity, variant):
    path = _safe_relative(root, folder, must_exist=True)
    data = json.loads(_safe_relative(path, "proof.json", must_exist=True).read_text())
    obj = data["identity"]
    if (data["status"] != "passed" or folder != data["path"] or
            path.name != "proof-" + sha256_json(obj) or obj["sources"] != identity["sources"][variant]
            or obj["top"] != identity["config"]["top"] or obj["adapter"] != identity["code"]["proof"]
            or obj["tools"] != {k:v for k,v in identity["tools"].items() if k != "vivado"}):
        raise ValueError("Proof identity mismatch")
    expected = {"prove", "cover", "equivalence"}
    required = {s+"/PASS" for s in expected} | {s+".log" for s in expected} | set(obj["sources"])
    required.update(("check.sby", "check.eqy", "prove/model/design_smt2.smt2"))
    steps = {s["step"]:s for s in data["steps"]}
    if (not required.issubset(data["evidence"]) or len(data["steps"]) != len(expected) or
            {s["step"] for s in data["steps"] if s["exit"] == 0} != expected or
            not files_ok(path, data["evidence"]) or not files_ok(path, obj["sources"])):
        raise ValueError("Proof evidence changed")
    for name, step in steps.items():
        log = name+".log"
        if (step["log"] != log or step["sha256"] != data["evidence"][log]
                or "DONE (PASS" not in (path/log).read_text(errors="replace")):
            raise ValueError("Invalid proof step")
    model = (path/"prove/model/design_smt2.smt2").read_text()
    count = model.count("; yosys-smt2-assert ")
    covers = (path/"cover.log").read_text(errors="replace").count("Reached cover statement")
    if not count or not covers or count != steps["prove"]["assertions"] or covers != steps["cover"]["covers"]:
        raise ValueError("Empty or inconsistent assertion or cover set")
    from .proof_outcome import classify_proof
    if classify_proof(root, data)["status"] != "passed":
        raise ValueError("Proof conclusion is not supported by its logs")
    return data["steps"]


def _primitive_profile(lines):
    """Extract the unambiguous primitive histogram. A histogram is not a netlist."""
    counts = {}
    table = False
    for line in lines:
        fields = [v.strip() for v in line.split("|")[1:-1]]
        if not table:
            table = fields == ["Ref Name", "Used", "Functional Category"]
        elif not line.strip():
            break
        elif fields:
            if len(fields) != 3 or not fields[1].isdigit() or fields[0] in counts:
                return None
            counts[fields[0]] = int(fields[1])
    return counts or None


def _audit(root, report):
    if not report.get("trials"):
        return report
    directory = _safe_relative(root, report["directory"], must_exist=True)
    identity = json.loads(_safe_relative(directory, "identity.json", must_exist=True).read_text())
    if sha256_json(identity) != report["design"]:
        raise ValueError("Campaign identity mismatch")
    config = identity["config"]
    groups, proofs = defaultdict(list), {}
    signatures = []
    for trial in report["trials"]:
        if trial["status"] not in ("passed", "rejected"):
            continue
        params = trial["params"]
        variant = params["variant"]
        work = _safe_relative(root, trial["work"], must_exist=True)
        if work.parent != directory:
            raise ValueError("Unexpected implementation directory")
        if variant not in proofs:
            proofs[variant] = _proof(root, trial["proof"], identity, variant)
        if (sha256_file(work/"gate.sv") != identity["sources"][variant]["gate.sv"]
                or sha256_file(work/"input.xdc") != identity["constraints"]):
            raise ValueError("Trial differs from verified source or constraints")
        log = (work/"vivado.log").read_text(errors="replace").splitlines()
        for k in ("place", "route"):
            if f"Command: {k}_design -directive {params[k]}" not in log:
                raise ValueError("Directive differs from recorded invocation")
        with (work/"timing.rpt").open() as stream:
            paths = _critical_paths(stream)
        for kind, p in paths.items():
            logic, route = p.get("logic_ns"), p.get("route_ns")
            if kind == "hold":
                p["review"] = "check-skew-and-min-delay-before-setup-changes"
            elif None not in (logic, route):
                p["review"] = "review-placement-and-loads" if route > logic else "review-logic-depth"
        trial["paths"] = paths
        with _safe_relative(work, "utilization.rpt", must_exist=True).open() as stream:
            histogram = _primitive_profile(stream)
        signatures.append({
            "params": params, "status": trial["status"],
            "rtl_sha256": identity["sources"][variant]["gate.sv"],
            "primitive_histogram": histogram,
            "histogram_sha256": sha256_json(histogram) if histogram else None,
            "critical_paths_sha256": sha256_json(paths) if paths else None,
        })
        if trial["status"] == "passed":
            vector = tuple(trial["metrics"][k] for k in config["objectives"])
            groups[vector].append(params)
    report["proof_steps"] = proofs
    # Keep derived data outside the archived raw trial ID so adding a new
    # analysis does not invalidate the original proof or launch implementation.
    report["similarity"] = {
        "signatures": signatures,
        "distinct": {key: len({r[key] for r in signatures if r[key] is not None})
                     for key in ("rtl_sha256", "histogram_sha256", "critical_paths_sha256")},
        "physical_equivalence_proven": False,
    }
    report["objective_groups"] = [{"metrics": dict(zip(config["objectives"], key)), "parameters": choices}
                                  for key, choices in groups.items()]
    report["distinct_objective_vectors"] = len(groups)
    return report


def _policy(report, config, patience, minimum):
    seen, variants, streak = set(), set(), 0
    first_stop = None
    accepted = 0
    for index, trial in enumerate(report.get("trials", ()), 1):
        if trial["status"] != "passed":
            streak = 0
            continue
        key = tuple(trial["metrics"][k] for k in config["objectives"])
        streak = streak + 1 if key in seen else 0
        seen.add(key)
        variants.add(trial["params"]["variant"])
        accepted += 1
        if (patience and streak >= patience and accepted >= minimum and first_stop is None
                and variants == set(config["variants"])):
            first_stop = index
    missing = sorted(set(config["variants"]) - variants)
    ready = bool(patience and streak >= patience and not missing and report["accepted"] >= minimum)
    report["early_stop"] = {"patience": patience, "min_trials": minimum, "duplicates_in_row": streak,
                            "uncovered_variants": missing, "would_stop": ready,
                            "basis": "consecutive-repeated-objective-vectors",
                            "physical_equivalence_proven": False,
                            "first_stop_after": first_stop,
                            "subsequent_historical_seconds": round(sum(
                                t.get("metrics", {}).get("seconds", 0)
                                for t in report.get("trials", ())[first_stop:]
                            ), 3) if first_stop else None}
    if ready and report["status"] == "proposed":
        report["status"] = "early-stopped"
        report.pop("trial", None)
        report.pop("candidate_id", None)
    return report


def _archive(engine, path, report):
    from .sim_history import record
    design = report["design"]
    for trial in report["trials"]:
        if trial["status"] in ("passed", "rejected"):
            record(engine, "implementation", path, "vivado", design, trial,
                   sha256_json(["implementation", design, trial["params"]]))
    for variant, steps in report.get("proof_steps", {}).items():
        record(engine, "proof", path, "sby+eqy", design,
               {"status": "passed", "params": {"variant": variant}, "steps": steps},
               sha256_json(["proof", design, variant]))


def study(engine, path, mode="show", steps=1, patience=0, min_trials=4, *, evidence_only=False):
    if evidence_only and mode!="show":
        raise ValueError("Evidence review is read-only")
    root = engine.profile.root
    try:
        if (type(steps) is not int or not 1 <= steps <= 32 or type(patience) is not int or
                not 0 <= patience <= 10000 or type(min_trials) is not int or not 2 <= min_trials <= 10000):
            raise ValueError("Use steps 1..32, patience 0..10000 and min_trials 2..10000")
        if mode in ("run", "verify"):
            from .authority import check_action
            check_action(engine, "study-"+mode, path=path, steps=steps)
        if mode == "verify":
            from .proof_outcome import classify_proof
            report = _execute(engine, path, mode, steps)
            report["conclusions"] = {k:classify_proof(root,v) for k,v in report["proofs"].items()}
            states = {r["status"] for r in report["conclusions"].values()}
            report["status"] = next((s for s in ("conflict","incomplete","failed") if s in states), "passed")
            return report
        if mode not in ("show", "run"):
            raise ValueError("Unsupported study mode")
        config = json.loads(_safe_relative(root, path, must_exist=True).read_text())
        previous = (_execute(engine, path, "show", evidence_only=True) if evidence_only
                    else _execute(engine, path, "show"))
        report = _policy(_audit(root, previous), config, patience, min_trials)
        if mode == "show":
            return report
        design = report["design"]
        launched = 0
        while True:
            _archive(engine, path, report)
            if launched >= steps or report["status"] != "proposed":
                return dict(report, commands_launched=bool(launched), new_attempts=launched)
            # Re-audit every trial before consuming the next unit of budget.
            result = _execute(engine, path, "run", 1)
            if result.get("status") == "failed":
                if "proof" in result:
                    from .proof_outcome import classify_proof
                    conclusion = classify_proof(root, result["proof"])
                    return dict(result, status=conclusion["status"], conclusion=conclusion)
                return result
            if result["design"] != design:
                raise ValueError("Study identity changed during search")
            report = _policy(_audit(root, result), config, patience, min_trials)
            if not result["new_attempts"]:
                return dict(report, commands_launched=bool(launched), new_attempts=launched)
            launched += result["new_attempts"]
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Malformed study configuration or record: {exc}") from exc
