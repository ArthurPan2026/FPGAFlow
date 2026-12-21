"""Normalize verified SBY/EQY results without treating a tool failure as a counterexample."""
from __future__ import annotations

from pathlib import Path
import re

from .fingerprint import _safe_relative, sha256_file


def simulation_failure(root, row):
    """A compiler error or missing finish marker is not an observed DUT failure."""
    if row.get("failure_kind") != "test" or row.get("status") != "failed":
        return {"status":"incomplete","reason":"no-test-counterexample"}
    try:
        path = _safe_relative(root, row["directory"]+"/run/run0.log", must_exist=True)
        if sha256_file(path) != row["log_sha256"]:
            return {"status":"conflict","reason":"changed-simulation-log"}
        with path.open(errors="replace") as stream:
            for line in stream:
                if re.search(r"(?i)^\s*(?:fatal:\s+.+\.(?:v|sv):\d+|.*assertion (?:failure|failed)|%error: .+\.sv:)",line):
                    return {"status":"failed", "reason":"testbench-counterexample", "detail":line.strip()[:240]}
    except (KeyError, ValueError, OSError):
        return {"status":"conflict","reason":"damaged-simulation-log"}
    return {"status":"incomplete","reason":"no-test-counterexample"}


def classify_proof(root, result):
    """An unconfirmed failure never disqualifies a competing design."""
    if (not isinstance(result,dict) or not isinstance(result.get("steps",[]),list)
            or any(not isinstance(s,dict) or not isinstance(s.get("step"),str)
                   for s in result.get("steps",[]))):
        return dict(status="conflict",conclusive=False,reason="malformed-proof-steps")
    steps = result.get("steps", [])
    step = result.get("step", steps[-1]["step"] if steps else None)
    code = next((s.get("exit") for s in steps if s.get("step") == step), None)
    name = "eqy" if step == "equivalence" else "sby"
    def outcome(state, why, **extra):
        return dict(status=state, conclusive=state in ("passed","failed"), reason=why,
                    exit_code=code, tool=name, step=step, attempts=len(steps),
                    scope="single-clock-model", **extra)

    if result.get("status") == "conflict":
        return outcome("conflict","contradictory-proof")
    if code == "timeout" or code in (-9, -15, 124, 137, 143):
        return outcome("incomplete","timeout-or-interrupted")
    if not result.get("path") or not steps:
        return outcome("incomplete","missing-observation")
    try:
        work = _safe_relative(Path(root),result["path"],must_exist=True)
        logs = {}
        for row in steps:
            f = _safe_relative(work,row["log"],must_exist=True)
            if sha256_file(f) != row["sha256"]:
                return outcome("conflict","changed-proof-log")
            logs[row["step"]] = f.read_text(errors="replace")
        log = logs[step]
        if result.get("status") == "passed":
            if (set(logs) != {"prove","cover","equivalence"} or len(steps) != 3 or
                    any(s.get("exit") != 0 or "DONE (PASS" not in logs[s["step"]] for s in steps)):
                return outcome("conflict","inconsistent-success")
            assertions = next(s.get("assertions",0) for s in steps if s["step"] == "prove")
            covers = next(s.get("covers",0) for s in steps if s["step"] == "cover")
            if (any(type(n) is not int or n<=0 for n in (assertions,covers))
                    or "Successfully proved designs equivalent" not in log):
                return outcome("incomplete","insufficient-properties-or-coverage")
            return outcome("passed","verified-steps",assertions=assertions,covers=covers)
        if step == "cover":
            return outcome("incomplete","coverage-not-demonstrated")
        if re.search(r"timeout|timed out|UNKNOWN|induction failed|unproven|inconclusive",log,re.I):
            return outcome("incomplete","solver-unresolved")
        if not code or "DONE (FAIL" not in log:
            return outcome("incomplete","tool-or-model-failure")
        # A partition that cannot be proved equivalent need not be observable.
        # Require an explicit failing base-case assertion and its named trace.
        if step == "prove" and re.search(r"basecase:.*Assert failed",log,re.I):
            for witness in result.get("witnesses",[]):
                if not re.fullmatch(r"prove/engine_\d+/trace\d*\.vcd",witness) or witness not in log:
                    continue
                wave = _safe_relative(work,witness,must_exist=True)
                with wave.open("rb") as fd:
                    head = fd.read(16384)
                if b"$var " in head and b"$scope " in head:
                    return outcome("failed","basecase-counterexample",
                                   witness=witness,witness_sha256=sha256_file(wave))
        return outcome("incomplete","counterexample-not-confirmed")
    except (KeyError,OSError,ValueError,TypeError):
        return outcome("conflict","missing-or-damaged-proof-evidence")
