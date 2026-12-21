"""Read-only, stage-scoped change analysis for humans and agents."""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path

from .config import topological_order
from .engine import _stage_contract, _stage_input_hashes
from .fingerprint import FingerprintError, _safe_relative, hash_inputs, sha256_json, stage_fingerprint
from .hdl_impact import HDL, timing_links, trace_sources
from .iteration import _matches, _safe_changed_path


def _layer(name, test_roots):
    path = Path(name)
    suffix = path.suffix.lower()
    if name.startswith("@external/"):
        return "external"
    if any(path.is_relative_to(root) for root in test_roots):
        return "verification"
    if suffix in HDL:
        return "rtl"
    if suffix in {".xdc", ".sdc", ".ucf"}:
        return "constraints"
    if suffix in {".xpr", ".xci", ".bd", ".xcix", ".dcp", ".edf", ".edif", ".xml"}:
        return "project_ip"
    if suffix in {".coe", ".mem", ".mif", ".hex"}:
        return "initialization"
    if suffix in {".tcl", ".py", ".sh", ".bat", ".ps1"}:
        return "scripts"
    if suffix in {".c", ".cpp", ".cc", ".h", ".hpp", ".s", ".ld"}:
        return "software"
    return "other"


def _groups(inputs, test_roots):
    groups = defaultdict(dict)
    for name, digest in inputs.items():
        groups[_layer(name, test_roots)][name] = digest
    return groups


def _baseline(store, manifest, stage, target, run_id):
    record = (store.read_run_record(run_id) if run_id else
              store.successful_stage_record(manifest, stage))
    if not run_id and (not record or record.get("target") != target):
        record = next((r for r in store.list_runs(stage=stage, limit=500)
                       if r.get("target") == target and r.get("status") == "succeeded"), None)
    if not record:
        return None, None
    if record.get("stage") != stage or record.get("target") != target or record.get("status") != "succeeded":
        raise ValueError("Baseline must be a successful run of this stage and target")
    if record.get("cache_hit") and record.get("producer_run_id"):
        source = store.read_run_record(record["producer_run_id"])
        if any(source.get(k) != record.get(k) for k in ("stage", "target", "fingerprint", "status", "outputs")):
            raise ValueError("Cache producer identity mismatch")
        record = source
    path = store._safe_state_path("inputs", record["run_id"] + ".json")
    if not path.exists():
        return record, None
    saved = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(saved, dict) or not all(isinstance(saved.get(k), dict)
            for k in ("contract", "inputs", "dependencies", "tools"))
            or saved.get("stage") != stage or saved.get("fingerprint") != record.get("fingerprint")
            or saved["inputs"] != record.get("inputs")
            or stage_fingerprint(saved["contract"], saved["inputs"], saved["dependencies"], saved["tools"])
            != record.get("fingerprint")):
        raise ValueError("Input snapshot does not match the recorded stage fingerprint")
    return record, saved


