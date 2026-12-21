"""Implementation attempts. Keep unmeasured boundaries unknown, never split by guesswork."""
from collections import defaultdict
from datetime import datetime, timezone
from math import ceil, isfinite
import json
import re
from statistics import median

from .advisor import _break_even, _verified_lines
from .fingerprint import sha256_json

_EVENT = re.compile(r"^FPGA_FLOW_IMPL_(BEGIN|PASS|STOP)\s+mode=(incremental|clean|checkpoint)\b(.*)$")
_PHASE = re.compile(r"^(place_design|phys_opt_design|route_design): Time \(s\):.*?elapsed = (\d+):(\d+):([\d.]+)")


def _ms(value):
    return int(value) if value and re.fullmatch(r"\d{1,14}", value) else None


def _event_rows(lines):
    rows = []
    current = None
    def start(mode, values):
        row = {"mode":mode, "status":"unknown", "started_ms":_ms(values.get("unix_ms")),
               "change":values.get("change"), "part":values.get("part"),
               "reference":values.get("reference"), "scope":values.get("scope"),
               "phases":[], "congestion":None, "elapsed_seconds":None, "ended_ms":None}
        rows.append(row)
        return row

    for line in lines:
        match = _EVENT.match(line)
        if match:
            event, mode, tail = match.groups()
            values = dict(re.findall(r"\b(\w+)=([^\s]+)", tail))
            if event == "BEGIN":
                current = start(mode, values)
            elif current and current["mode"] == mode:
                current.update(status="succeeded" if event=="PASS" else "failed",
                               ended_ms=_ms(values.get("unix_ms")), reason=values.get("reason", event),
                               worst_scenario=values.get("worst_scenario"))
                a,b = current["started_ms"], current["ended_ms"]
                if a is not None and b is not None and b > a:
                    current["elapsed_seconds"] = (b-a)/1000
                current = None
            else:
                raise ValueError("Unmatched implementation boundary")
            continue
        if line.startswith("--- Incremental implementation failed; retrying from a clean"):
            if not current or current["mode"] != "incremental":
                current = start("incremental",{})
            current.update(status="failed", reason="retry")
            current = start("clean", {})
        elif not current and line.startswith(("--- Implementation uses recent compatible DCP:",
                                             "INFO: [Vivado 12-9151] Incremental flow")):
            current = start("incremental", {})
        elif not current and line.startswith("--- Implementation uses clean placement"):
            current = start("clean", {})
        elif not current and line.startswith("--- Post-route checkpoint hash also matches"):
            current = start("checkpoint", {})
        if current:
            if phase := _PHASE.match(line):
                current["phases"].append({"phase":phase[1], "seconds":
                            int(phase[2])*3600 + int(phase[3])*60 + float(phase[4])})
            if congestion := re.match(r"^Effective congestion level:\s*(\d+)", line):
                current["congestion"] = max(current["congestion"] or 0, int(congestion[1]))
    return rows


def boundaries(engine, run):
    """Only accept stamped attempts from the producer's authenticated log."""
    if not run.get("evidence"):
        return []
    path = engine.store.run_path(run["run_id"]).parent / "stdout.log"
    try:
        name = path.resolve(strict=True).relative_to(engine.profile.root).as_posix()
        digest = run["evidence"].get(name)
        if not digest or path.is_symlink():
            return []
        execution = path.with_name("execution.json")
        meta = run["evidence"].get(execution.relative_to(engine.profile.root).as_posix())
        markers = []
        if meta and not execution.is_symlink():
            markers = json.loads("".join(_verified_lines(execution, meta))).get("implementation_events", [])
        if markers:
            # Pipe receipt timestamps include buffering. Never invent elapsed time for a coalesced pair.
            received = (f'{item["text"]} unix_ms={item["unix_ms"]}' for item in markers)
            rows = _event_rows(received)
            for item in rows:
                item["timing_source"] = "runner-receipt"
        else:
            rows = _event_rows(_verified_lines(path, digest))
        start = datetime.fromisoformat(run["started_at_utc"]).astimezone(timezone.utc).timestamp()*1000
        end = datetime.fromisoformat(run["completed_at_utc"]).astimezone(timezone.utc).timestamp()*1000
        for i,row in enumerate(rows):
            row["ordinal"] = i+1
            if row["elapsed_seconds"] is not None:
                if row["started_ms"] < start-1000 or row["ended_ms"] > end+1000:
                    raise ValueError("Inconsistent attempt timestamps")
                start = row["ended_ms"] + 1000
        if rows and run["status"] == "succeeded" and rows[-1]["status"] == "unknown":
            rows[-1].update(status="succeeded", reason="producer-passed")
        return rows
    except (OSError, KeyError, TypeError, ValueError, RuntimeError):
        return []


def comparison(entries, max_attempts):
    """Compare like-for-like attempts. Advice never launches or authorizes an implementation."""
    groups = defaultdict(list)
    missing = 0
    for entry in entries:
        attempts = entry.get("attempts", [])
        if not attempts:
            missing += 1
        for row in attempts:
            cohort = {"stage":entry.get("stage"), "target":entry.get("target"),
                      "tools":entry.get("tools"), "part":row.get("part"),
                      "scope":row.get("scope"), "change":row.get("change")}
            seconds = row.get("elapsed_seconds")
            if (row["mode"] not in ("clean","incremental") or row["status"] not in ("succeeded","failed")
                    or not all(cohort.values()) or not seconds or not isfinite(seconds) or seconds <= 0
                    or (row["mode"] == "incremental" and not row.get("reference"))):
                missing += 1
                continue
            groups[sha256_json(cohort)].append(row)
    output = []
    for key, rows in groups.items():
        by_mode = defaultdict(list)
        times = defaultdict(list)
        for r in rows:
            by_mode[r["mode"]].append(r)
            times[r["mode"]+"_"+r["status"]].append(r["elapsed_seconds"])
        stats = {k: {"samples":len(v), "p50_seconds":median(v),
                     "p90_seconds":sorted(v)[ceil(.9*len(v))-1]} for k,v in times.items()}
        item = {"cohort":key, "samples":stats, "forecast":None, "reason":"second-attempt-disabled"}
        if max_attempts == 2:
            item.update(sensitivity=_break_even(by_mode), reason="insufficient-comparable-attempts")
            required = ("clean_succeeded", "incremental_succeeded", "incremental_failed")
            # Require both outcomes, and flag unreliable clean baselines.
            if all(len(times[k]) >= 5 for k in required) and not times.get("clean_failed"):
                c, s, f = (median(times[k]) for k in required)
                p = len(times["incremental_succeeded"])/len(by_mode["incremental"])
                item.update(reason="observed-frequency-and-median-sensitivity",
                            forecast={"success_fraction":p,"clean_seconds":c,
                                      "incremental_then_clean_seconds":p*s + (1-p)*(f+c)})
        output.append(item)
    return {"max_attempts":max_attempts, "excluded_or_unmeasured":missing, "cohorts":output,
            "minimum_per_outcome":5, "automatic_retry":False}
