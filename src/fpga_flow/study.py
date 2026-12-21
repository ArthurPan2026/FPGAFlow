"""Budgeted, single-clock Vivado OOC experiments gated by SBY and EQY."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import tempfile
import time

from .advisor import _auxiliary, timing_summary
from .exploration import suggest
from .fingerprint import _safe_relative, sha256_file, sha256_json
from .proof import files_ok, inputs, prove, run_step, tools

TCL = Path(__file__).with_name("study.tcl")


def metrics(work):
    status = (work / "routing.rpt").read_text()
    def count(name):
        matches = re.findall(r"# of " + name + r"\.+\s*:\s*(\d+)", status)
        if len(matches) != 1:
            raise ValueError(f"Missing route field {name}")
        return int(matches[0])
    if (not count("routable nets") or count("routable nets") != count("fully routed nets")
            or count("nets with routing errors")):
        raise ValueError("Routing incomplete")
    with (work / "timing.rpt").open() as stream:
        data = timing_summary(stream)
    with (work / "utilization.rpt").open() as stream:
        used = _auxiliary("utilization.rpt", stream)
    for metric, label in (("lut", "Slice LUTs"), ("ff", "Slice Registers"), ("bram", "Block RAM Tile"), ("dsp", "DSPs")):
        if label not in used:
            raise ValueError(f"Missing {label}")
        data[metric] = used[label]["used"]
    return data


def _measure(root, directory, config, params, proof, vivado, constraint_hash):
    work = Path(tempfile.mkdtemp(prefix="ooc-", dir=directory))
    gate = _safe_relative(root, proof["path"] + "/gate.sv", must_exist=True)
    shutil.copyfile(gate, work / "gate.sv")
    shutil.copyfile(_safe_relative(root, config["constraints"], must_exist=True), work / "input.xdc")
    if (sha256_file(work/"gate.sv") != proof["identity"]["sources"]["gate.sv"]
            or sha256_file(work/"input.xdc") != constraint_hash):
        raise ValueError("Implementation inputs changed")
    step = run_step(work, "vivado", [vivado, "-mode", "batch", "-nojournal", "-nolog",
                    "-source", str(TCL), "-tclargs", config["part"], config["top"],
                    params["place"], params["route"]], 240)
    result = {"work": work.relative_to(root).as_posix(), "execution": step, "proof": proof["path"]}
    log = (work / "vivado.log").read_text(errors="replace")
    if step["exit"] or "FPGAFLOW_MEASURED" not in log.splitlines() or re.search(r"^(ERROR|CRITICAL WARNING):", log, re.M):
        return dict(result, status="failed", detail=log[-900:])
    try:
        data = metrics(work)
    except (OSError, ValueError) as exc:
        return dict(result, status="failed", detail=str(exc))
    data["seconds"] = step["elapsed_seconds"]
    allowed = all(not data[k + "_failing"] for k in ("setup", "hold", "pulse"))
    allowed &= all(rule.get("min", float("-inf")) <= data[name] <= rule.get("max", float("inf"))
                   for name, rule in config["limits"].items())
    evidence = {name: sha256_file(work/name) for name in
                ("gate.sv", "input.xdc", "vivado.log", "timing.rpt", "utilization.rpt", "routing.rpt", "checks.rpt")}
    return dict(result, status="passed" if allowed else "rejected", metrics=data, evidence=evidence)


def _save(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
        json.dump(data, stream, allow_nan=False, indent=2)
    Path(stream.name).replace(path)


def _read_trials(root, directory, design):
    trials = []
    for path in sorted(directory.glob("attempt-*.json")):
        if path.is_symlink():
            raise ValueError("Unsafe experiment file")
        trial = json.loads(path.read_text())
        if trial["design"] != design or trial["status"] == "pending":
            raise ValueError(f"Review interrupted or inconsistent experiment {path.name} before proceeding")
        if trial["status"] in ("passed", "rejected") and "metrics" in trial:
            work = _safe_relative(root, trial["work"], must_exist=True)
            if not files_ok(work, trial["evidence"]):
                raise ValueError("Modified OOC evidence")
            measured = metrics(work)
            measured["seconds"] = trial["execution"]["elapsed_seconds"]
            if measured != trial["metrics"]:
                raise ValueError("Stored metrics differ from reports")
        trials.append(trial)
    return trials


def study(engine, path, mode="show", steps=1, *, evidence_only=False):
    if evidence_only and mode!="show":
        raise ValueError("Evidence review cannot execute trials")
    if mode not in ("show", "verify", "run") or type(steps) is not int or not 1 <= steps <= 32:
        raise ValueError("Use show, verify or run and 1..32 steps")
    if mode != "show":
        from .authority import check_action
        check_action(engine, "study-"+mode, path=path, steps=steps)
    root = engine.profile.root
    from .experiment_budget import policy,charge
    allocation=policy(engine)
    config = json.loads(_safe_relative(root, path, must_exist=True).read_text())
    if set(config) != {"reference", "variants", "properties", "constraints", "part", "top",
                      "space", "seed", "budget", "objectives", "limits"}:
        raise ValueError("Unexpected experiment configuration")
    variants = config["variants"]
    if not isinstance(variants, dict) or not 1 <= len(variants) <= 12 or not all(
            re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", k) for k in variants):
        raise ValueError("Invalid variants")
    if (not re.fullmatch(r"xc7[a-z0-9-]+", config["part"]) or set(config["space"]) != {"place", "route"}
            or any(v not in ("Default", "Explore") for choices in config["space"].values() for v in choices)):
        raise ValueError("Unsupported device or directive")
    if (set(config["objectives"]) | set(config["limits"])) - {
            "lut", "ff", "dsp", "bram", "seconds", "wns_ns", "whs_ns", "wpws_ns", "tns_ns", "ths_ns"}:
        raise ValueError("Unsupported measurement")
    out = engine.store._safe_output_path("lab")
    if mode != "show":
        out.mkdir(parents=True, exist_ok=True)
    if mode == "verify":
        proofs = {v: prove(root, out, config, v) for v in variants}
        ok = all(p["status"] == "passed" for p in proofs.values())
        return {"status": "passed" if ok else "failed", "proofs": proofs, "signoff": False}
    hashes = {v: {k: sha256_file(f) for k, f in inputs(root, config, v).items()} for v in variants}
    digest = sha256_file(_safe_relative(root, config["constraints"], must_exist=True))
    identity = {"config": config, "sources": hashes, "constraints": digest, "tcl": sha256_file(TCL),
                "tools": tools(("vivado", "sby", "eqy", "yosys", "yosys-smtbmc", "bitwuzla")),
                "code": {name: sha256_file(TCL.with_name(name + ".py"))
                         for name in ("study", "proof", "exploration", "advisor")}}
    key = sha256_json(identity)
    directory = engine.store._safe_output_path("lab", key)
    # 2.0 measurements may be inspected, never silently relaunched with a new producer.
    archived = False
    old = dict(identity, code=dict(identity["code"],
        exploration="1bb11662c3e00f94ac6aa0c2ca7256005d8a75d283f1e8a26da2146308c17c77", study="a004ed759ecc5c53058a8da7816c4938b3db39330125e4b0a49149715ae6196e"))
    old_key = sha256_json(old)
    previous = engine.store._safe_output_path("lab", old_key)
    if not directory.exists() and (previous/"identity.json").is_file():
        if mode == "run":
            raise ValueError("Read-only 2.0 observations exist. Use a distinct campaign for a new search")
        if json.loads(_safe_relative(previous,"identity.json",must_exist=True).read_text()) != old:
            raise ValueError("Archived study inputs changed")
        key, directory, archived = old_key, previous, True
    if mode == "run":
        directory.mkdir(exist_ok=True)
        _save(directory / "identity.json", identity)
    trials = _read_trials(root, directory, key)
    campaign = {k: config[k] for k in ("objectives", "limits", "budget", "seed")}
    campaign.update(design=key, space={"variant": list(variants), **config["space"]}, trials=trials)
    decision = suggest(campaign, evidence_only=evidence_only)
    launched = 0
    while mode == "run" and launched < steps and decision["status"] == "proposed":
        trial = decision["trial"]
        trial["decision_at"] = time.time_ns()
        trial["known_trials"] = len(trials)
        trial["decision_inputs"] = sha256_json([key, [(r["params"],r["status"],r.get("metrics")) for r in trials]])
        variant = trial["params"]["variant"]
        proof = prove(root, out, config, variant)
        if proof["status"] != "passed":
            return {"status": "failed", "proof": proof, "design": key, "attempts": len(trials)}
        if proof["identity"]["sources"] != hashes[variant]:
            raise ValueError("Study inputs changed since planning")
        record = directory / f"attempt-{len(trials)+1:04}.json"
        charge(engine,allocation,"study",sha256_json([key,trial["params"],len(trials)]))
        _save(record, trial)
        trial.update(_measure(root, directory, config, trial["params"], proof,
                              identity["tools"]["vivado"]["path"], digest))
        trial["observed_at"] = time.time_ns()
        _save(record, trial)
        trials.append(trial)
        launched += 1
        if trial["status"] == "failed":
            return {"status": "failed", "design": key, "trial": trial}
        decision = suggest(campaign)
    return {**decision, "archive_only": archived, "commands_launched": bool(launched), "new_attempts": launched, "signoff": False,
            "trials": [{k: v for k, v in t.items() if k not in ("design", "evidence")} for t in trials],
            "directory": directory.relative_to(root).as_posix()}
