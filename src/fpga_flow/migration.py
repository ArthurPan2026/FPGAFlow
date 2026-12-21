"""Verify legacy hardware evidence before importing it into a project profile."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
import shutil
from typing import Any, Mapping

from .advisor import timing_summary
from .fingerprint import _safe_relative, hash_artifact, sha256_file, stage_fingerprint
from .project import project_stage_inputs


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate migration field")
    return result


def verify_gate(gate: Path, timing: Path, drc: Path) -> None:
    """An old PASS marker cannot supersede the routed design reports."""
    pairs = []
    for line in gate.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if not sep or not name.strip() or not value.strip():
            raise ValueError("Malformed legacy gate")
        pairs.append((name.strip(),value.strip()))
    values = _unique(pairs)
    required = {"wns_ns","whs_ns","tns_ns","ths_ns","drc_errors","critical_warnings"}
    if values.get("passed") != "1" or not required <= values.keys():
        raise ValueError("Missing or failed legacy gate")
    with timing.open(encoding="utf-8",errors="replace") as stream:
        metrics = timing_summary(stream)
    for name, number in metrics.items():
        if name in values:
            stored = float(values[name])
            if not math.isfinite(stored) or stored != number:
                raise ValueError(f"Migration report disagrees with {name}")
        if ((name.endswith("_failing") or name in ("tns_ns","ths_ns","tpws_ns")) and number != 0
                or name in ("wns_ns","whs_ns","wpws_ns") and number < 0):
            raise ValueError(f"Legacy timing did not pass: {name}")
    if int(values["drc_errors"]) or int(values["critical_warnings"]):
        raise ValueError("Legacy DRC gate did not pass")
    report = drc.read_text(encoding="utf-8",errors="replace")
    counts = re.findall(r"(?im)^\s*Checks found:\s*(\d+)\s*$",report)
    rows = re.findall(r"(?im)^\s*\|[^|]+\|\s*(Error|Critical Warning|Warning|Advisory|Info)\s*\|[^|]+\|\s*(\d+)\s*\|",report)
    if (len(counts)!=1 or sum(int(n) for _,n in rows)!=int(counts[0])
            or any(kind.lower() in ("error","critical warning") and int(n) for kind,n in rows)):
        raise ValueError("Legacy DRC summary inconsistent, missing or failed")


def migrate_hardware(engine: Any, legacy_run: Path, proof_path: Path) -> Mapping[str, Any]:
    # Local import avoids a cycle with the command dispatcher.
    from .engine import _new_run_id, _stage_contract, _stage_input_hashes, _write_json
    from .manifest import utc_now
    profile = engine.profile
    if profile.project_descriptor is None or "hardware" not in profile.stages:
        raise ValueError("hardware migration requires a board project descriptor")
    legacy_digest, proof_digest = sha256_file(legacy_run), sha256_file(proof_path)
    old = json.loads(legacy_run.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    proof = json.loads(proof_path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if (not isinstance(old,dict) or not isinstance(proof,dict)
            or not all(isinstance(old.get(k),dict) for k in ("inputs","outputs","tool_versions","evidence"))
            or not isinstance(proof.get("outputs"),dict) or not isinstance(proof.get("equivalent_inputs",{}),dict)):
        raise ValueError("Malformed legacy record or migration proof")
    if old.get("stage") != "hardware" or old.get("status") != "succeeded":
        raise ValueError("legacy record is not a successful hardware run")
    if proof.get("legacy_record_sha256") != legacy_digest:
        raise ValueError("migration proof does not identify this legacy record")
    if not isinstance(proof.get("review"),str) or not proof["review"].strip() or proof.get("hardware_configuration_equivalent") is not True:
        raise ValueError("explicit hardware configuration equivalence review is required")
    target = profile.default_target
    if old.get("target") != target:
        raise ValueError("legacy board target does not match")
    for group in ("outputs", "evidence"):
        if not old.get(group):
            raise ValueError(f"legacy {group} are missing")
        for relative, digest in old[group].items():
            if hash_artifact(profile.root, relative) != digest:
                raise ValueError(f"legacy {group} changed: {relative}")
    stage = profile.stages["hardware"]
    if stage.needs or stage.external_inputs:
        raise ValueError("Migration requires standalone, locally verifiable hardware inputs")
    config_digest = sha256_file(profile.config_path)
    inputs = _stage_input_hashes(profile, stage)
    covered = set(project_stage_inputs(profile.project_descriptor, "hardware")) | set(inputs)
    original = {p:sha256_file(_safe_relative(profile.root,p,must_exist=True)) for p in covered}
    equivalent = proof.get("equivalent_inputs", {})
    derivations = {}
    for relative, digest in original.items():
        if old["inputs"].get(relative) == digest:
            continue
        item = equivalent.get(relative, {})
        if (not isinstance(item,dict) or item.get("sha256") != digest or not isinstance(item.get("reason"),str)
                or not item["reason"].strip() or not isinstance(item.get("derived_from"),list) or not item["derived_from"]):
            raise ValueError(f"hardware input has no legacy coverage: {relative}")
        for dependency in item["derived_from"]:
            if not isinstance(dependency,str) or old["inputs"].get(dependency) != sha256_file(_safe_relative(profile.root,dependency,must_exist=True)):
                raise ValueError(f"derivation input changed: {dependency}")
            derivations[dependency] = old["inputs"][dependency]
    with engine._mutation_guard("migrate-hardware"):
        run_id = _new_run_id()
        run_dir = engine.store.run_path(run_id).parent
        run_dir.mkdir(parents=True, exist_ok=False)
        versions, details = engine._probe_stage_toolchains(stage, run_dir)
        for name in stage.toolchains:
            if not versions.get(name) or versions[name] != old["tool_versions"].get(name):
                raise ValueError(f"legacy toolchain differs: {name}")
        outputs = {}
        prefix = profile.output_dir.relative_to(profile.root).as_posix()
        work = run_dir / "work"
        source_map = proof.get("outputs", {})
        seen = set()
        for logical in stage.outputs:
            source = source_map.get(logical)
            if not isinstance(source,str) or source not in old["outputs"]:
                raise ValueError(f"migration output is not legacy evidence: {logical}")
            origin = _safe_relative(profile.root,source,must_exist=True)
            if origin.resolve() in seen:
                raise ValueError("Duplicate migration output source")
            seen.add(origin.resolve())
            relative = logical.removeprefix(prefix + "/")
            destination = work / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(origin, destination)
            if sha256_file(destination) != old["outputs"][source]:
                raise ValueError(f"migration copy changed: {source}")
            outputs[destination.relative_to(profile.root).as_posix()] = old["outputs"][source]
        def report(name):
            files = [work / f.removeprefix(prefix + "/") for f in stage.outputs if Path(f).name==name]
            if len(files)!=1:
                raise ValueError(f"Expected one legacy report: {name}")
            return files[0]
        verify_gate(report("qor_gate.tsv"),report("timing_summary.rpt"),report("drc.rpt"))
        if (sha256_file(legacy_run)!=legacy_digest or sha256_file(proof_path)!=proof_digest
                or sha256_file(profile.config_path)!=config_digest or _stage_input_hashes(profile,stage)!=inputs
                or any(sha256_file(_safe_relative(profile.root,p,must_exist=True))!=h for p,h in original.items())
                or any(hash_artifact(profile.root,p)!=h
                       for group in (derivations, old["outputs"], old["evidence"]) for p,h in group.items())):
            raise ValueError("Inputs or evidence changed during hardware migration")
        fingerprint = stage_fingerprint(_stage_contract(profile, stage, target), inputs, {}, versions)
        _write_json(run_dir / "migration-proof.json", proof)
        _write_json(run_dir / "legacy-run.json", old)
        (run_dir / "stdout.log").write_text("Verified legacy hardware migration; synthesis was not run.\n")
        (run_dir / "stderr.log").write_text("")
        _write_json(run_dir / "command.json", {"action": "migrate-hardware", "legacy_run": str(legacy_run)})
        _write_json(run_dir / "execution.json", {"succeeded": True, "migration": True})
        return engine._complete_run(stage, run_id, "succeeded", utc_now(), target=target,
            inputs=inputs, dependencies={}, tool_versions=versions, toolchain_details=details,
            fingerprint=fingerprint, outputs=outputs)
