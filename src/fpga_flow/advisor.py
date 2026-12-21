"""Read-only measurements for planning. No probing, EDA jobs or cache writes."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from importlib import metadata
from math import ceil, isfinite
from pathlib import Path
import re
import shutil
from statistics import median


def providers():
    """Discovery only. An executable path makes no license or compatibility claim."""
    tools = ("vivado", "vitis", "xsim", "slang", "ghdl", "yosys", "sby", "eqy",
             "verilator", "iverilog", "odatix", "intime.sh", "java", "rapidwright")
    packages = {}
    for name in ("optuna", "cocotb", "edalize", "pyslang"):
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            packages[name] = None
    return {"status": "discovery-only", "commands_launched": False,
            "executables": {tool: shutil.which(tool) for tool in tools}, "packages": packages}


def timing_summary(lines):
    """Parse the Vivado design summary, never a path table or an optimizer estimate."""
    lines = iter(lines)
    for header in lines:
        if not header.lstrip().startswith("WNS(ns)") or "TPWS Total Endpoints" not in header:
            continue
        if re.findall(r"\b(\w+)\(ns\)", header) != ["WNS", "TNS", "WHS", "THS", "WPWS", "TPWS"]:
            break
        if not re.fullmatch(r"[-\s]+", next(lines, "")):
            break
        fields = next(lines, "").split()
        if len(fields) != 12:
            break
        result = {}
        for i, kind in enumerate(("setup", "hold", "pulse")):
            worst, total, failures, count = fields[i*4:i*4+4]
            worst, total = float(worst), float(total)
            failures, count = int(failures), int(count)
            if not (isfinite(worst) and isfinite(total) and 0 <= failures <= count and count > 0):
                raise ValueError("Incomplete timing coverage")
            if (total>0 or (not failures and (worst<0 or total!=0))
                    or (failures and worst>0)):
                raise ValueError("Inconsistent timing slack and failing count")
            key = ("ns", "hs", "pws")[i]
            result.update({"w"+key+"_ns": worst, "t"+key+"_ns": total,
                           kind+"_failing": failures, kind+"_endpoints": count})
        return result
    raise ValueError("Unsupported Vivado timing summary")


def _verified_lines(path, digest):
    """Authenticate the bytes that were parsed, including any unread tail."""
    h = sha256()
    with path.open("rb") as stream:
        for raw in stream:
            h.update(raw)
            yield raw.decode("utf-8", errors="replace")
    if h.hexdigest() != digest:
        raise ValueError("Report digest differs from the run record")


def _critical_paths(lines, *, segments=(), related=None, observe=None):
    # Keep the worst reported path of each kind. Summary coverage can be wider.
    worst = {}
    current = {}
    for line in lines:
        if match := re.match(r"^\s*Slack \((?:MET|VIOLATED)\)\s*:\s*([-+.\d]+)ns", line):
            current = {"slack_ns": float(match[1])}
        elif current:
            label, _, value = line.strip().partition(":")
            value = value.strip()
            if label in ("Source", "Destination", "Path Group", "Path Type"):
                current[label.lower().replace(" ", "_")] = value
            elif label == "Data Path Delay":
                if match := re.search(r"logic ([-+.\d]+)ns .*?route ([-+.\d]+)ns", value):
                    current.update(logic_ns=float(match[1]), route_ns=float(match[2]))
            elif label == "Logic Levels" and value:
                current["levels"] = int(value.split()[0])
                kind = current.get("path_type", "").partition(" ")[0].lower()
                if kind in ("setup", "hold") and all(k in current for k in ("source", "destination")):
                    if observe is not None:
                        observe(kind,current)
                    if kind not in worst or current["slack_ns"] < worst[kind]["slack_ns"]:
                        worst[kind] = current
                    if related is not None:
                        for end in ("source", "destination"):
                            for segment in segments.intersection(current[end].split("/")):
                                key = (segment, kind, end)
                                if key not in related or current["slack_ns"] < related[key]["slack_ns"]:
                                    related[key] = current
                current = {}
    return worst


def _auxiliary(name, lines):
    data = {}
    if name == "cdc.rpt":
        for line in lines:
            if line.startswith("Source Clock:"):
                break
            if match := re.match(r"^\s*(CDC-\d+)\s+(\w+)\s+(\d+)\s", line):
                data[match[1]] = {"severity": match[2], "count": int(match[3])}
    else:
        names = {"Slice LUTs", "Slice Registers", "CLB LUTs", "CLB Registers",
                 "Block RAM Tile", "DSPs", "URAM"}
        for line in lines:
            fields = [v.strip() for v in line.split("|")[1:-1]]
            if len(fields) >= 4 and fields[0].rstrip("*") in names:
                used, capacity = float(fields[1]), float(fields[-2])
                if not 0 <= used < float("inf") or not 0 < capacity < float("inf"):
                    raise ValueError("Invalid resource measurement")
                data[fields[0].rstrip("*")] = {"used": used, "available": capacity}
    if not data:
        raise ValueError("Unsupported or empty summary")
    return data


def reports(engine, record, *, auxiliary=False, path_segments=None):
    # Restrict MCP reads to registered, project-local producer outputs.
    root = engine.profile.root.resolve()
    results = []
    for name, digest in sorted(record.get("outputs", {}).items()):
        basename = Path(name).name
        if auxiliary:
            if basename not in ("cdc.rpt", "hold_util_after.rpt", "utilization.rpt"):
                continue
        elif basename not in ("timing_summary.rpt", "timing.rpt"):
            continue
        try:
            path = (root / name).resolve(strict=True)
            path.relative_to(root)
            if not path.is_file():
                raise ValueError("Not a file")
            lines = _verified_lines(path, digest)
            try:
                if auxiliary:
                    metrics = {"summary": _auxiliary(basename, lines)}
                else:
                    metrics = timing_summary(lines)
                    related = {} if path_segments else None
                    metrics["critical_paths"] = _critical_paths(lines, segments=path_segments, related=related)
                    if related is not None:
                        metrics["related_paths"] = [
                            {"segment": segment, "kind": kind, "endpoint": end, **data}
                            for (segment, kind, end), data in sorted(related.items())
                        ]
                for _ in lines:
                    pass
            finally:
                lines.close()
            results.append({"path": name, "verified": True, **metrics})
        except (OSError, ValueError, RuntimeError) as exc:
            results.append({"path": name, "verified": False, "issue": str(exc)})
    return results


def _log_details(engine, record, *, metrics=True):
    path = engine.store.run_path(record["run_id"]).parent / "stdout.log"
    unknown = {"mode": "unknown"}
    if not path.is_relative_to(engine.profile.root):
        return unknown
    digest = record.get("evidence", {}).get(path.relative_to(engine.profile.root).as_posix())
    if not digest or not path.is_file() or path.is_symlink():
        return unknown
    mode = "unknown"
    congestion = None
    phases, reuse = [], []
    try:
        path.resolve(strict=True).relative_to(engine.profile.root.resolve())
        for line in _verified_lines(path, digest):
            if line.startswith("--- Incremental implementation failed; retrying from a clean"):
                mode = "incremental_then_clean"
            elif mode == "incremental" and line.startswith("FPGA_FLOW_IMPL_BEGIN mode=clean"):
                mode = "incremental_then_clean"
            elif mode == "unknown":
                if line.startswith(("INFO: [Vivado 12-9151] Incremental flow",
                                    "FPGA_FLOW_IMPL_BEGIN mode=incremental")):
                    mode = "incremental"
                elif line.startswith(("--- Implementation uses clean placement", "FPGA_FLOW_IMPL_BEGIN mode=clean")):
                    mode = "clean"
                elif line.startswith("--- Post-route checkpoint hash also matches"):
                    mode = "checkpoint"
            if not metrics:
                continue
            if match := re.match(
                r"^(synth_design|place_design|phys_opt_design|route_design|write_bitstream|write_hw_platform):"
                r" Time \(s\):.*?elapsed = (\d+):(\d+):(\d+(?:\.\d+)?)", line
            ):
                elapsed = int(match[2])*3600 + int(match[3])*60 + float(match[4])
                phases.append({"phase": match[1], "seconds": elapsed})
            if match := re.match(r"^Effective congestion level:\s*(\d+)", line):
                congestion = max(congestion or 0, int(match[1]))
            if "Current Reuse % (of Total)" in line and "Matched % (of Total)" in line:
                reuse.append({})
            elif reuse and line.startswith("|"):
                fields = [v.strip() for v in line.split("|")[1:-1]]
                if len(fields) == 5 and fields[0] in ("Cells", "Nets", "Pins", "Ports"):
                    if re.fullmatch(r"\d+(?:\.\d+)?", fields[2]) and float(fields[2]) <= 100:
                        reuse[-1][fields[0]] = float(fields[2])
    except (OSError, ValueError, RuntimeError):
        return unknown
    return {"mode": mode, "phase_observations": phases,
            "peak_reported_congestion_level": congestion,
            "current_reuse_percent": [row for row in reuse if row]}


def summarize(records):
    """Keep failed time separate from successful latency. Neither measures waste."""
    attempts = [r for r in records if not r.get("cache_hit")]
    failures = [r for r in attempts if r.get("status") == "failed"]
    def times(rows):
        return sorted(t for r in rows if type(t := r.get("elapsed_seconds")) in (float, int)
                      and isfinite(t) and t >= 0)
    measured = times(r for r in attempts if r.get("status") == "succeeded")
    identities = defaultdict(list)
    for row in attempts:
        if row.get("fingerprint") and row.get("run_id"):
            identities[row["fingerprint"]].append(row["run_id"])
    repeated = [ids for ids in identities.values() if len(ids) > 1]
    return {"records": len(records), "cache_hits": len(records)-len(attempts),
            "attempts": len(attempts), "failed": len(failures),
            "failed_seconds": round(sum(times(failures)), 3),
            "repeated_fingerprint_groups": len(repeated),
            "repeated_attempts": sum(len(ids) - 1 for ids in repeated),
            "repeat_examples": [ids[:4] for ids in repeated[:3]],
            "observed_seconds": round(sum(times(attempts)), 3),
            "successful_samples": len(measured),
            "successful_median_seconds": round(median(measured), 3) if measured else None,
            "successful_p90_seconds": measured[ceil(len(measured)*.9)-1] if measured else None}


def _break_even(modes):
    """Sensitivity only. Never treat mixed historical runs as a success forecast."""
    def samples(mode, outcome):
        return [r["elapsed_seconds"] for r in modes.get(mode, [])
                if r.get("status") == outcome and type(r.get("elapsed_seconds")) in (float, int)
                and 0 < r["elapsed_seconds"] < float("inf")]

    clean = samples("clean", "succeeded")
    success = samples("incremental", "succeeded")
    failure = samples("incremental", "failed")
    # Mixed runs have no separate wall times for their first and second attempts.
    if not (clean and success and failure):
        return {"status": "insufficient-separate-observations"}
    c, s, f = median(clean), median(success), median(failure)
    if s >= c:
        return {"status": "no-median-speedup"}
    # p*s + (1-p)*(f+c) < c
    return {"status": "sensitivity-only", "success_fraction_must_exceed": f / (f + c - s),
            "assumption": "one clean retry after failure, using stage medians"}


def advise(engine, stage, *, target=None, limit=100, inspect_logs=False):
    plan = engine.plan(stage=stage, target=target)
    if not plan["stages"]:
        raise ValueError("No configured stages")
    rows = []
    for row in plan["stages"]:
        name = row["stage"]
        records = [r for r in engine.store.list_runs(stage=name, limit=limit)
                   if r.get("target") == (row["target"] or plan["target"])]
        info = summarize(records)
        decision = {"stage": name, "action": row["action"], "reason": row["detail"],
                    "history": info, "recent_failures": [
                        {"run_id": r["run_id"], "code": r.get("error_code"),
                         "error": str(r.get("error", ""))[:240]}
                        for r in records if r.get("status") == "failed"][:3]}
        if inspect_logs:
            modes = defaultdict(list)
            retries = []
            for r in records:
                if r.get("cache_hit"):
                    continue
                mode = _log_details(engine, r, metrics=False)["mode"]
                modes[mode].append(r)
                if mode == "incremental_then_clean":
                    retries.append(r["run_id"])
            decision.update(observed_modes={k: len(v) for k, v in modes.items()},
                            history_by_mode={k: summarize(v) for k, v in modes.items()},
                            fallback_runs=retries)
            if modes.keys() & {"incremental", "incremental_then_clean", "clean", "checkpoint"}:
                decision["implementation"] = {
                    "next_step": ("reuse" if row["action"] == "cache-hit" else
                                  "stop" if row["action"] == "blocked" else "check_checkpoint_identity"),
                    "on_checkpoint_miss": "review_clean_plan",
                    "automatic_retry": False,
                    "hypothetical_retry": _break_even(modes),
                    "reason": "History mixes revisions and does not predict timing closure",
                }
        rows.append(decision)
    return {"status": plan["status"], "commands_launched": False, "target": plan["target"],
            "scope": stage, "stages": rows, "reuse_only": [
                row["stage"] for row in rows if row["action"] == "cache-hit"]}


def review_timing(engine, run_id):
    record = engine.store.read_run_record(run_id)
    items = reports(engine, record)
    complete = bool(items) and all(r["verified"] for r in items)
    return {"status": "report-only" if complete else "failed",
            "commands_launched": False, "source_run": run_id,
            "stage_status": record.get("status"), "reports": items,
            "implementation": _log_details(engine, record),
            "auxiliary": reports(engine, record, auxiliary=True),
            "issue": None if complete else "Missing or unverifiable timing summary",
            "violations": [r["path"] for r in items if r["verified"] and
                           any(r[k] for k in ("setup_failing", "hold_failing", "pulse_failing"))]}
