"""Change-scoped fast iteration planning and execution."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
from typing import Any, Iterable, Mapping

from .atomic import write_json

from .config import topological_order
from .engine import FlowEngine, _stage_contract
from .fingerprint import _safe_relative, expand_inputs, sha256_file, sha256_json


class IterationError(ValueError):
    """Fast iteration plan is invalid or stale."""


class PlanBlocked(IterationError):
    """Rejected before entering the execution path."""

    def __init__(self, blockers):
        self.blockers = blockers
        super().__init__(f"Plan not ready: {blockers}")


def _atomic_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, data, allow_nan=True)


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

    def git(*args):
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                                timeout=20, check=False)
        if result.returncode:
            raise IterationError(os.fsdecode(result.stderr).strip() or "Git change scan failed")
        return {os.fsdecode(name) for name in result.stdout.split(b"\0") if name}

    # HEAD includes index-only changes. With an unborn HEAD, the index itself
    # is the set of added files. Keep both ends of renames and UTF-8 paths.
    if base_revision and base_revision.startswith("-"):
        raise IterationError("Expected a Git revision, not an option")
    baseline = base_revision or "HEAD"
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "--quiet", "HEAD"],
                          capture_output=True, timeout=5, check=False)
    if not base_revision and head.returncode == 1:
        changed = git("ls-files", "-z", "--cached", "--", ".")
    else:
        changed = git("diff", "--relative", "--name-only", "--no-renames", "-z", baseline, "--", ".")
    return sorted(changed | git("ls-files", "-z", "--others", "--exclude-standard", "--", "."))


def _hash_path(root: Path, relative: str) -> str | None:
    path = _safe_relative(root, relative)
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





def _review_inputs(profile, names):
    """Pin local input sets and contracts, hashing shared files only once per check."""
    files, result = {}, {}
    for name in sorted(names):
        stage = profile.stages[name]
        inputs = {}
        for path in expand_inputs(profile.root, stage.inputs, require_matches=False):
            if path not in files:
                files[path] = sha256_file(path)
            inputs[path.relative_to(profile.root).as_posix()] = files[path]
        result[name] = {
            "inputs": sha256_json(inputs),
            "contract": sha256_json(_stage_contract(profile, stage, stage.target or profile.default_target)),
        }
    return result


def plan_iteration(
    engine: FlowEngine,
    *,
    changed_paths: Iterable[str] | None = None,
    base_revision: str | None = None,
    additional_stages: Iterable[str] = (),
    additional_suites: Iterable[str] = (),
    rationale: str | None = None,
    task_id: str | None = None,
    goal: str | None = None,
    limits: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a bounded goal plan. Legacy suite-union plans are intentionally retired."""
    root = engine.profile.root.resolve(strict=True)
    raw_paths = list(changed_paths) if changed_paths is not None else _git_changes(root, base_revision)
    normalized = sorted({_safe_changed_path(root, path) for path in raw_paths})
    if not normalized:
        return {
            "status": "needs-change-scope", "mode": "fast", "project": engine.profile.project_name,
            "detail": "No project-local changed paths were detected. Supply changed_paths or a non-Git snapshot.",
            "commands_launched": False,
        }

    from .decision import prepare
    return prepare(engine, normalized, goal=goal or "quick-validation", limits=limits, task_id=task_id,
                   stages=additional_stages, suites=additional_suites, rationale=rationale)


def load_plan(state_dir: str | Path, plan_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Fa-f0-9]{24}", plan_id):
        raise IterationError("Invalid plan id")
    path = Path(state_dir).expanduser().resolve() / "plans" / f"{plan_id}.json"
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise IterationError(f"Cannot read plan {plan_id}: {exc}") from exc
    if plan.get("plan_id") != plan_id or plan.get("schema_version") != 4:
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
    if allow_side_effects:
        raise IterationError("Bounded verification plans exclude deployments and side effects")
    from .decision_run import execute
    return execute(engine, plan, approval_id)
