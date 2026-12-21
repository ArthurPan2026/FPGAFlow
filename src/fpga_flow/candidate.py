"""Read-only review of identity-bound candidates. No HDL, synthesis or approval here."""
from __future__ import annotations

import json
from pathlib import Path
import re

from .fingerprint import _safe_relative, sha256_file, sha256_json
from .rtl_link import _params, scan
from .sim_compare import compare_runs
from .sim_contract import identities, load
from .sim_history import eligibility, fetch
from .study_review import study

SCHEMA = Path(__file__).parent / "schema" / "candidates-v1.schema.json"


def _read(root, relative):
    filename = _safe_relative(root, relative, must_exist=True)
    if not filename.is_file() or filename.stat().st_size > 1024 * 1024:
        raise ValueError("Candidate input must be a small JSON document")
    return json.loads(filename.read_text(encoding="utf-8"))


def _memory(root, spec):
    """Inspect literal VHDL declarations only. Never certify a technology change."""
    if spec["source"] not in spec["inputs"]:
        raise ValueError("Missing memory source digest")
    changed = []
    for path, expected in list(spec["inputs"].items()) + [(spec["checkpoint"], spec["checkpoint_sha256"])]:
        src = _safe_relative(root, path)
        if not src.is_file() or sha256_file(src) != expected:
            changed.append(path)
    result = {"name": spec["name"], "status": "blocked", "instance": spec["instance"],
              "unproven": spec["obligations"], "hypothesis": spec["proposed_mapping"],
              "changed_or_missing": changed, "recoverable_tiles": None, "elaborated": False}
    if changed:
        return result
    source = _safe_relative(root, spec["source"], must_exist=True).read_text(encoding="utf-8")
    matches = [edge for _, vh, _, edges in scan(spec["source"], source) if vh
               for edge in edges if edge["label"] == spec["instance"].upper()]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous VHDL instance")
    edge = matches[0]
    body = "\n".join(source.splitlines()[edge["line"]-1:]).split(";", 1)[0]
    ports = re.search(r"\bport\s+map\s*(\(.*\))\s*$", re.sub(r"--[^\n]*", "", body), re.I | re.S)
    bindings = _params(ports[1], True) if ports else {}
    for key, expected in spec["port_bindings"].items():
        if bindings.get(key.upper(), "").lower() != expected.lower():
            raise ValueError(f"Port contract differs for {key}")
    args = edge["args"]
    if not all(args.get(k, "").isdigit() for k in ("DATA_WIDTH", "ADDR_WIDTH")):
        raise ValueError("Expected literal width and address bits")
    width, address = int(args["DATA_WIDTH"]), int(args["ADDR_WIDTH"])
    if not 1 <= width <= 65536 or not 1 <= address <= 32 or width * 2**address > spec["physical_bits"]:
        raise ValueError("Unexpected memory dimensions")
    result.update(source_line=edge["line"], memory=edge["target"], bindings=bindings,
                  width=width, depth=2**address, logical_bits=width * 2**address,
                  declared_physical_bits=spec["physical_bits"],
                  upper_bound_tiles=spec["tile_equivalent"],
                  fill_percent=round(100 * width * 2**address / spec["physical_bits"], 2),
                  scope="declared-capacity-and-source-bindings-only")
    return result