def _scope(profile, paths, trace):
    direct, rules, required, requested = set(), set(), set(), set()
    unclassified = []
    config = profile.iteration_policy.get("rules", {})
    for path in paths:
        hits = {n for n, s in profile.stages.items() if s.kind in ("build", "test") and
                any(_matches(path, pat) or path.startswith(pat.rstrip("/") + "/") for pat in s.inputs)}
        direct.update(hits)
        found = False
        for name, rule in config.items():
            if any(_matches(path, pat) for pat in rule.get("paths", [])):
                found = True
                rules.add(name)
                required.update(rule.get("suites", []))
                requested.update(rule.get("stages", []))
        if not found and not hits:
            unclassified.append(path)

    affected = set(direct)
    for name in topological_order(profile, list(profile.stages)):
        stage = profile.stages[name]
        if stage.kind in ("build", "test") and affected.intersection(stage.needs):
            affected.add(name)
    benches = []
    linked = set(trace["linked_files"]) | set(paths)
    for test in getattr(profile.project_descriptor, "tests", ()):
        overlap = linked.intersection((*test["sources"], *test["iverilog_sources"]))
        if overlap:
            stage = test["stage"]
            binding = "declared"
            if stage not in profile.stages:
                # Some projects bind a bench through its suite and stage inputs.
                possible = [n for n in profile.suites.get(test["suite"], ())
                            if profile.stages[n].kind == "test"
                            and set(test["sources"]) & set(profile.stages[n].inputs)]
                stage = possible[0] if len(possible) == 1 else None
                binding = "suite-and-input" if stage else "unresolved"
            benches.append({"name": test["name"], "stage": stage, "binding": binding,
                            "via": sorted(overlap)})
    test_hits = {n for n in direct if profile.stages[n].kind == "test"} | {b["stage"] for b in benches if b["stage"] in profile.stages}
    # Show the smallest covering suite per stage as a hint. Never waive declared rules.
    candidates = set()
    for name in sorted(test_hits):
        options = [s for s, members in profile.suites.items() if name in members and
                   all(profile.stages[m].kind == "test" and not profile.stages[m].side_effects
                       and not profile.stages[m].destructive for m in topological_order(profile, members))]
        if options:
            def order(s):
                members = profile.suites[s]
                missing = set(topological_order(profile, members)) - set(members)
                return (len(missing), len(members), s)
            candidates.add(min(options, key=order))
    required.update(profile.iteration_policy.get("fast_suites", []))
    candidates.difference_update(required)
    covered = {}
    for candidate in sorted(candidates):
        # Only suppress advisory suites whose members already run in a single
        # mandatory suite. Keep every explicit requirement, even overlapping ones.
        for mandatory in sorted(required):
            if set(profile.suites[candidate]).issubset(profile.suites.get(mandatory, ())):
                covered[candidate] = mandatory
                break
    return {"direct_stages": sorted(direct), "downstream_stages": sorted(affected - direct),
            "matching_rules": sorted(rules), "rule_stages": sorted(requested),
            "rule_suites": sorted(required), "candidate_suites": sorted(candidates - covered.keys()),
            "covered_candidates": covered,
            "matching_benches": benches, "unmapped": sorted(unclassified)}


def _checks(engine, manifest, target, scope):
    """Evaluate each shared dependency once. A required check always keeps its role."""
    profile = engine.profile
    results, stages, memo = [], {}, {}
    required = set(scope["rule_suites"])
    for suite in sorted(required | set(scope["candidate_suites"])):
        members = profile.suites.get(suite)
        row = {"suite": suite, "basis": "required" if suite in required else "candidate"}
        results.append(row)
        if not members:
            row["action"] = "unknown-suite"
            continue
        order = topological_order(profile, members)
        row["members"] = sorted(members)
        row["prerequisites"] = sorted(set(order) - set(members))
        for name in order:
            if name in stages:
                continue
            stage = profile.stages[name]
            upstream = [stages[d]["action"] for d in stage.needs]
            if stage.kind in ("deploy", "validate") or stage.side_effects or stage.destructive:
                action = "explicit-only"
            elif stage.target and target and stage.target != target:
                action = "target-mismatch"
            elif stage.external_inputs or "unknown" in upstream:
                action = "unknown"
            elif any(x != "cache-hit" for x in upstream):
                action = "dependency-miss"
            else:
                hit, _, _ = engine._cache_state(name, manifest, memo, set(), stage.target or target)
                action = "cache-hit" if hit else "miss"
            stages[name] = {"kind": stage.kind, "action": action}
        if any(stages[n]["action"] in ("explicit-only", "target-mismatch", "unknown") for n in order):
            row["action"] = "review"
        elif any(stages[n]["action"] != "cache-hit" for n in row["prerequisites"]):
            row["action"] = "requires-prerequisites"
        elif all(stages[n]["action"] == "cache-hit" for n in members):
            row["action"] = "cache-hit"
        else:
            row["action"] = "test-only"
    return {"suites": results, "stages": stages}


