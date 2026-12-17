"""Reproducible project source identities for iteration and stable releases."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
from typing import Any

from .config import FlowConfig
from .fingerprint import expand_inputs, sha256_file


class ProvenanceError(ValueError):
    """Project source identity could not be established."""


def source_identity(profile: FlowConfig) -> dict[str, Any]:
    root = profile.root.resolve(strict=True)
    paths = {profile.config_path.relative_to(root).as_posix()}
    for stage in profile.stages.values():
        try:
            expanded = expand_inputs(root, stage.inputs, require_matches=False)
        except (OSError, ValueError) as exc:
            raise ProvenanceError(f"Cannot expand inputs for stage {stage.name}: {exc}") from exc
        paths.update(path.relative_to(root).as_posix() for path in expanded)
    if profile.project_descriptor is not None:
        descriptor = profile.project_descriptor
        if descriptor.ip is not None:
            from .ip_delivery import documents
            from .ip_gates import preflight
            checked = preflight(profile)
            paths.update(checked["contracts"])
            paths.update(checked["constraints"])
            paths.update(documents(profile))
            if descriptor.documentation:
                from .ip_docs import run_docs
                paths.update(run_docs(profile.config_path, "check")["inputs"])
        paths.add(descriptor.path.relative_to(root).as_posix())
        for root_name in (*descriptor.software_source_roots, *descriptor.package_source_roots,
                          *descriptor.test_source_roots):
            base = root / root_name
            if base.is_file():
                paths.add(base.relative_to(root).as_posix())
            elif base.is_dir():
                for path in base.rglob("*"):
                    if path.is_file() and not path.is_symlink():
                        paths.add(path.relative_to(root).as_posix())
    files: dict[str, str] = {}
    for relative in sorted(paths):
        path = root / relative
        if path.is_symlink():
            raise ProvenanceError(f"Project input is a symlink: {relative}")
        if path.is_file():
            files[relative] = sha256_file(path)
    source_digest = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    git_root = None
    commit = None
    status = None
    try:
        result = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                                capture_output=True, text=True, timeout=5, check=False)
        if result.returncode == 0:
            git_root = Path(result.stdout.strip()).resolve()
            head = subprocess.run(["git", "-C", str(git_root), "rev-parse", "HEAD"],
                                  capture_output=True, text=True, timeout=5, check=False)
            commit = head.stdout.strip() if head.returncode == 0 else None
            relative_root = root.relative_to(git_root).as_posix()
            dirty = subprocess.run(["git", "-C", str(git_root), "status", "--porcelain=v1",
                                    "--untracked-files=all", "--", relative_root],
                                   capture_output=True, text=True, timeout=10, check=False)
            status = dirty.stdout.splitlines() if dirty.returncode == 0 else ["unknown"]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        git_root = None
    return {
        "kind": "git+snapshot" if commit else "snapshot",
        "project_root": str(root),
        "git_root": str(git_root) if git_root else None,
        "git_commit": commit,
        "git_project_status": status,
        "snapshot_sha256": source_digest,
        "file_count": len(files),
        "files": files,
    }
