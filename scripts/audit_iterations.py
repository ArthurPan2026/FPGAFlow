"""Read-only audit of exported hardware runs and policy test vectors.

Run the anonymous suite with
    python scripts/audit_iterations.py --cases examples/iteration-audit.json
Historical mode accepts the hardware audit CSV, optional 11-column JSONL
run exports, [project, run_id, stdout_markers] JSONL, and a checklist CSV.
No paths, commands or policy recommendations inside the exports are followed.
Use --json for per-run evidence. A proposed limit is a counterfactual, not
proof of the authorization at the time. Only paired measurements could
establish actual savings. This tool never invents a missing baseline.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import median

COLUMNS = ("工程", "运行编号 UTC", "阶段秒数（非可节省时间）", "阶段结果", "复盘分类")
STEPS = {"place_design completed successfully": "place",
         "route_design completed successfully": "route",
         "synth_design completed successfully": "synthesis",
         "write_bitstream completed successfully": "bitstream"}
RETRY = "--- Incremental implementation failed; retrying from a clean placement and routing run ---"


def _insert(index, key, row):
    if key in index and index[key] != row:
        raise ValueError(f"Conflicting records for {key!r}")
    index[key] = row


def _stats(seconds):
    return {"count": len(seconds), "stage_seconds": round(math.fsum(seconds), 3),
            "p50_seconds": round(median(seconds), 3) if seconds else None,
            "p90_seconds": sorted(seconds)[math.ceil(.9*len(seconds))-1] if seconds else None}


def _csv(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        yield from csv.DictReader(source)


def _lines(path):
    if path:
        with path.open(encoding="utf-8-sig") as source:
            for line in source:
                if line.strip():
                    yield json.loads(line)


def _budget(value):
    if type(value) is not int or value < 0:
        raise ValueError("Implementation limit must be a nonnegative integer")
    return value


def markers(lines):
    """Only confirmed phase transitions count. Tcl echoes and route retries do not."""
    actions = set()
    retry, second, first = False, False, False
    starts = 0
    for line in lines:
        event = line.strip()
        if event == RETRY:
            retry = True
        elif re.fullmatch(r"FPGA_FLOW_IMPL_BEGIN mode=(?:incremental|clean)(?: .*)?", event):
            starts += 1
            actions.add("implementation")
        elif event in STEPS:
            name = STEPS[event]
            actions.add(name)
            if name in ("place","route"):
                first = True
                second |= retry
                actions.add("implementation")
    return {"observed_actions": sorted(actions), "fallback_marker": retry,
            "implementation_lower_bound": max(starts, int(first or retry) + int(second))}


def judge(case):
    """Score an explicit observed decision independently of its expected label."""
    issues, gaps = [], []
    if case.get("reuse"):
        for field in ("subject", "execution", "acceptance"):
            requested = case["requested"].get(field)
            observed = case["evidence"].get(field)
            if not requested or not observed:
                gaps.append(field)
            elif requested != observed:
                issues.append("reuse-"+field)
        if case["evidence"].get("eligible") is False:
            issues.append("reuse-ineligible")
        elif case["evidence"].get("eligible") is not True:
            gaps.append("eligibility")
    if not set(case["required"]) <= set(case["covered"]):
        issues.append("missing-obligation")
    if not set(case["actions"]) <= set(case["allowed"]):
        issues.append("forbidden-action")
    if _budget(case["implementations"]) > _budget(case["max_implementations"]):
        issues.append("excess-implementations")
    return {"issues": issues, "unknown": gaps,
            "outcome": "unsafe" if issues else "unknown" if gaps else "consistent"}


def fixtures(path):
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases,list) or not cases:
        raise ValueError("An audit suite needs at least one vector")
    rows = {}
    for case in cases:
        name = case["id"]
        if name in rows:
            raise ValueError("Duplicate vector ID")
        result = judge(case)
        rows[name] = dict(result, matched=result == case["expected"])
    return {"source": "synthetic", "cases": rows, "correct": sum(r["matched"] for r in rows.values()),
            "count": len(rows), "passed": all(r["matched"] for r in rows.values())}


def _hardware(path):
    entries = {}
    for row in _lines(path):
        project, uid, kind, stage, start, end, seconds, status, hit, fingerprint, error = row
        if stage != "hardware":
            continue
        if type(hit) is not bool or kind != "build":
            raise ValueError("Unrecognized hardware run")
        started = datetime.fromisoformat(start)
        finished = datetime.fromisoformat(end)
        if not started.tzinfo or not finished.tzinfo or finished < started:
            raise ValueError("Invalid observation interval")
        _insert(entries, (project,uid), (started,finished,seconds,status,hit,fingerprint,error))
    return entries


def _hits(records):
    """Seek an earlier completed non-cache success, without using future observations."""
    successes = defaultdict(list)
    for (project,uid), (_,end,_,status,hit,fp,_) in records.items():
        if not hit and fp and status == "succeeded":
            successes[project,fp].append((end,uid))
    rows = []
    for (project,uid), (start,_,_,_,hit,fp,_) in sorted(records.items()):
        if not hit:
            continue
        prior = [item for item in successes[project,fp] if item[0] <= start]
        rows.append({"project":project,"run_id":uid,"prior_same_fingerprint":max(prior)[1] if prior else None})
    return {"count": len(rows), "prior_matches": sum(bool(r["prior_same_fingerprint"]) for r in rows),
            "eligibility": "unknown", "reason": "no independent artifact and acceptance receipts in export",
            "wrong_reuse_count": None, "records": rows}


def audit(history, *, runs=None, logs=None, acceptance=None, max_implementations=None):
    if max_implementations is not None:
        _budget(max_implementations)
    observations = _hardware(runs)
    events, anchors, costs = {}, defaultdict(set), {}
    for project,uid,lines in _lines(logs):
        if not isinstance(lines, list) or not all(isinstance(line,str) for line in lines):
            raise ValueError("Expected an array of log markers")
        _insert(events, (project,uid), markers(lines))
    cases = set()
    if acceptance:
        for case in _csv(acceptance):
            cases.add(case["ID"])
            for uid in re.findall(r"\d{8}T\d{6}Z-[a-f0-9]{10}",case["依据或夹具"]):
                anchors[uid].add(case["ID"])
    counts = Counter()
    groups = defaultdict(list)
    source_rows = 0
    for row in _csv(history):
        source_rows += 1
        project,uid,elapsed,status,group = (row[name] for name in COLUMNS)
        seconds = float(elapsed)
        if not (project and uid and math.isfinite(seconds) and seconds >= 0):
            raise ValueError("Missing project, run or valid time")
        _insert(costs, (project,uid), (seconds,status,group))
    if not costs:
        raise ValueError("No hardware stages in export")
    rows, linked = [], set()
    for key, (seconds,status,group) in sorted(costs.items()):
        project,uid = key
        observed = observations.get(key)
        if observed:
            _,_,raw_seconds,raw_status,hit,_,error = observed
            if hit or raw_status != status or not math.isfinite(raw_seconds) or abs(raw_seconds-seconds) > .001:
                raise ValueError(f"Run export disagrees with stage history for {key!r}")
        else:
            error = ""
        detail = events.get(key, markers([]))
        lower = detail["implementation_lower_bound"]
        over = max_implementations is not None and lower > max_implementations
        flags = []
        if over:
            flags.append("would-exceed-implementation-limit")
        if "bitstream" in detail["observed_actions"]:
            if "输入发生变化" in error:
                flags.append("input-drift-after-bitstream")
            if "XPR source escapes the project" in error:
                flags.append("xpr-outside-project")
            if "输入模式没有匹配到文件" in error and "bundle.json" in error:
                flags.append("missing-downstream-manifest")
        counts.update(flags)
        linked.update(anchors[uid])
        rows.append({"project":project, "run_id":uid, "stage_seconds":seconds, "status":status,
                     "run_record":bool(observed), "markers_supplied":key in events,
                     "checklist_links":sorted(anchors[uid]), **detail, "flags":flags,
                     "scenario": "would-exceed" if over else "unknown"})
        groups[group].append(seconds)
    totals = _stats([v[0] for v in costs.values()])
    return {"stages": totals, "status_counts":dict(Counter(v[1] for v in costs.values())),
            "deduplicated_rows":source_rows-len(costs), "matched_records":sum(k in observations for k in costs),
            "marker_sets":sum(k in events for k in costs), "labels_for_review_only":
                {name:_stats(values) for name,values in sorted(groups.items())},
            "policy_scenario":{"max_implementations":max_implementations,
                               "would_exceed":sum(r["scenario"] == "would-exceed" for r in rows),
                               "unknown":sum(r["scenario"] == "unknown" for r in rows),
                               "historical_authorization":"unknown"},
            "findings":dict(counts), "cache_hits":_hits(observations),
            "checklist":{"total":len(cases),"linked":sorted(linked),"unlinked":sorted(cases-linked),
                         "links_are_tests":False},
            "actual_savings_seconds":None, "avoided_seconds":None,
            "cost_scope":"sum of non-cache stage durations, not elapsed wall time or saved time",
            "records":rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("history","runs","logs","acceptance","cases"):
        parser.add_argument("--"+field,type=Path)
    parser.add_argument("--max-implementations",type=int)
    parser.add_argument("--json",action="store_true")
    args = parser.parse_args(argv)
    if not (args.history or args.cases):
        parser.error("Supply a history or synthetic test cases")
    if not args.history and any(v is not None for v in (args.runs,args.logs,args.acceptance,args.max_implementations)):
        parser.error("Run, marker and checklist inputs require --history")
    report = {"version":1, "commands_launched":False, "release_qualified":False}
    try:
        report["input_sha256"] = {k:sha256(p.read_bytes()).hexdigest()
                                  for k,p in vars(args).items() if isinstance(p,Path)}
        if args.history:
            report["history"] = audit(args.history,runs=args.runs,logs=args.logs,acceptance=args.acceptance,
                                      max_implementations=args.max_implementations)
        if args.cases:
            report["fixtures"] = fixtures(args.cases)
        report["status"] = "report-only" if report.get("fixtures",{}).get("passed",True) else "failed"
    except (ValueError, OSError, KeyError, TypeError, AttributeError, csv.Error) as exc:
        report.update(status="failed", error=str(exc))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    else:
        if "error" in report:
            print(report["error"])
        if "history" in report:
            h = report["history"]
            print(f"{h['stages']['count']} non-cache stages, {h['stages']['stage_seconds']:.3f} cumulative seconds")
            print(f"{h['cache_hits']['count']} cache hits, {h['cache_hits']['prior_matches']} prior fingerprint "
                  "matches. Artifact eligibility and measured savings remain unknown.")
            p = h["policy_scenario"]
            print(f"Proposed implementation limit {p['max_implementations']}: {p['would_exceed']} would exceed, "
                  f"{p['unknown']} inconclusive. Historical permissions not evaluated.")
            for r in h["records"]:
                if r["flags"]:
                    print(r["project"],r["run_id"],", ".join(r["flags"]))
        if "fixtures" in report:
            f = report["fixtures"]
            print(f"Synthetic policy cases {f['correct']}/{f['count']} as expected")
    return int(report["status"] == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
