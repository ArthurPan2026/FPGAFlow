"""Re-score retained timing summaries, optionally producing only missing evidence."""
from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from decimal import Decimal
import json
import math
from pathlib import Path
import re
import shutil
import tempfile
import time
import tomllib

from .advisor import timing_summary
from .fingerprint import _safe_relative, sha256_file, sha256_json
from .physical import _digest, _run, _tools, identify

SCRIPT = Path(__file__).with_name("timing_only.tcl")
_SUMMARY = "timing_summary.rpt"


def _require(ok, why):
    if not ok:
        raise ValueError(why)


def _summary(path, identity):
    """Authenticate the producer's device, post-route state, precision and scenario."""
    with path.open(encoding="utf-8", errors="replace") as source:
        head = [next(source, "") for _ in range(14)]
        h = {a.strip().lstrip("| "): b.strip() for line in head if ":" in line
             for a, b in [line.split(":", 1)]}
        device = "xc" + h["Device"].replace("-", "") + h["Speed File"].split()[0]
        _require(h["Design"] == identity["top"] and device == identity["part"], "Wrong device or design")
        _require(re.search(r"(postroute|routed)", h["Design State"], re.I), "Not a post-route report")
        _require("v." + identity["release"] + " " in h["Tool Version"] and
                 "Build " + identity["build"] + " " in h["Tool Version"] + " ", "Report tool mismatch")
        _require(h["Command"].startswith("report_timing_summary ") and "-delay_type min_max" in h["Command"],
                 "Unsupported timing coverage")
        if identity.get("archive_profile"):
            _require("/profile-scenarios/" + identity["archive_profile"] + "/" in h["Command"],
                     "Report scenario mismatch")
        elif "/profile-scenarios/" in h["Command"]:
            raise ValueError("Unexpected static scenario")
        for line in source:
            if line.lstrip().startswith("WNS(ns)"):
                rows = [line, next(source, ""), next(source, "")]
                result = timing_summary(rows)
                fields = rows[-1].split()
                precision = min(len(fields[i].partition(".")[2]) for i in (0, 1, 4, 5, 8, 9))
                for k, t, f in (("wns_ns", "tns_ns", "setup"), ("whs_ns", "ths_ns", "hold"),
                                ("wpws_ns", "tpws_ns", "pulse")):
                    _require(result[t] <= 0 and (result[f+"_failing"] > 0 or result[k] >= 0 and result[t] == 0),
                             "Inconsistent negative slack and failing count")
                return result, precision
    raise ValueError("Missing design timing summary")


def _endpoint_review(text, rule, count):
    """Report a historical project exception separately; never waive raw failures."""
    expected = set(rule["expected_endpoint_suffixes"])
    seen, clock = [], ""
    for line in text.splitlines():
        if line.strip().startswith("Clock Name:"):
            clock = line.split(":", 1)[1].strip()
        if not line.lstrip().startswith(("Min Period", "Max Period", "Low Pulse Width", "High Pulse Width", "Max Skew")):
            continue
        fields = line.rsplit(None, 8)
        _require(len(fields) == 9 and math.isfinite(float(fields[6])), "Incomplete pulse row")
        slack = float(fields[6])
        if slack >= 0:
            continue
        suffix = [s for s in expected if ("/"+fields[-1]).endswith("/"+s)]
        accepted = (clock == rule["clock"] and fields[0].strip() == rule["check_type"]
                    and fields[2] == rule["lib_pin"] and len(suffix) == 1
                    and abs(slack - rule["slack_ns"]) <= rule["slack_tolerance_ns"])
        seen.append(suffix[0] if accepted else None)
    return {"matched": bool(expected) and len(seen) == count and Counter(seen) == Counter(expected),
            "scope": "archived-global-only", "checked_rows": len(seen), "waiver_applied": False}


def _profile(settings, config, observed):
    name = config["name"]
    for k, v in config.items():
        key = {"id":"profile_id","name":"profile_name"}.get(k, k)
        value = observed[key]
        _require(value == v if isinstance(v, str) else math.isclose(float(value), v, rel_tol=1e-9),
                 f"{name} profile {key} differs from producer policy")
    controls = [settings["mmcm"], settings["selector"], settings["generated_clock_prefix"],
                settings["clock_group"], config["ref_clock"], *settings["pins"]]
    _require(len(controls) == 9 and all(re.fullmatch(r"[A-Za-z0-9_/]+", t) for t in controls),
             "Invalid MMCM selector")
    values = [settings["remove_clocks"], settings["multiplier"], config["ref_period_ns"],
              config["case_value"], config["clkout0_divide_f"],
              *(config[f"clkout{k}_divide"] for k in (1, 2, 3))]
    _require(all(type(v) in (float,int) and math.isfinite(v) and v > 0 for v in values[:3] + values[4:])
             and values[3] in (0, 1), "Invalid profile numbers")
    return [*controls[:4], *map(str, values[:2]), controls[4], *map(str, values[2:]), *controls[5:]]


