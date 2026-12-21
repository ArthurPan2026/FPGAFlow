"""Deterministic synthetic counterexamples for the IP design knowledge base.

This exercises small Python models and declaration checks. It does not run a
solver, RTL, a serial decoder, a netlist reader, or hardware. It never produces
product acceptance evidence.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .ip_review import review
from .knowledge import query


def _check_declaration(fragment: str) -> dict:
    # Keep synthetic data outside any checkout and run the actual preflight.
    with TemporaryDirectory(prefix="fpga-flow-replay-") as tmp:
        root = Path(tmp)
        contract = """
[[clocks]]
name = "clk"
frequency_hz = 100000000
constraint = "external"
[[resets]]
name = "rst"
clock = "clk"
active = "high"
release = "sync"
[[requirements]]
id = "model"
tests = ["check"]
"""
        (root / "model.toml").write_bytes((contract + fragment).encode())
        result = review(root, {
            "ip": {"contracts": {"model": "model.toml"}},
            "workflow": {"stages": {"check": {"kind": "test"}}},
        })
        return {"status": result["status"],
                "errors": [f["code"] for f in result["findings"] if f["severity"] == "error"]}


def _decision(ok: bool, **evidence):
    return ("accept" if ok else "reject"), evidence


def _reset(*, pin, invert):
    if pin is None:
        return "not_applicable", {"reason": "No constant on the auxiliary reset input"}
    level = pin ^ invert
    check = _check_declaration(f"""
[[resets]]
name = "aux_reset"
clock = "clk"
active = "low"
release = "sync"
tied_level = {level}
""")
    return _decision(level == 1, effective_level=level, declaration=check)


def _frame(*, policy, binding):
    if policy != "preserve":
        return "not_applicable", {"reason": "The contract cancels the old frame at reconfiguration"}
    # SOF enters a stalled queue under width 4. Width 6 is then committed.
    # The last transfer is a real truncation which must still be reported.
    queue = [[4, 4], [6, 6], [6, 5]]
    errors = [received != (tag if binding == "enqueue" else 6) for tag, received in queue]
    return _decision(errors == [False, False, True], queued_tag_and_length=queue,
                     frame_errors=errors)


def _samples(*, retire, allow_loss):
    if allow_loss:
        return "not_applicable", {"reason": "Explicitly lossy queue uses a different conservation rule"}
    # IDs 0 and 1 are snapshotted, and ID 2 arrives on the same edge.
    queue = [0, 1]
    snapshot = queue.copy()
    queue.append(2)
    remaining = queue[len(snapshot):] if retire == "committed_only" else []
    check = _check_declaration(f"""
[[transactions]]
name = "queue_batch"
accepted_on = "input_transfer"
completed_on = "batch_commit"
reset_behavior = "cancel"
accept_during_retire = true
retire_scope = "{retire}"
loss_allowed = false
""")
    return _decision(snapshot + remaining == queue, accepted=queue, committed=snapshot,
                     pending=remaining, declaration=check)


def _control(*, minimum, idle, guard):
    if minimum is None:
        return "not_applicable", {"reason": "No minimum separation in this interface contract"}
    # Count eligible cycles between two externally visible transaction boundaries.
    trace = "E" + "I" * idle + "G" * guard + "S"
    separation = trace.index("S") - trace.index("E") - 1
    return _decision(separation >= minimum, trace=trace, separation=separation, minimum=minimum)


def _formal(*, symbolic, requires_write):
    if not requires_write:
        return "not_applicable", {"reason": "No write operation in a read-only design"}
    # A folded symbolic enable can make the broken model pass vacuously.
    inputs = [0, 1] if symbolic else [0]
    witness = [enable for enable in inputs if enable]
    # A one-bit register starts at zero. A mutant ignores every write.
    def counterexamples(ignore_write):
        failed = []
        for enable in inputs:
            for data in (0, 1):
                value = data if enable and not ignore_write else 0
                if enable and value != data:
                    failed.append(dict(enable=enable, data=data, readback=value))
        return failed
    clean = counterexamples(False)
    violations = counterexamples(True)
    return _decision(bool(witness and violations and not clean), enumerated_inputs=inputs,
                     write_witness=witness, original_counterexamples=clean, mutant_counterexamples=violations)


def _counter(*, bits, full_delta):
    if full_delta is None:
        return "not_applicable", {"reason": "No modular event counter in this design"}
    delta = full_delta % (1 << bits)
    check = _check_declaration(f"""