def _unsigned_products(text):
    """Bound a small, literal unsigned pattern. Never substitute a netlist or mutate input."""
    code = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:[^"\\]|\\.)*"', " ", text, flags=re.S)
    if len(re.findall(r"\bmodule\b", code)) != 1 or re.search(r"\x60(?:if|include|define)", code):
        return []
    widths = {}
    for m in re.finditer(r"\b(?:wire|logic)\s*\[\s*(\d{1,3})\s*:\s*0\s*\]\s*(\w+)\b", code):
        widths[m[2]] = None if m[2] in widths else int(m[1]) + 1
    proposals = []
    for m in re.finditer(r"\b(\w+)\s*=\s*(\w+)\s*\*\s*\(\s*(\w+)\s*\+\s*(\d{1,3})'d1\s*\)\s*;", code):
        out, x, y, constant = m.groups()
        bits, a, b = (widths.get(net) for net in (out, x, y))
        if not (bits and a and b and a+b <= 16 and int(constant) == b+1 and bits >= a+b):
            continue
        maximum = ((1 << a) - 1) * (1 << b)
        proposals.append({"rule":"unsigned-multiply-successor", "signal":out,
                          "suggested_rhs": f"{x} * {y} + {x}", "minimum_result_bits": maximum.bit_length(),
                          "range": [0, maximum], "declared_bits": bits,
                          "operand_bits_before": [a, b+1], "operand_bits_after": [a, b],
                          "requires": ["unsigned-two-state-domain", "check-sizing-and-fanout",
                                       "formal-equivalence", "measure-added-adder-on-target"],
                          "automatically_applied":False, "savings":None})
        if len(proposals) == 16:
            break
    return proposals


def _opportunities(root, cfg):
    hints = []
    for src, expected in cfg["subject_sources"].items():
        if src.lower().endswith((".sv", ".v")):
            path = _safe_relative(root, src, must_exist=True)
            if path.stat().st_size > 256 * 1024:
                continue
            if sha256_file(path) != expected:
                raise ValueError("Changed candidate source")
            hints.extend(dict(row, source=src, source_sha256=expected)
                         for row in _unsigned_products(path.read_text(encoding="utf-8",errors="replace")))
    return hints[:16]


def _controls(cfg):
    """Allow just the DUT files to change in a paired experiment."""
    spec = cfg["spec"]
    if not spec.get("design_sources") or spec.get("trace", {}).get("version") != 2:
        raise ValueError("Explicit design_sources and version 2 traces are required")
    ordered = [None if path in cfg["subject_sources"] else [path, digest]
               for path, digest in cfg["sources"].items()]
    if not any(ordered):
        raise ValueError("Expected an independent testbench")
    return sha256_json({"inputs": ordered, "vectors": list(cfg["vectors"].items()),
                        "vendor": cfg["vendor"], "languages": cfg["languages"],
                        "contract": {k:v for k,v in spec.items() if k not in ("sources", "design_sources")}})


def _inspect(engine, cfg, seed):
    evidence, runs = {}, {}
    for backend in cfg["spec"]["backends"]:
        reasons = cfg["providers"][backend]["blocked"]
        if reasons:
            evidence[backend] = {"status": "blocked", "reason": reasons}
            continue
        keys = identities(cfg, backend, seed)
        state = eligibility(engine, keys["run"])
        evidence[backend] = {k: state[k] for k in ("status", "reason", "failed_id", "pass_id") if k in state}
        if state["status"] not in ("eligible", "failed"):
            continue
        passed = state["status"] == "eligible"
        uid = state["pass_id" if passed else "failed_id"]
        row = fetch(engine, uid)
        if (row.get("id") != uid or row.get("design_id") != cfg["design_id"]
                or row.get("contract") != cfg["contract"] or row.get("keys") != keys
                or row.get("suite") != cfg["suite"] or row.get("manifest") != cfg["manifest"]
                or row.get("backend") != backend or row.get("seed") != seed
                or row.get("status") != ("passed" if passed else "failed")):
            evidence[backend] = {"status": "identity-mismatch"}
            continue
        if passed:
            runs[backend] = row
        else:
            from .proof_outcome import simulation_failure
            evidence[backend]["failure_kind"] = row.get("failure_kind")
            evidence[backend].update(simulation_failure(engine.profile.root, row))
    comparisons = compare_runs(engine.profile.root, list(runs.values()), cfg["spec"]["trace"]) if runs else []
    if any(c["status"] != "passed" for c in comparisons):
        status = "conflict"
    elif any(v["status"] == "conflict" for v in evidence.values()):
        status = "conflict"
    elif any(v["status"] == "failed" for v in evidence.values()):
        status = "failed"
    else:
        status = "passed" if len(runs) == len(evidence) else "incomplete"
    return {"name": cfg["suite"], "design_id": cfg["design_id"], "evidence": evidence,
            "optimization_hypotheses": _opportunities(engine.profile.root, cfg),
            "status": status, "cross_backend": comparisons}, runs

def _paired_trials(report, config, base, candidate):
    """Compare like directives for matching proof-bound sources only."""
    def variant(cfg):
        names = [name for name, path in config["variants"].items()
                 if list(cfg["subject_sources"]) == [path]]
        return names[0] if len(names) == 1 else None
    before, after = variant(base), variant(candidate)
    if not before or not after or config["reference"] != config["variants"][before]:
        return {"status": "unbound"}
    proofs = report.get("proof_steps", {})
    if not all(k in proofs for k in (before, after)):
        return {"status": "proof-missing"}
    rows = {}
    signatures = report["similarity"]["signatures"]
    for t in report["trials"]:
        p = t["params"]
        if p["variant"] not in (before, after) or t["status"] not in ("passed", "rejected"):
            continue
        subject = base if p["variant"] == before else candidate
        expected = next(iter(subject["subject_sources"].values()))
        if not any(s["params"] == p and s["rtl_sha256"] == expected for s in signatures):
            raise ValueError("OOC result bound to a different RTL source")
        rows.setdefault((p["place"], p["route"]), {})[p["variant"]] = t
    pairs = []
    for (place, route), values in rows.items():
        if before not in values or after not in values:
            continue
        ref, alt = values[before], values[after]
        delta = {k:round(alt["metrics"][k] - ref["metrics"][k], 6)
                 for k in ("lut", "ff", "dsp", "bram", "wns_ns", "whs_ns", "wpws_ns", "seconds")}
        pairs.append({"place": place, "route": route, "after_minus_before": delta,
                      "reference_work": ref["work"], "candidate_work": alt["work"],
                      "both_passed": ref["status"] == alt["status"] == "passed"})
    status = "observed" if pairs else "no-matched-directives"
    if any(t["status"] != "passed" for t in report["trials"] if t["params"]["variant"] == after):
        status = "review-rejections"
    return {"status": status, "design": report["design"], "scope": "single-clock-ooc",
            "pairs": pairs, "proofs": [before, after], "integrated_timing_proven": False}


def _proof_observation(engine, config, base, candidate):
    """A local proof can exist without spending any OOC budget."""
    from . import proof
    from .study_review import _proof
    root = engine.profile.root
    if list(base["subject_sources"]) != [config["reference"]] or len(candidate["subject_sources"]) != 1:
        return {"status": "unbound"}
    suite = candidate["suite"]
    local = dict(config, variants={suite: next(iter(candidate["subject_sources"]))})
    inputs = proof.inputs(root, local, suite)
    hashes = {key:sha256_file(path) for key,path in inputs.items()}
    if (hashes["gold.sv"] != next(iter(base["subject_sources"].values()))
            or hashes["gate.sv"] != next(iter(candidate["subject_sources"].values()))):
        raise ValueError("Proof input changed during review")
    binaries = proof.tools(("sby", "eqy", "yosys", "yosys-smtbmc", "bitwuzla"))
    adapter = sha256_file(Path(proof.__file__))
    key = sha256_json({"sources":hashes, "top":config["top"], "tools":binaries, "adapter":adapter})
    folder = engine.store._safe_output_path("lab", "proof-" + key)
    if not folder.exists():
        return {"status": "missing"}
    identity = {"sources":{suite:hashes}, "config":local, "tools":binaries, "code":{"proof":adapter}}
    steps = _proof(root, folder.relative_to(root).as_posix(), identity, suite)
    return {"id":key, "status":"passed", "scope":"single-clock-property-and-equivalence",
            "steps":[{k:v for k,v in step.items() if k in ("step", "assertions", "covers", "exit")}
                     for step in steps]}


def _decision(baseline, candidate, pairs, ooc):
    if "conflict" in (baseline, candidate):
        return "conflict"
    if baseline != "passed":
        return "blocked"
    if candidate == "failed" or any(row["status"] != "passed" for row in pairs):
        return "rejected"
    if candidate != "passed" or not pairs:
        return "incomplete"
    if ooc["status"] != "observed":
        return "simulation-only"
    if not all(row["both_passed"] for row in ooc["pairs"]):
        return "review-rejections"
    # Conservative Pareto screen. No weighting can pay for violating a hard constraint.
    better = False
    for row in ooc["pairs"]:
        d = row["after_minus_before"]
        gains = [-d[k] for k in ("lut", "ff", "bram", "dsp")] + [d[k] for k in ("wns_ns", "whs_ns", "wpws_ns")]
        if min(gains) < 0:
            return "tradeoff"
        better |= max(gains) > 0
    return "local-improvement" if better else "no-observed-gain"


def review(engine, manifest="candidates.json", name=None):
    """Read a project-owned matrix and re-evaluate only existing evidence."""
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        raise ValueError("Install fpga-flow[simulation] to review candidate contracts") from exc
    root = engine.profile.root
    spec = _read(root, manifest)
    error = next(Draft202012Validator(json.loads(SCHEMA.read_text())).iter_errors(spec), None)
    if error:
        raise ValueError(f"Candidate manifest {error.json_path}: {error.message[:180]}")
    result = {"status": "report-only", "commands_launched": False, "signoff": False,
              "kind": spec["kind"], "manifest_sha256": sha256_json(spec)}
    if spec["kind"] == "memory":
        if name is not None and name != spec["name"]:
            raise ValueError("Unknown candidate")
        return dict(result, candidates=[_memory(root, spec)])
    candidates = spec["candidates"]
    if spec["baseline"] in candidates or (name is not None and name not in candidates):
        raise ValueError("Candidate must be registered and distinct from baseline")
    sim = spec.get("simulation", "simulation.json")
    base = load(root, spec["baseline"], sim)
    controls = _controls(base)
    result["baseline"], base_rows = _inspect(engine, base, spec["seed"])
    result.update(seed=spec["seed"], controls_sha256=controls, candidates=[])
    campaign = spec.get("campaign")
    if campaign:
        config = _read(root, campaign)
        report = study(engine, campaign, mode="show", evidence_only=True)
        if _read(root, campaign) != config:
            raise ValueError("Study configuration changed during review")
    for suite in ([name] if name is not None else candidates):
        cfg = load(root, suite, sim)
        if _controls(cfg) != controls or cfg["design_id"] == base["design_id"]:
            raise ValueError("Need distinct designs with identical testbench, vectors and controls")
        obs, rows = _inspect(engine, cfg, spec["seed"])
        trace = cfg["spec"]["trace"]
        pairs = [compare_runs(root, [base_rows[k], rows[k]], trace)[0] for k in base_rows if k in rows]
        ooc = _paired_trials(report, config, base, cfg) if campaign else {"status": "unrequested"}
        status = _decision(result["baseline"]["status"], obs["status"], pairs, ooc)
        formal = _proof_observation(engine, config, base, cfg) if campaign else {"status": "unrequested"}
        if status == "simulation-only" and formal["status"] == "passed" and ooc["status"] == "unbound":
            status = "verified-no-ooc"
        if status in ("rejected", "conflict", "blocked"):
            obs["optimization_hypotheses"] = []
        obs.update(status=status, cross_design=pairs, implementation=ooc, formal=formal)
        result["candidates"].append(obs)
    return result