def _context(engine, run_id):
    root = engine.profile.root
    row = engine.store.read_run_record(run_id)
    spec = json.loads(_safe_relative(root, "timing-scenes.json", must_exist=True).read_text())
    _require(spec["version"] == 1 and spec["project"] == engine.profile.project_id
             and spec["stage"] == row["stage"] and row["status"] == "succeeded"
             and not row.get("cache_hit"), "Select a successful producer run of this project")
    outputs = row["outputs"]
    prefix = engine.store.run_path(run_id).parent.relative_to(root).as_posix() + "/"
    def artifact(suffix, *, optional=False):
        names = [p for p in outputs if p.startswith(prefix) and p.endswith("/"+suffix)]
        if optional and not names:
            return None
        _require(len(names) == 1, f"Expected one {suffix}")
        path = _safe_relative(root, names[0])
        if optional and not path.exists():
            return None
        _require(path.is_file() and sha256_file(path) == outputs[names[0]], f"Changed or missing {suffix}")
        return path

    def trusted_input(path):
        item = _safe_relative(root, path, must_exist=True)
        _require(sha256_file(item) == row["inputs"][path], f"Changed analysis input {path}")
        return item

    state = json.loads(artifact("hardware_design_resume.json").read_text())
    _require(state["schema_version"] == 1, "Unsupported checkpoint receipt")
    dcp = state["checkpoints"]["routed"]
    policy_file = trusted_input(spec["policy"])
    policy = tomllib.loads(policy_file.read_text(encoding="utf-8"))
    release = state["vivado_version"]
    tool = row["tool_versions"]["vivado"]
    build = re.search(r"SW Build (\d+)", tool)
    _require(build and "v"+release+" " in tool, "Cannot bind Vivado build")
    identity = {"schema": 1, "kind":"timing_summary", "design": _digest(state["design_fingerprint"]),
                "project": spec["project"], "run_fingerprint": _digest(row["fingerprint"]),
                "top":spec["top"], "part":spec["part"], "dcp":_digest(dcp["sha256"]),
                "release":release, "build":build[1], "producer_tool":sha256_json(tool),
                "constraints":sha256_json({k:v for k,v in row["inputs"].items() if k.endswith(".xdc")}),
                "producer_scripts":sha256_json({k:v for k,v in row["inputs"].items() if k.endswith(".tcl")}),
                "adapter":sha256_json(spec)}
    _require(any(k.endswith(".xdc") for k in row["inputs"]), "Untracked constraints")
    trusted_input(spec["scenario_script"])
    profiles = {c["name"]:c for c in policy["profiles"]}
    _require(len(profiles) == len(policy["profiles"]) and "global" not in profiles, "Duplicate profiles")
    return spec, policy, profiles, identity, artifact, dcp


def _prepare(name, context, engine, digits):
    spec, policy, profiles, identity, artifact, _ = context
    _require(name in profiles or name == "global", f"Unknown scenario {name}")
    folder = "reports/"
    settings = []
    if name != "global":
        folder += "post-route/profile-scenarios/" + name + "/"
        config = artifact(folder + "profile_config.tsv")
        values = dict(line.split("=",1) for line in config.read_text().splitlines())
        settings = _profile(spec["static_mmcm"], profiles[name], values)
    identity = dict(identity, scenario=name, settings=settings)
    path = artifact(folder + _SUMMARY, optional=True)
    if path:
        metrics, precision = _summary(path, dict(identity, archive_profile=name if settings else None))
        if precision >= digits:
            source = dict(identity, report=sha256_file(path), origin="producer", precision=precision)
            return (name, source, metrics, path, None)
    source = dict(identity, origin="dcp-only", precision=digits, script=sha256_file(SCRIPT))
    cache = engine.store._safe_output_path("lab", "timing-only", sha256_json(source))
    if cache.exists():
        path = _safe_relative(cache, _SUMMARY, must_exist=True)
        meta = json.loads(_safe_relative(cache, "receipt.json", must_exist=True).read_text())
        _require(meta["identity"] == source and sha256_file(path) == meta["report"], "Changed DCP-only report")
        metrics, precision = _summary(path, identity)
        _require(precision >= digits, "Cached precision too low")
        return (name, dict(source, report=meta["report"]), metrics, path, None)
    return (name, source, None, None, cache)