[[counters]]
name = "cycles_missing"
width_bits = {bits}
max_rate_hz = {full_delta}
window_seconds = 1
""")
    return _decision(delta == full_delta, reported_delta=delta, declaration=check)


def _experiment(*, expected_primitive, candidate):
    if expected_primitive is None:
        return "not_applicable", {"reason": "No primitive-specific A/B hypothesis"}
    baseline = {"target_net": "baseline_cell"}
    return _decision(candidate.get("target_net") == expected_primitive != baseline["target_net"],
                     baseline=baseline, tested_net="target_net", found=candidate.get("target_net"))


def _artifact(*, planned, loaded):
    if planned is None:
        return "not_applicable", {"reason": "Documentation-only comparison without a deployment claim"}
    expected = sha256(planned.encode()).hexdigest()
    actual = sha256(loaded.encode()).hexdigest()
    return _decision(actual == expected, planned_sha256=expected, observed_sha256=actual)


def _clock_selection(*, expected, stages):
    if expected is None:
        return "not_applicable", {"reason": "Fixed clock source"}
    selected = [roots[pin ^ inverted] for roots, pin, inverted in stages]
    return _decision(len(selected) == 2 and all(pair == expected for pair in selected),
                     selected=selected)


def _crossings(*, required, observed):
    if required is None:
        return "not_applicable", {"reason": "Single clock domain"}
    return _decision(sorted(required) == sorted(observed), observed=observed)


def _nested_tool(*, expected_child, actual_child):
    if expected_child is None:
        return "not_applicable", {"reason": "No nested invocation"}
    return _decision(expected_child == actual_child, resolved=actual_child)


_ROOTS = [["primary", 10], ["alternate", 10]]
_READ = ["fast", "slow", "read_ptr", "read_meta", 2, "max_delay"]
_WRITE = ["slow", "fast", "write_ptr", "write_meta", 2, "max_delay"]


# The expected declaration code also guards against unrelated parse errors
# being mistaken for successful defect detection.
_CASES = (
    ("CLOCK-002", "Post-synthesis and routed clock selection", _clock_selection, None,
     dict(expected=_ROOTS[0], stages=[[_ROOTS, 1, 1], [_ROOTS, 0, 0]]),
     dict(expected=_ROOTS[0], stages=[[_ROOTS, 1, 1], [_ROOTS, 1, 0]]),
     dict(expected=None, stages=[])),
    ("CDC-004", "Directional pointer coverage", _crossings, None,
     dict(required=[_READ, _WRITE], observed=[_WRITE, _READ]),
     dict(required=[_READ, _WRITE], observed=[_READ, _READ]),
     dict(required=None, observed=[])),
    ("BUILD-010", "Nested tool and module identity", _nested_tool, None,
     dict(expected_child=["isolated", "local"], actual_child=["isolated", "local"]),
     dict(expected_child=["isolated", "local"], actual_child=["host", "local"]),
     dict(expected_child=None, actual_child=None)),
    ("RESET-002", "Auxiliary reset polarity", _reset, "reset.held",
     dict(pin=0, invert=1), dict(pin=0, invert=0), dict(pin=None, invert=0)),
    ("AXIS-001", "Frame configuration while stalled", _frame, None,
     dict(policy="preserve", binding="enqueue"), dict(policy="preserve", binding="dequeue"),
     dict(policy="cancel", binding="dequeue")),
    ("TXN-002", "Concurrent sample arrival and retirement", _samples, "transaction.same_cycle_loss",
     dict(retire="committed_only", allow_loss=False), dict(retire="entire_queue", allow_loss=False),
     dict(retire="entire_queue", allow_loss=True)),
    ("MODEL-001", "Minimum separation between transactions", _control, None,
     dict(minimum=5, idle=3, guard=2), dict(minimum=5, idle=2, guard=2), dict(minimum=None, idle=0, guard=0)),
    ("FORMAL-001", "Vacuous write check", _formal, None,
     dict(symbolic=True, requires_write=True), dict(symbolic=False, requires_write=True),
     dict(symbolic=False, requires_write=False)),
    ("MEAS-002", "Truncated counter", _counter, "counter.wrap",
     dict(bits=8, full_delta=255), dict(bits=8, full_delta=256), dict(bits=8, full_delta=None)),
    ("PPA-002", "Synthesis experiment exercised", _experiment, None,
     dict(expected_primitive="candidate_cell", candidate={"target_net": "candidate_cell"}),
     dict(expected_primitive="candidate_cell", candidate={"target_net": "baseline_cell", "other": "candidate_cell"}),
     dict(expected_primitive=None, candidate={"target_net": "baseline_cell"})),
    ("RELEASE-001", "Deployment identity", _artifact, None,
     dict(planned="v1-A", loaded="v1-A"), dict(planned="v1-A", loaded="v1-B"),
     dict(planned=None, loaded="v1-A")),
)


def replay() -> dict:
    """A pass means each synthetic model accepted, rejected and abstained as expected."""
    cases = []
    expectations = (("good", "accept"), ("bad", "reject"), ("not_applicable", "not_applicable"))
    guidance = {row["id"] for row in query("list")["items"]}
    for identifier, title, model, error, *samples in _CASES:
        if identifier not in guidance:
            raise ValueError(f"Missing engineering principle: {identifier}")
        vectors = []
        for (label, expected), sample in zip(expectations, samples, strict=True):
            observed, evidence = model(**sample)
            matched = observed == expected
            if error and label != "not_applicable":
                expected_check = ({"status": "blocked", "errors": [error]} if label == "bad"
                                  else {"status": "pass", "errors": []})
                evidence["expected_declaration"] = expected_check
                matched = matched and evidence.get("declaration") == expected_check
            vectors.append(dict(label=label, input=sample, expected=expected, observed=observed,
                                evidence=evidence, matched=matched))
        status = "pass" if all(v["matched"] for v in vectors) else "blocked"
        cases.append(dict(id=identifier, title=title, vectors=vectors, status=status))
    return dict(status="pass" if cases and all(c["status"] == "pass" for c in cases) else "blocked",
                scope="synthetic_python_models_only", product_evidence=False, cases=cases)
