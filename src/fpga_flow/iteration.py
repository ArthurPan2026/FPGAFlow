"""Change-scoped fast iteration planning and execution."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Iterable, Mapping

from .engine import FlowEngine


class IterationError(ValueError):
    """Fast iteration plan is invalid or stale."""


def _atomic_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _state_dir(engine: FlowEngine) -> Path:
    return engine.profile.state_dir or (engine.profile.output_dir / "state")


def _safe_changed_path(root: Path, value: str) -> str:
    candidate = Path(value)
    if candidate.is_absolute():
        try:
            value = candidate.resolve(strict=False).relative_to(root.resolve(strict=True)).as_posix()
        except (OSError, ValueError) as exc:
            raise IterationError(f"Changed path escapes project root: {value}") from exc
    value = value.replace("\\", "/")
    if not value or value.startswith("/") or ".." in Path(value).parts:
        raise IterationError(f"Invalid changed path: {value!r}")
    return Path(value).as_posix()


def _git_changes(root: Path, base_revision: str | None) -> list[str]:
    root_result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, timeout=5, check=False,
    )
    if root_result.returncode:
        return []
    command = ["git", "-C", str(root), "diff", "--name-only"]
    if base_revision:
        command.append(base_revision)
    command.extend(["--", "."])
    changed = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)
    if changed.returncode:
        raise IterationError(f"Cannot compare project changes to {base_revision}: {changed.stderr.strip()}")
    untracked = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--others", "--exclude-standard", "--", "."],
        capture_output=True, text=True, timeout=20, check=False,
    )
    if untracked.returncode:
        raise IterationError(f"Cannot list untracked project files: {untracked.stderr.strip()}")
    return sorted({line.strip().replace("\\", "/") for line in (changed.stdout + "\n" + untracked.stdout).splitlines()
                   if line.strip()})


def _hash_path(root: Path, relative: str) -> str | None:
    path = root / relative
    if path.is_symlink():
        raise IterationError(f"Changed path is a symlink: {relative}")
    if not path.exists():
        return None
    if not path.is_file():
        raise IterationError(f"Changed path is not a file: {relative}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _matches(path: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(path, pattern) or Path(path).match(pattern)


def _suite_stages(engine: FlowEngine, suite: str) -> tuple[str, ...]:
    stages = engine.profile.suites.get(suite)
    if stages is None:
        raise IterationError(f"Unknown validation suite: {suite}")
    return tuple(stages)


def plan_iteration(
    engine: FlowEngine,
    *,
    changed_paths: Iterable[str] | None = None,
    base_revision: str | None = None,
    additional_stages: Iterable[str] = (),
    additional_suites: Iterable[str] = (),
    rationale: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Build a minimal, explainable plan for one functional iteration."""
    root = engine.profile.root.resolve(strict=True)
    raw_paths = list(changed_paths) if changed_paths is not None else _git_changes(root, base_revision)
    normalized = sorted({_safe_changed_path(root, path) for path in raw_paths})
    if not normalized:
        return {
            "status": "needs-change-scope", "mode": "fast", "project": engine.profile.project_name,
            "detail": "No project-local changed paths were detected. Supply changed_paths or a non-Git snapshot.",
            "commands_launched": False,
        }

    policy = dict(engine.profile.iteration_policy)
    rules = policy.get("rules", {})
    if not isinstance(rules, Mapping):
        raise IterationError("iteration.rules must be a table")
    selected_stages: set[str] = set()
    selected_suites: set[str] = set(policy.get("fast_suites", []))
    matched_rules: dict[str, list[str]] = {}
    functional_paths: set[str] = set()
    unmapped: list[str] = []

    for path in normalized:
        rule_hits = []
        for rule_name, raw_rule in rules.items():
            if not isinstance(raw_rule, Mapping):
                raise IterationError(f"iteration.rules.{rule_name} must be a table")
            patterns = raw_rule.get("paths", [])
            if not isinstance(patterns, list) or not all(isinstance(item, str) for item in patterns):
                raise IterationError(f"iteration.rules.{rule_name}.paths must be a string array")
            if any(_matches(path, pattern) for pattern in patterns):
                rule_hits.append(str(rule_name))
                selected_stages.update(raw_rule.get("stages", []))
                selected_suites.update(raw_rule.get("suites", []))
                if raw_rule.get("functional", True):
                    functional_paths.add(path)
        if rule_hits:
            matched_rules[path] = rule_hits
            continue
        direct_hits = []
        for stage_name, stage in engine.profile.stages.items():
            if stage.kind == "deploy":
                continue
            if any(_matches(path, pattern) for pattern in stage.inputs):
                direct_hits.append(stage_name)
                selected_stages.add(stage_name)
                if stage.kind in {"build", "test"}:
                    functional_paths.add(path)
                if stage.kind in {"test", "validate"}:
                    for suite, members in engine.profile.suites.items():
                        if stage_name in members:
                            selected_suites.add(suite)
        if not direct_hits:
            unmapped.append(path)
        else:
            matched_rules[path] = direct_hits

    selected_stages.update(str(item) for item in additional_stages)
    selected_suites.update(str(item) for item in additional_suites)
    for stage_name in selected_stages:
        if stage_name not in engine.profile.stages:
            raise IterationError(f"Agent plan references unknown stage: {stage_name}")
        if engine.profile.stages[stage_name].kind == "deploy":
            raise IterationError("Fast iteration plans cannot include deploy stages")
    for stage_name in tuple(selected_stages):
        stage = engine.profile.stages[stage_name]
        if stage.kind in {"test", "validate"}:
            owning_suites = [suite for suite, members in engine.profile.suites.items() if stage_name in members]
            if not owning_suites:
                raise IterationError(
                    f"Agent-selected test stage {stage_name!r} is not part of a validation suite; "
                    "add it to a suite or select an existing suite"
                )
            selected_suites.update(owning_suites)
    for suite in selected_suites:
        _suite_stages(engine, suite)

    functional_change = bool(functional_paths) or (
        bool(normalized) and not rules
        and any(Path(path).suffix.casefold() not in {".md", ".rst", ".txt", ".png", ".svg"}
                for path in normalized)
    )
    if additional_stages or additional_suites:
        functional_change = True

    if not selected_stages and not selected_suites:
        status = "needs-agent-plan" if unmapped and functional_change else "no-relevant-stage"
    elif functional_change and not selected_suites:
        status = "needs-fast-gate"
    else:
        status = "ready"

    stage_rows: dict[str, dict[str, Any]] = {}
    for stage_name in sorted(selected_stages):
        plan = engine.plan(target=engine.profile.stages[stage_name].target, stage=stage_name)
        for row in plan.get("stages", []):
            stage_rows[row["stage"]] = row
    suite_rows: dict[str, dict[str, Any]] = {}
    for suite in sorted(selected_suites):
        plan = engine.plan(suite=suite)
        for row in plan.get("stages", []):
            suite_rows[row["stage"]] = row

    input_hashes = {path: _hash_path(root, path) for path in normalized}
    identity = {
        "project_id": engine.profile.project_id,
        "manifest_sha256": hashlib.sha256(engine.profile.config_path.read_bytes()).hexdigest(),
        "mode": "fast", "base_revision": base_revision, "changed_paths": input_hashes,
        "stages": sorted(selected_stages), "suites": sorted(selected_suites),
        "target": engine.profile.default_target,
        "rationale": rationale,
    }
    plan_id = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
    result = {
        "schema_version": 1, "plan_id": plan_id, "task_id": task_id, "mode": "fast",
        "status": status, "project": engine.profile.project_name,
        "project_id": engine.profile.project_id, "project_root": str(root),
        "manifest_sha256": identity["manifest_sha256"], "base_revision": base_revision,
        "changed_paths": input_hashes, "matched_rules": matched_rules,
        "unmapped_paths": unmapped, "functional_change": functional_change,
        "build_stages": sorted(selected_stages), "validation_suites": sorted(selected_suites),
        "rationale": rationale,
        "stages": sorted({**stage_rows, **suite_rows}.values(), key=lambda item: item["stage"]),
        "skipped": [
            {"stage": name, "reason": "release_or_optional_validation_not_selected"}
            for name, item in engine.profile.stages.items()
            if item.kind in {"test", "validate"} and name not in stage_rows and name not in suite_rows
        ],
        "commands_launched": False,
    }
    state = _state_dir(engine) / "plans" / f"{plan_id}.json"
    _atomic_json(state, result)
    result["plan_path"] = str(state)
    if task_id:
        from .task_journal import TaskJournal
        TaskJournal(_state_dir(engine)).update(task_id, {
            "decisions": [{"type": "fast_plan_created", "plan_id": plan_id,
                           "status": status, "rationale": rationale}],
            "next_action": "Review the fast plan, fix any unmapped paths or missing functional gate, then execute if ready."
                          if status != "ready" else "Execute the reviewed fast plan and record its evidence.",
        }, event="fast_plan_created")
    return result


