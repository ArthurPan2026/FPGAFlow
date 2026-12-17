"""Resolve the delivery policy and bind every IP artifact to an actual producer."""
from pathlib import PurePosixPath, PureWindowsPath
import re

from .delivery_v1 import _project_file
from .ip_gates import configured, evaluate, matrix, preflight
from .workspace import logical_path


def _relative(path):
    if (not isinstance(path, str) or not path or path == "." or "\\" in path
            or PureWindowsPath(path).anchor or ".." in PurePosixPath(path).parts
            or PurePosixPath(path).as_posix() != path or re.search(r'[\x00-\x1f:*?"<>|]', path)):
        raise ValueError(f"Expected a project-relative POSIX path: {path!r}")
    return path


def documents(profile):
    policy = profile.delivery_policy
    selected = policy.get("documents", [])
    if not isinstance(selected, list):
        raise ValueError("delivery.documents must be a list")
    result = [_relative(path) for path in selected]
    if policy.get("preset", "ip-standard") == "ip-standard" and configured(profile):
        result.append("README.md")
        if (profile.root / "README.zh-CN.md").is_file():
            result.append("README.zh-CN.md")
        result.extend(profile.project_descriptor.ip.get("contracts", {}).values())
    for path in result:
        _project_file(profile.root, _relative(path))
    return sorted(set(result))


def delivery_plan(profile):
    policy = profile.delivery_policy
    preset = policy.get("preset", "ip-standard")
    if configured(profile):
        if set(policy) - {"preset", "artifacts", "directory", "documents", "format"}:
            raise ValueError("Unknown IP delivery fields")
        if preset not in ("ip-standard", "custom") or policy.get("format", "local_bundle") != "local_bundle":
            raise ValueError("Unsupported IP delivery policy")
        _relative(policy.get("directory", "build/fpga-flow/deliveries"))
    artifacts = policy.get("artifacts", {})
    source = "delivery.artifacts"
    if not isinstance(artifacts, dict):
        raise ValueError("delivery.artifacts must be a table")
    if not artifacts and preset == "ip-standard":
        source = "workflow.bundle.artifacts"
        artifacts = dict(profile.bundle.artifacts) if profile.bundle else {}
        if not artifacts:
            source = "inferred_zip_outputs"
            artifacts = {}
            for stage in profile.stages.values():
                for path in stage.outputs:
                    if stage.kind == "build" and path.endswith(".zip"):
                        role = PurePosixPath(path).stem
                        if role in artifacts:
                            raise ValueError(f"Ambiguous ZIP output {role}. Set delivery.artifacts")
                        artifacts[role] = path
    if not artifacts and configured(profile):
        raise ValueError("Declare delivery.artifacts with explicit stage outputs")
    docs = documents(profile)
    guide = {}
    if configured(profile) and profile.project_descriptor.documentation:
        from .ip_docs import run_docs
        guide = run_docs(profile.config_path, "check")
        if guide["errors"]:
            raise ValueError(f"Documentation blocked: {guide['errors']}")
    names = {"delivery.json", "delivery.zip", "acceptance.json", "verify.py", "sha256sums", "changes.patch"}
    from .ip_verify import RIGHTS
    names.update(name.casefold() for name in RIGHTS)
    for role, value in artifacts.items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", role) or role.startswith("document."):
            raise ValueError(f"Invalid delivery role {role}")
        _relative(value)
    for path in [*artifacts.values(), *docs]:
        name = PurePosixPath(path).name.casefold()
        if (name in names or name.endswith((".", " "))
                or re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", name.split(".")[0])):
            raise ValueError(f"Reserved or duplicate delivery filename: {name}")
        names.add(name)
    return {"preset": preset, "artifacts": artifacts, "documents": docs, "source": source,
            "documentation": guide,
            "scope": "configured" if configured(profile) else "migration_preview"}


def producers(profile, policy, stages):
    result = {}
    for role, path in policy["artifacts"].items():
        matches = [name for name in stages if path in profile.stages[name].outputs]
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one release producer of {path}, got {matches}")
        result[role] = matches[0]
    return result


def evidence(engine, records, checked):
    from .engine import _evidence_status
    profile = engine.profile
    stages = {}
    values = []
    for name, rec in records.items():
        if (rec.get("status") != "succeeded" or rec.get("stage") != name
                or _evidence_status(profile.root, rec, engine.store) != "verified"):
            raise ValueError(f"Missing or invalid stage evidence: {name}")
        producer_id = rec.get("producer_run_id", rec["run_id"])
        if rec.get("cache_hit"):
            original = engine.store.read_run_record(producer_id)
            if (original.get("cache_hit") or any(original.get(k) != rec.get(k) for k in
                    ("stage", "status", "outputs", "fingerprint", "output_root"))
                    or _evidence_status(profile.root, original, engine.store) != "verified"):
                raise ValueError(f"Invalid cached producer: {name}")
        values.extend(evaluate(profile, name, rec))
        stages[name] = {"run_id": rec["run_id"], "producer_run_id": producer_id,
                        "execution": "reused" if rec.get("cache_hit") else "executed",
                        "fingerprint": rec["fingerprint"], "evidence": "verified",
                        "outputs": rec["outputs"]}
    return {"scope": "declared_requirements", "requirements": matrix(profile, checked, records, records),
            "metrics": values, "stages": stages, "review": checked}


def bind(engine, plan, result, snapshot):
    profile = engine.profile
    policy = delivery_plan(profile)
    records = {row["stage"]: row for row in result["stages"]}
    if policy != plan["delivery_plan"] or set(records) != {r["stage"] for r in plan["stages"]}:
        raise ValueError("Executed release differs from plan")
    acceptance = evidence(engine, records, preflight(profile))
    acceptance.update(plan_id=plan["plan_id"], snapshot_sha256=snapshot["snapshot_sha256"],
                      version=plan["version"], preset=policy["preset"])
    selected = {}
    pins = {}
    for role, name in producers(profile, policy, records).items():
        rec = records[name]
        path = logical_path(rec, policy["artifacts"][role])
        if path not in rec["outputs"]:
            raise ValueError(f"Missing artifact: {path}")
        selected[role] = path
        pins[role] = {"stage": name, "run_id": rec.get("producer_run_id", rec["run_id"]),
                      "fingerprint": rec["fingerprint"], "sha256": rec["outputs"][path]}
    guide = policy.get("documentation")
    if guide:
        acceptance["documentation"] = {"inputs": guide["inputs"], "warnings": guide["warnings"],
                                       "policy": guide["policy"], "engineering_signoff": "pending"}
        if guide["policy"]["embed"]:
            from .ip_docs import verify_embedded
            acceptance["documentation"]["pdf_sha256"] = verify_embedded(
                [profile.root / p for p in selected.values()], guide)
    for index, path in enumerate(policy["documents"]):
        selected[f"document.{index}"] = path
        pins[f"document.{index}"] = {"sha256": snapshot["files"][path]}
    return {"artifacts": selected, "ip_acceptance": acceptance, "pins": pins}