def analyze_impact(engine, stage, *, run_id=None, target=None, changed_paths=(), timing=False, checks=False):
    """Compare a recorded input set with today's. Hints cannot authorize cache reuse."""
    profile, store = engine.profile, engine.store
    item = profile.stages.get(stage)
    if not item or item.kind not in ("build", "test"):
        raise ValueError("Select a build or test stage")
    target = engine._target(target, item)
    manifest = store.load()
    record, saved = _baseline(store, manifest, stage, target, run_id)
    contract = _stage_contract(profile, item, target)
    issues = []
    if not saved:
        issues.append("missing-input-snapshot" if record else "no-successful-baseline")
    # Resolving external dependencies can run Git. Keep this interface offline.
    external = any(profile.stages[n].external_inputs for n in topological_order(profile, [stage]))
    if external:
        issues.append("external-dependencies-not-probed")
    try:
        current = (_stage_input_hashes(profile, item) if not item.external_inputs else
                   hash_inputs(profile.root, item.inputs))
    except FingerprintError:
        current = hash_inputs(profile.root, item.inputs, require_matches=False)
        issues.append("incomplete-stage-inputs")
    roots = getattr(profile.project_descriptor, "test_source_roots", ())
    previous = saved["inputs"] if saved else {}
    old, new = _groups(previous, roots), _groups(current, roots)
    layers = {}
    changes = []
    for key in sorted(old.keys() | new.keys()):
        before, after = old[key], new[key]
        comparable = bool(saved) and not (key == "external" and external)
        layers[key] = {"baseline": sha256_json(before) if saved else None,
                       "current": sha256_json(after) if key != "external" else None,
                       "files": len(after), "changed": before != after if comparable else None}
        if comparable:
            for path in sorted(before.keys() | after.keys()):
                if before.get(path) != after.get(path):
                    changes.append({"path": path, "layer": key,
                                    "change": "added" if path not in before else
                                              "removed" if path not in after else "modified"})
    prior_contract = saved["contract"] if saved else {}
    fields = sorted(k for k in contract.keys() | prior_contract.keys()
                    if k not in contract or k not in prior_contract or
                    sha256_json(contract[k]) != sha256_json(prior_contract[k])) if saved else None
    explicit = sorted({_safe_changed_path(profile.root, p) for p in changed_paths})
    for path in explicit:
        _safe_relative(profile.root, path)
    focus = explicit or [c["path"] for c in changes]
    files = set(current)
    for test in getattr(profile.project_descriptor, "tests", ()):
        files.update((*test["sources"], *test["iverilog_sources"]))
    trace = trace_sources(profile.root, files, focus)
    scope = _scope(profile, focus, trace)
    if checks:
        scope["checks"] = _checks(engine, manifest, target, scope)
        if any(r["action"] in ("unknown-suite", "review") for r in scope["checks"]["suites"]):
            issues.append("check-scope-needs-review")
    if explicit and changes:
        scope["other_input_changes"] = [c["path"] for c in changes if c["path"] not in explicit]
    if any(b["stage"] not in profile.stages for b in scope["matching_benches"]):
        issues.append("bench-without-stage")
    if scope["unmapped"]:
        issues.append("unmapped-paths")
    if any(c["change"] == "removed" and c["layer"] == "rtl" for c in changes):
        issues.append("historical-rtl-references-unavailable")
    if timing and not timing_links(engine, record, trace):
        issues.append("missing-or-invalid-timing-evidence")
    trace.pop("linked_files")
    cache = {"action": "unknown"}
    if not external:
        ok, reason, hit = engine._cache_state(stage, manifest, target=target)
        cache = {"action": "cache-hit" if ok else "miss", "reason": reason,
                 "source_run": hit.get("run_id") if ok else None}
    return {"status": "review" if issues or trace["warnings"] else "analyzed",
            "stage": stage, "target": target, "commands_launched": False,
            "baseline_run": record["run_id"] if record else None,
            "baseline_fingerprint": record["fingerprint"] if saved else None,
            "layers": layers, "input_changes": changes, "contract_changes": fields,
            "stage_cache": cache, "focus_source": "explicit" if explicit else "input_changes",
            "focus_paths": focus, "scope": scope, "rtl": trace, "issues": issues,
            "reuse_authorized": False, "tool_versions_probed": False}