def load_plan(state_dir: str | Path, plan_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Fa-f0-9]{24}", plan_id):
        raise IterationError("Invalid plan id")
    path = Path(state_dir).expanduser().resolve() / "plans" / f"{plan_id}.json"
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise IterationError(f"Cannot read plan {plan_id}: {exc}") from exc
    if plan.get("plan_id") != plan_id or plan.get("schema_version") != 1:
        raise IterationError(f"Plan record {plan_id} is invalid")
    return plan


def execute_iteration_plan(
    engine: FlowEngine,
    plan_id: str,
    *,
    approval_id: str | None = None,
    allow_side_effects: bool = False,
) -> dict[str, Any]:
    """Recheck the plan inputs, then run only its declared build and validation steps."""
    plan = load_plan(_state_dir(engine), plan_id)
    if plan.get("status") != "ready":
        raise IterationError(f"Plan is not ready: {plan.get('status')}")
    if hashlib.sha256(engine.profile.config_path.read_bytes()).hexdigest() != plan.get("manifest_sha256"):
        raise IterationError("Project configuration changed after the iteration plan")
    root = engine.profile.root.resolve(strict=True)
    for path, expected in plan.get("changed_paths", {}).items():
        if _hash_path(root, path) != expected:
            raise IterationError(f"Changed input moved after plan creation: {path}")
    strict_mode = (engine.profile.iteration_policy.get("strict_mode") is True
                   or engine.profile.release_policy.get("strict_mode") is True)
    if strict_mode:
        from .approvals import consume_plan_approval
        try:
            consume_plan_approval(_state_dir(engine), plan_id, approval_id)
        except ValueError as exc:
            raise IterationError(str(exc)) from exc

    runs = []
    build_stages = plan.get("build_stages", [])
    for stage_name in build_stages:
        stage = engine.profile.stages[stage_name]
        if stage.kind != "build":
            continue
        runs.append(engine.build(stage_name, with_deps=True, target=stage.target,
                                 allow_side_effects=allow_side_effects))
    validations = []
    for suite in plan.get("validation_suites", []):
        validations.append(engine.validate(suite, allow_side_effects=allow_side_effects))
    passed = all(item.get("status") == "succeeded" for item in [*runs, *validations])
    result = {
        "schema_version": 1, "plan_id": plan_id, "project_id": engine.profile.project_id,
        "mode": "fast", "status": "passed" if passed else "failed",
        "functional_change": plan.get("functional_change"),
        "build_results": runs, "validation_results": validations,
        "run_ids": [stage.get("run_id") for item in [*runs, *validations]
                    for stage in item.get("stages", []) if stage.get("run_id")],
    }
    _atomic_json(_state_dir(engine) / "plans" / f"{plan_id}.result.json", result)
    task_id = plan.get("task_id")
    if task_id:
        from .task_journal import TaskJournal
        TaskJournal(_state_dir(engine)).update(task_id, {
            "run_ids": result["run_ids"],
            "acceptance": [{"mode": "fast", "plan_id": plan_id, "status": result["status"]}],
            "next_action": "Proceed to the next iteration." if passed else
                           "Inspect failed run evidence and roll back or revise the plan.",
        }, event="fast_iteration_completed")
    return result
