"""Compare the same ordered samples without ignoring X/Z on valid channels."""
from collections import Counter
from hashlib import sha256
from itertools import zip_longest
import re

from .fingerprint import _safe_relative, sha256_file


def samples(lines, fields):
    for line in lines:
        if not line.startswith("SAMPLE "):
            continue
        values = line.lower().split()[1:]
        if len(values) != len(fields) or not all(re.fullmatch(r"[01xz]+", v) for v in values):
            raise ValueError("Malformed SAMPLE record")
        yield dict(zip(fields, values))


def _decimal(token):
    if not re.fullmatch("[0-9]{1,20}", token):
        raise ValueError("invalid-counter")
    return int(token)


def _events(lines, trace, result):
    """Stream the source clock or transaction IDs. Never infer source time from line count."""
    if trace.get("version", 1) == 1:
        for i, values in enumerate(samples(lines, trace["fields"]), 1):
            yield (0, i, i), values
        return

    transaction = trace["mode"] == "transaction"
    n, epoch, last, prev_origin, ended = 0, 0, 0, -1, False
    stimuli, digest = sha256(), sha256()
    for line in lines:
        parts = line.split()
        if not parts or parts[0] not in ("SAMPLE", "SAMPLE2", "END2"):
            continue
        if ended:
            raise ValueError("record-after-end")
        if len(parts) < 3 or parts[1] != trace["domain"]:
            raise ValueError("wrong-domain")
        if parts[0] == "END2":
            if len(parts) != 3 or _decimal(parts[2]) != n or not n:
                raise ValueError("end-count")
            if trace["count"] != "dynamic" and n != trace["count"]:
                raise ValueError("expected-count")
            ended = True
            continue
        start = 6 if transaction else 5
        if parts[0] != "SAMPLE2" or len(parts) != start + len(trace["fields"]):
            raise ValueError("malformed-sample")
        reset, index, cycle = map(_decimal, parts[2:5])
        if index != n + 1:
            raise ValueError("sequence")
        if cycle <= last or (trace["mode"] == "cycle" and index != cycle):
            raise ValueError("source-cycle")
        if reset not in (epoch, epoch + 1) or (not n and reset):
            raise ValueError("reset-epoch")
        origin = _decimal(parts[5]) if transaction else cycle
        if transaction:
            low, high = trace["latency"]
            if not low <= cycle - origin <= high or origin < prev_origin:
                raise ValueError("transaction-latency")
        bits = [s.lower() for s in parts[start:]]
        if not all(len(v) == width and re.fullmatch("[01xz]+", v)
                   for v, width in zip(bits, trace["widths"], strict=True)):
            raise ValueError("sample-width-or-symbol")
        stimuli.update(f"{reset} {index} {origin} {bits[0]}\n".encode())
        digest.update((" ".join(parts)+"\n").encode())
        n, epoch, last, prev_origin = index, reset, cycle, origin
        yield (reset, index, origin), dict(zip(trace["fields"], bits))
    if not ended:
        raise ValueError("missing-end")
    result.update(stimulus_sha256=stimuli.hexdigest(), trace_sha256=digest.hexdigest(), samples=n)


def validate_trace(lines, trace):
    """Check a single observation even if no second backend is requested."""
    result = {"scope": trace.get("mode", "diagnostic")}
    fields = trace["fields"]
    rules = trace.get("valid_when", {})
    count = 0
    for count, (_, values) in enumerate(_events(lines, trace, result), 1):
        if trace.get("version") == 2:
            for field in fields:
                valid = rules.get(field)
                if valid and values[valid] == "0":
                    continue
                if re.search("[xz]", values[field]):
                    raise ValueError(f"active-unknown at {count} in {field}")
    if not count:
        raise ValueError("Missing sample trace")
    return result


def compare(a, b, trace):
    fields, rules = trace["fields"], trace.get("valid_when", {})
    raw, active, count = 0, 0, 0
    first = None
    differences, inactive = Counter(), Counter()
    widths = {}
    summaries = [{}, {}]
    structural = []
    def safe(lines, index):
        try:
            yield from _events(lines, trace, summaries[index])
        except ValueError as exc:
            if trace.get("version") != 2:
                raise
            structural.append({"side": index, "cycle": count + 1, "reason": str(exc)})

    for pos, (lhs, rhs) in enumerate(zip_longest(safe(a, 0), safe(b, 1)), 1):
        if lhs is None or rhs is None:
            structural.append({"cycle": pos, "reason": "length"})
            break
        count = pos
        stamp_a, x = lhs
        stamp_b, y = rhs
        if stamp_a != stamp_b and not structural:
            structural.append({"cycle": pos, "reason": "source-identity", "left": stamp_a, "right": stamp_b})
        mismatch, bad = False, False
        for f in fields:
            left,right = x[f], y[f]
            if left != right:
                mismatch = True
                differences[f] += 1
            control = rules.get(f)
            width = widths.setdefault(f, len(left))
            same_width = len(left) == len(right) == width
            if control and x[control] == y[control] == "0" and same_width:
                inactive[f] += int(left != right)
                continue
            reason = None
            if not same_width:
                reason = "width"
            elif f in rules.values() and (left not in ("0","1") or right not in ("0","1")):
                reason = "invalid-control"
            elif re.search("[xz]",left+right):
                reason = "active-unknown"
            elif left != right:
                reason = "value"
            if reason:
                bad = True
                if first is None:
                    first = {"cycle":count,"field":f,"left":left,"right":right,"reason":reason}
        raw += mismatch
        active += bad
    extra = {"scope": trace.get("mode", "diagnostic"), "trace_summaries": summaries}
    if structural:
        extra.update(structure_errors=structural, reason=structural[0]["reason"],
                     first_cycle=structural[0]["cycle"])
    return {**extra, "status":"passed" if count and not active and not structural else "failed", "cycles":count,
            "raw_mismatch_cycles":raw, "functional_mismatch_cycles":active, "first_divergence":first,
            "different_fields":dict(differences), "inactive_differences":dict(+inactive)}


def compare_runs(root, runs, trace):
    def log(row):
        p = _safe_relative(root, row["directory"]+"/run/run0.log", must_exist=True)
        if sha256_file(p) != row["log_sha256"]:
            raise ValueError("Modified trace")
        return p.open(encoding="utf-8", errors="replace")
    result = []
    for item in runs[1:]:
        with log(runs[0]) as a, log(item) as b:
            pair = compare(a,b,trace)
        result.append(dict(pair, reference=runs[0]["backend"], other=item["backend"],
                           run_ids=[runs[0]["id"],item["id"]], seed=item["seed"]))
    return result