def _generate(source, dcp, exe, cache, result):
    cache.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
        work = Path(tmp)
        snapshot = work/"input.dcp"
        shutil.copyfile(dcp,snapshot)
        _require(sha256_file(snapshot) == source["dcp"] and sha256_file(SCRIPT) == source["script"],
                 "Checkpoint or script changed before dispatch")
        args = [exe, "-mode","batch","-nojournal","-nolog","-notrace","-source",str(SCRIPT),
                "-tclargs",source["part"],source["top"],source["release"],source["build"],
                str(source["precision"]),*source["settings"]]
        result["commands_launched"] = True
        result["vivado_invocations"] += 1
        start = time.monotonic()
        path = work/_SUMMARY
        try:
            _run(work, args, "analysis.log", "FPGA_FLOW_TIMING_ONLY_PASS")
            metrics, precision = _summary(path, source)
            _require(precision >= source["precision"], f"Insufficient report precision {precision}")
            _require(sha256_file(snapshot) == source["dcp"] and sha256_file(SCRIPT) == source["script"],
                     "DCP or analysis script changed")
        except Exception:
            archive = cache.parent / ("failed-" + work.name)
            archive.mkdir()
            for item in (work/"analysis.log", path):
                if item.is_file():
                    item.rename(archive/item.name)
            result["diagnostics"] = archive.name
            raise
        out = work/"evidence"
        out.mkdir()
        path.rename(out/_SUMMARY)
        (work/"analysis.log").rename(out/"analysis.log")
        meta = {"identity":source, "report":sha256_file(out/_SUMMARY), "elapsed_seconds":time.monotonic()-start,
                "launcher":sha256_file(Path(exe)), "log":sha256_file(out/"analysis.log")}
        (out/"receipt.json").write_text(json.dumps(meta,indent=2))
        out.rename(cache)
    return dict(source, report=meta["report"]), metrics, cache/_SUMMARY


def recheck(engine, run_id, scenarios=None, *, generate=False, checkpoint=None, dcp_sha256=None,
            min_setup=0.0, min_hold=0.0, min_pulse=0.0, digits=3):
    """Historical timing only. Never infer current-source equivalence or full signoff."""
    result = {"status":"blocked", "source_run":run_id, "scope":"archived-routed-design",
              "commands_launched":False, "vivado_invocations":0, "signoff":False, "scenarios":[]}
    if generate:
        from .authority import check_action
        check_action(engine, "generate-report")
    root = engine.profile.root
    try:
        thresholds = {"wns_ns":min_setup, "whs_ns":min_hold, "wpws_ns":min_pulse}
        _require(type(digits) is int and 3 <= digits <= 6 and
                 all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in thresholds.values()),
                 "Expected nonnegative finite timing margins and 3..6 digits")
        _require(all(Decimal(str(v)).normalize().as_tuple().exponent >= -digits for v in thresholds.values()),
                 "Increase report digits to cover requested margins")
        _require(type(generate) is bool and ((generate and checkpoint and dcp_sha256)
                                             or (not generate and not checkpoint and not dcp_sha256)),
                 "Generation requires an explicit DCP path and SHA-256")
        with engine._mutation_guard("timing-recheck") if generate else nullcontext():
            context = _context(engine, run_id)
            spec, policy, profiles, identity, artifact, dcp = context
            names = ["global", *profiles] if scenarios is None else list(scenarios)
            _require(0 < len(names) <= 16 and len(names) == len(set(names)), "Expected 1..16 distinct scenarios")
            if generate:
                _require(checkpoint == dcp["path"] and dcp_sha256 == identity["dcp"], "DCP scope mismatch")
                file, info = identify(root, checkpoint, sha256=dcp_sha256, part=spec["part"], top=spec["top"])
                _require(info["vivado"] == identity["release"] and file.stat().st_size == dcp["size"],
                         "Checkpoint version or size mismatch")
            result.update(dcp_sha256=identity["dcp"], thresholds=thresholds)
            # Validate every requested scenario before launching the first process.
            pending = [_prepare(name, context, engine, digits) for name in names]
            missing = [n for n,_,_,_,c in pending if c]
            result["missing_or_low_precision"] = missing
            if missing and not generate:
                raise ValueError("No verified summary at requested precision")
            if missing:
                # The Vivado design summary still prints three digits even with -significant_digits 4.
                _require(digits <= 3, "DCP-only summary generation supports three digits; cannot certify finer margins")
                exe = _tools("vivado")["vivado"]
            checker = sha256_json([sha256_file(Path(__file__)), sha256_file(SCRIPT.with_name("advisor.py"))])
            for name, source, metrics, path, cache in pending:
                if cache:
                    source, metrics, path = _generate(source, file, exe, cache, result)
                violations = [k for k,v in thresholds.items() if metrics[k] < v]
                violations += [k for k in ("setup_failing","hold_failing","pulse_failing") if metrics[k]]
                check = {"scenario":name, "status":"failed" if violations else "passed",
                         "violations":violations, "metrics":metrics, "generated":bool(cache),
                         "source":source, "path":path.relative_to(root).as_posix(), "evidence_id":sha256_json(source)}
                if name == "global" and source["origin"] == "producer" and metrics["pulse_failing"]:
                    pulse = artifact("reports/pulse_width.rpt", optional=True)
                    if pulse and policy.get("pulse_width",{}).get("exception"):
                        check["exception_review"] = _endpoint_review(
                            pulse.read_text(), policy["pulse_width"]["exception"], metrics["pulse_failing"])
                        check["pulse_report"] = sha256_file(pulse)
                check["decision_id"] = sha256_json([source, thresholds, checker, policy, check.get("pulse_report")])
                result["scenarios"].append(check)
            result["status"] = "passed" if all(r["status"]=="passed" for r in result["scenarios"]) else "failed"
    except (OSError,ValueError,KeyError,TypeError,IndexError,AttributeError) as exc:
        result["detail"] = str(exc)
    return result
