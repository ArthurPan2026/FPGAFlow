"""Stable-point release planning and local delivery."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import difflib
from typing import Any, Mapping

from .config import ProfileError
from .delivery_v1 import create_delivery
from .engine import FlowEngine
from .provenance import source_identity


class ReleaseError(ValueError):
    """Stable release plan is incomplete or stale."""


def _state_dir(engine: FlowEngine) -> Path:
    return engine.profile.state_dir or engine.profile.output_dir / "state"


def plan_release(engine: FlowEngine, version: str, *, target: str | None = None,
                 include_optional: bool = False, task_id: str | None = None,
                 preview: bool = False) -> dict[str, Any]:
    if engine.profile.project_descriptor is None or engine.profile.project_manifest_schema_version != 2:
        raise ReleaseError("Stable releases require fpga-project.toml schema_version=2")
    if not version or not version.strip():
        raise ReleaseError("Release version must be non-empty")
    policy = dict(engine.profile.release_policy)
    from .ip_gates import configured, matrix, preflight
    ip = configured(engine.profile)
    if ip:
        target = target or engine.profile.default_target
        if version != engine.profile.project_descriptor.project_version:
            raise ReleaseError("Release version must match project.version")
    required = policy.get("required_suites", [])
    optional = policy.get("optional_suites", [])
    required_stages = policy.get("required_stages", [])
    if not all(isinstance(items, list) and all(isinstance(item, str) for item in items)
               for items in (required, optional, required_stages)):
        raise ReleaseError("Release gates must be string arrays")
    unknown = sorted((set(required) | set(optional)) - set(engine.profile.suites))
    if unknown:
        raise ReleaseError(f"Release policy references unknown suites: {unknown}")
    unknown_stages = sorted(set(required_stages) - set(engine.profile.stages))
    if unknown_stages:
        raise ReleaseError(f"Release policy references unknown stages: {unknown_stages}")
    if any(engine.profile.stages[name].kind == "deploy" for name in required_stages):
        raise ReleaseError("Release gates cannot include deployment stages")
    build_stages = [
        name for name, stage in engine.profile.stages.items()
        if stage.kind == "build" and (target is None or stage.target is None or stage.target == target)
    ]
    if not build_stages and not required_stages and not required:
        return {
            "status": "needs-release-configuration",
            "project": engine.profile.project_name,
            "blockers": [{"code": "no_release_stages", "detail": "Configure build stages or required release gates."}],
            "commands_launched": False,
        }
    delivery = dict(engine.profile.delivery_policy)
    artifacts = dict(delivery.get("artifacts", {}))
    if ip:
        from .ip_delivery import delivery_plan, producers
        delivery_spec = delivery_plan(engine.profile)
        artifacts = delivery_spec["artifacts"]
    if not artifacts and engine.profile.bundle is not None:
        artifacts = dict(engine.profile.bundle.artifacts)
    if not artifacts:
        return {
            "status": "needs-release-configuration",
            "project": engine.profile.project_name,
            "blockers": [{"code": "no_delivery_artifacts", "detail": "Configure delivery.artifacts or bundle.artifacts."}],
            "commands_launched": False,
        }
    from pathlib import PurePosixPath
    if not all(isinstance(name, str) and name and isinstance(value, str)
               and not PurePosixPath(value.replace("\\", "/")).is_absolute()
               and ".." not in PurePosixPath(value.replace("\\", "/")).parts
               for name, value in artifacts.items()):
        raise ReleaseError("Delivery artifact paths must stay inside the project root")
    directory_value = str(delivery.get("directory", "build/fpga-flow/deliveries")).replace("\\", "/")
    if PurePosixPath(directory_value).is_absolute() or ".." in PurePosixPath(directory_value).parts:
        raise ReleaseError("Delivery directory must stay inside the project root")
    if task_id:
        from .task_journal import TaskJournal
        TaskJournal(_state_dir(engine)).read(task_id)

    selected_suites = list(required) + (list(optional) if include_optional else [])
    selected_stages = set(build_stages) | set(required_stages)
    rows: dict[str, dict[str, Any]] = {}
    for stage_name in sorted(selected_stages):
        plan = engine.plan(target=target, stage=stage_name)
        for item in plan.get("stages", []):
            rows[item["stage"]] = item
    for suite in selected_suites:
        plan = engine.plan(target=target, suite=suite)
        for item in plan.get("stages", []):
            rows[item["stage"]] = item

    provenance = source_identity(engine.profile)
    manifest_hash = hashlib.sha256(engine.profile.config_path.read_bytes()).hexdigest()
    identity = {
        "project_id": engine.profile.project_id,
        "manifest_sha256": manifest_hash,
        "source_identity": {key: provenance.get(key) for key in
                            ("kind", "git_commit", "snapshot_sha256", "file_count")},
        "version": version.strip(), "target": target or engine.profile.default_target,
        "task_id": task_id,
        "build_stages": sorted(selected_stages), "required_suites": list(required),
        "optional_suites": list(optional), "include_optional": include_optional,
    }
    plan_id = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                        ensure_ascii=False).encode()).hexdigest()[:24]
    result = {
        "schema_version": 1, "plan_id": plan_id, "mode": "release",
        "status": "ready", "project": engine.profile.project_name,
        "project_id": engine.profile.project_id, "project_root": str(engine.profile.root),
        "version": version.strip(), "target": identity["target"], "task_id": task_id,
        "source_identity": provenance, "manifest_sha256": manifest_hash,
        "build_stages": sorted(selected_stages), "required_suites": list(required),
        "optional_suites": list(optional), "include_optional": include_optional,
        "delivery_artifacts": artifacts,
        "stages": sorted(rows.values(), key=lambda item: item["stage"]),
        "skipped_optional_suites": [] if include_optional else list(optional),
        "commands_launched": False,
    }
    if ip:
        if any(engine.profile.stages[name].kind == "deploy" for name in rows):
            raise ReleaseError("IP delivery cannot depend on deployment")
        result["ip_acceptance"] = matrix(engine.profile, preflight(engine.profile), rows)
        result["delivery_plan"] = delivery_spec
        result["producers"] = producers(engine.profile, delivery_spec, rows)
    if preview:
        return result
    plan_path = _state_dir(engine) / "plans" / f"{plan_id}.json"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                         encoding="utf-8")
    result["plan_path"] = str(plan_path)
    if task_id:
        from .task_journal import TaskJournal
        TaskJournal(_state_dir(engine)).update(task_id, {
            "decisions": [{"type": "release_plan_created", "plan_id": plan_id, "version": version.strip(),
                           "include_optional": include_optional}],
            "next_action": "Review required and optional release gates before executing this plan.",
        }, event="release_plan_created")
    return result


def _project_patch(engine: FlowEngine) -> str | None:
    """Return a source-only patch scoped to the project and excluding Flow outputs/state."""
    root = engine.profile.root.resolve(strict=True)
    try:
        git_root_result = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                                         capture_output=True, text=True, timeout=5, check=False)
        if git_root_result.returncode != 0:
            return None
        git_root = Path(git_root_result.stdout.strip()).resolve(strict=True)
        project_prefix = root.relative_to(git_root).as_posix()
        pathspec = [] if project_prefix == "." else [f":(literal){project_prefix}"]
        tracked_names = subprocess.run(["git", "-C", str(git_root), "diff", "--name-only", "-z", "HEAD", "--", *pathspec],
                                       capture_output=True, timeout=30, check=False)
        untracked_names = subprocess.run(["git", "-C", str(git_root), "ls-files", "--others", "--exclude-standard", "-z", "--", *pathspec],
                                         capture_output=True, timeout=30, check=False)
        if tracked_names.returncode != 0 or untracked_names.returncode != 0:
            return None
        output_roots = set()
        configured_output = getattr(engine.profile, "output_dir", None)
        if configured_output is not None:
            try:
                output_roots.add(Path(configured_output).resolve(strict=False).relative_to(root).as_posix())
            except ValueError:
                pass
        configured_state = getattr(engine.profile, "state_dir", None)
        if configured_state is not None:
            try:
                output_roots.add(Path(configured_state).resolve(strict=False).relative_to(root).as_posix())
            except ValueError:
                pass
        tracked_set = {item.decode("utf-8", errors="surrogateescape")
                       for item in tracked_names.stdout.split(b"\0") if item}
        untracked_set = {item.decode("utf-8", errors="surrogateescape")
                         for item in untracked_names.stdout.split(b"\0") if item}
        all_names = sorted(tracked_set | untracked_set)
        parts: list[str] = []
        for relative in all_names:
            if project_prefix != ".":
                if relative == project_prefix:
                    project_relative = "."
                elif relative.startswith(project_prefix + "/"):
                    project_relative = relative[len(project_prefix) + 1:]
                else:
                    continue
            else:
                project_relative = relative
            if any(project_relative == output or project_relative.startswith(output.rstrip("/") + "/")
                   for output in output_roots if output and output != "."):
                continue
            if relative in tracked_set:
                diff = subprocess.run(["git", "-C", str(git_root), "diff", "--binary", "HEAD", "--",
                                       f":(literal){relative}"], capture_output=True, timeout=30, check=False)
                if diff.returncode not in {0, 1}:
                    return None
                parts.append(diff.stdout.decode("utf-8", errors="replace"))
            elif relative in untracked_set:
                source = git_root / relative
                if not source.is_file() or source.is_symlink():
                    continue
                try:
                    text = source.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                lines = text.splitlines(keepends=True)
                if text and not text.endswith("\n"):
                    lines[-1] += "\n"
                parts.extend(difflib.unified_diff([], lines, fromfile="/dev/null",
                                                  tofile="b/" + relative, lineterm="\n"))
        return "".join(parts)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _task_checkpoint_patch(engine: FlowEngine, task_id: str) -> tuple[str | None, str | None]:
    """Create a text patch against task checkpoint baselines for non-Git projects."""
    from pathlib import PurePosixPath
    from .task_journal import TaskJournal
    root = engine.profile.root.resolve(strict=True)
    state_dir = _state_dir(engine)
    try:
        task = TaskJournal(state_dir).read(task_id)
    except ValueError as exc:
        return None, f"task journal is unavailable: {exc}"
    baselines: dict[str, dict[str, Any]] = {}
    for checkpoint_id in dict.fromkeys(task.get("checkpoints", [])):
        if not isinstance(checkpoint_id, str):
            continue
        checkpoint_path = state_dir / "checkpoints" / checkpoint_id / "checkpoint.json"
        try:
            checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if checkpoint.get("project_root") != str(root) or checkpoint.get("status") != "completed":
            continue
        for relative, entry in checkpoint.get("files", {}).items():
            record = baselines.setdefault(relative, {
                "before": dict(entry.get("before", {})), "before_checkpoint_id": checkpoint_id,
            })
            record["after"] = dict(entry.get("after", {})) if isinstance(entry.get("after"), dict) else None
            record["after_checkpoint_id"] = checkpoint_id
    if not baselines:
        return None, "no completed task checkpoint baseline is available"
    objects_root = state_dir / "checkpoints"
    patch_parts: list[str] = []
    binary_changes: list[str] = []
    changed_since_checkpoint: list[str] = []
    for relative, baseline in sorted(baselines.items()):
        rel = PurePosixPath(relative)
        if rel.is_absolute() or ".." in rel.parts or not rel.parts:
            continue
        after_record = baseline.get("after")
        if not isinstance(after_record, dict):
            return None, f"task checkpoint has no completed after-state for {relative}"
        target = root.joinpath(*rel.parts)
        current = root
        for part in rel.parts:
            current = current / part
            if current.is_symlink():
                raise ReleaseError(f"Checkpoint patch path crosses a symlink: {relative}")
        if target.exists() and not target.is_file():
            raise ReleaseError(f"Checkpoint patch path is not a regular file: {relative}")
        after_exists = target.is_file()
        after_bytes = target.read_bytes() if after_exists else b""
        after_digest = hashlib.sha256(after_bytes).hexdigest() if after_exists else None
        if after_exists != bool(after_record.get("exists")) or after_digest != after_record.get("sha256"):
            changed_since_checkpoint.append(relative)
            continue
        before_record = baseline["before"]
        before_exists = bool(before_record.get("exists"))
        before_bytes = b""
        if before_exists:
            checkpoint_id = str(baseline.get("before_checkpoint_id", ""))
            object_hash = before_record.get("object")
            if not isinstance(object_hash, str):
                raise ReleaseError(f"Checkpoint object is missing for {relative}")
            object_path = objects_root / checkpoint_id / "objects" / object_hash
            before_bytes = object_path.read_bytes()
            if hashlib.sha256(before_bytes).hexdigest() != before_record.get("sha256"):
                raise ReleaseError(f"Checkpoint object hash mismatch for {relative}")
        if before_exists == after_exists and hashlib.sha256(before_bytes).digest() == hashlib.sha256(after_bytes).digest():
            continue
        try:
            before_text = before_bytes.decode("utf-8")
            after_text = after_bytes.decode("utf-8")
        except UnicodeDecodeError:
            binary_changes.append(relative)
            continue
        from_name = f"a/{relative}" if before_exists else "/dev/null"
        to_name = f"b/{relative}" if after_exists else "/dev/null"
        diff = list(difflib.unified_diff(before_text.splitlines(keepends=True), after_text.splitlines(keepends=True),
                                         fromfile=from_name, tofile=to_name, lineterm="\n"))
        if diff:
            patch_parts.append(f"diff --git a/{relative} b/{relative}\n")
            patch_parts.extend(diff)
            if not patch_parts[-1].endswith("\n"):
                patch_parts[-1] += "\n"
    if changed_since_checkpoint:
        return None, "project files changed after their task checkpoint: " + ", ".join(changed_since_checkpoint)
    if binary_changes:
        return None, "checkpoint patch contains binary source changes: " + ", ".join(binary_changes)
    return "".join(patch_parts), None


def execute_release_plan(engine: FlowEngine, plan_id: str, *, approval_id: str | None = None,
                         allow_side_effects: bool = False, force: bool = False) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Fa-f0-9]{24}", plan_id):
        raise ReleaseError("Invalid release plan id")
    path = _state_dir(engine) / "plans" / f"{plan_id}.json"
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReleaseError(f"Cannot read release plan: {exc}") from exc
    if plan.get("plan_id") != plan_id or plan.get("mode") != "release":
        raise ReleaseError("Release plan record is invalid")
    if plan.get("status") != "ready":
        raise ReleaseError(f"Release plan is not ready: {plan.get('status')}")
    if hashlib.sha256(engine.profile.config_path.read_bytes()).hexdigest() != plan.get("manifest_sha256"):
        raise ReleaseError("Project config changed after release planning")
    current_source = source_identity(engine.profile)
    old_source = plan.get("source_identity", {})
    if current_source.get("snapshot_sha256") != old_source.get("snapshot_sha256"):
        raise ReleaseError("Project inputs changed after release planning")
    from .ip_gates import configured
    ip = configured(engine.profile)
    if ip:
        expected = plan_release(engine, plan["version"], target=plan.get("target"),
                                include_optional=plan["include_optional"], task_id=plan.get("task_id"),
                                preview=True)
        if expected.get("plan_id") != plan_id:
            raise ReleaseError("Release identity no longer matches")
        plan = expected
    if engine.profile.iteration_policy.get("strict_mode") is True or engine.profile.release_policy.get("strict_mode") is True:
        from .approvals import consume_plan_approval
        try:
            consume_plan_approval(_state_dir(engine), plan_id, approval_id)
        except ValueError as exc:
            raise ReleaseError(str(exc)) from exc

    from .authority import authorized
    with authorized(engine, plan):
        result = engine.release(target=plan.get("target"),
                                include_optional=bool(plan.get("include_optional", False)),
                                allow_side_effects=allow_side_effects, force=force)
    successful = result.get("status") == "succeeded"
    if not successful:
        return {"status": "failed", "plan_id": plan_id, "release": result, "delivery": None}
    run_ids = [
        stage.get("run_id")
        for stage in result.get("stages", [])
        if isinstance(stage, Mapping) and stage.get("run_id")
    ]
    gates = [
        {"stage": stage.get("stage"), "status": stage.get("status"),
         "cache_hit": stage.get("cache_hit"), "run_id": stage.get("run_id"),
         "tool_versions": dict(stage.get("tool_versions", {}))}
        for stage in result.get("stages", []) if isinstance(stage, Mapping)
    ]
    used_tool_versions: dict[str, str] = {}
    for stage in result.get("stages", []):
        if isinstance(stage, Mapping) and isinstance(stage.get("tool_versions"), Mapping):
            used_tool_versions.update({str(name): str(version)
                                       for name, version in stage["tool_versions"].items()})
    extra = {}
    if ip:
        from .ip_delivery import bind
        if source_identity(engine.profile)["snapshot_sha256"] != current_source["snapshot_sha256"]:
            raise ReleaseError("Project changed during release")
        extra = bind(engine, plan, result, current_source)
    patch_text = None if ip else _project_patch(engine)
    patch_reason = None
    if ip:
        patch_reason = "IP deliveries contain only selected artifacts and evidence"
    elif patch_text is None and plan.get("task_id"):
        patch_text, patch_reason = _task_checkpoint_patch(engine, str(plan["task_id"]))
    elif patch_text is None:
        patch_reason = "project has no Git baseline and the release plan has no linked task checkpoint"
    delivery = create_delivery(
        engine.profile, version=plan["version"], source_identity=current_source,
        run_ids=run_ids, gate_results=gates, toolchain_versions=used_tool_versions,
        target=plan.get("target"), patch_text=patch_text,
        patch_unavailable_reason=patch_reason,
        **extra,
    )
    final = {"status": "released", "plan_id": plan_id, "release": result, "delivery": delivery}
    result_path = _state_dir(engine) / "plans" / f"{plan_id}.result.json"
    result_path.write_text(json.dumps(final, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                           encoding="utf-8")
    task_id = plan.get("task_id")
    if task_id:
        from .task_journal import TaskJournal
        TaskJournal(_state_dir(engine)).update(task_id, {
            "run_ids": run_ids,
            "acceptance": [{"mode": "release", "plan_id": plan_id, "status": final["status"]}],
            "delivery_id": delivery.get("delivery_id"),
            "next_action": "Review delivery.json, checksums and the local bundle before sharing."
                           if final["status"] == "released" else "Review failed release gate evidence.",
        }, event="release_completed")
    return final
