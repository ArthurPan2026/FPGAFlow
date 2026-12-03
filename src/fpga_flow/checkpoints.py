"""Content-addressed checkpoints for reversible agent edits."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
from typing import Any, Iterable, Mapping

from .locking import ProjectRunLock

_MAX_FILE_BYTES = 256 * 1024 * 1024
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")


class CheckpointError(ValueError):
    """A checkpoint is invalid or cannot be safely restored."""


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_path(root: Path, relative: str) -> Path:
    rel = PurePosixPath(relative.replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise CheckpointError(f"Checkpoint path must remain inside the project: {relative!r}")
    target = root.joinpath(*rel.parts)
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise CheckpointError(f"Checkpoint path crosses a symlink: {current}")
    try:
        target.resolve(strict=False).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise CheckpointError(f"Checkpoint path escapes project root: {relative!r}") from exc
    return target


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


def _save_object(objects: Path, data: bytes) -> str:
    digest = _digest(data)
    destination = objects / digest
    if destination.is_file():
        if _digest(destination.read_bytes()) != digest:
            raise CheckpointError(f"Checkpoint object is corrupt: {digest}")
        return digest
    objects.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".object-", dir=objects)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if _digest(Path(temporary).read_bytes()) != digest:
            raise CheckpointError("Checkpoint object changed while being written")
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return digest


def _snapshot_file(path: Path, objects: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise CheckpointError(f"Refusing to checkpoint a symlink: {path}")
    if not path.exists():
        return {"exists": False, "sha256": None, "mode": None, "object": None}
    if not path.is_file():
        raise CheckpointError(f"Only regular source and configuration files can be checkpointed: {path}")
    size = path.stat().st_size
    if size > _MAX_FILE_BYTES:
        raise CheckpointError(f"File exceeds checkpoint limit ({_MAX_FILE_BYTES} bytes): {path}")
    data = path.read_bytes()
    digest = _save_object(objects, data)
    return {"exists": True, "sha256": digest, "mode": path.stat().st_mode & 0o777, "object": digest}


def _load_checkpoint(state_dir: Path, checkpoint_id: str) -> tuple[Path, dict[str, Any]]:
    if not _ID.fullmatch(checkpoint_id):
        raise CheckpointError(f"Invalid checkpoint id: {checkpoint_id!r}")
    path = state_dir / "checkpoints" / checkpoint_id / "checkpoint.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CheckpointError(f"Cannot read checkpoint {checkpoint_id}: {exc}") from exc
    if record.get("schema_version") != 1 or record.get("checkpoint_id") != checkpoint_id:
        raise CheckpointError(f"Checkpoint {checkpoint_id} has an unsupported or corrupt record")
    return path, record


def begin_checkpoint(
    project_root: str | Path,
    state_dir: str | Path,
    checkpoint_id: str,
    paths: Iterable[str],
    *,
    label: str,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Snapshot only the source/config paths owned by this agent iteration."""
    root = Path(project_root).expanduser().resolve(strict=True)
    state = Path(state_dir).expanduser().resolve()
    if not _ID.fullmatch(checkpoint_id):
        raise CheckpointError(f"Invalid checkpoint id: {checkpoint_id!r}")
    selected = tuple(dict.fromkeys(str(item).replace("\\", "/") for item in paths))
    if task_id:
        from .task_journal import TaskJournal
        TaskJournal(state).read(task_id)
    if not selected:
        raise CheckpointError("A checkpoint needs at least one declared source/config path")
    checkpoint_dir = state / "checkpoints" / checkpoint_id
    record_path = checkpoint_dir / "checkpoint.json"
    if record_path.exists():
        raise CheckpointError(f"Checkpoint id already exists: {checkpoint_id}")
    lock = ProjectRunLock(state / "locks" / f"checkpoint-{checkpoint_id}.lock",
                          action="checkpoint-create", command=None, wait=True)
    with lock:
        objects = checkpoint_dir / "objects"
        files = {}
        for relative in selected:
            target = _safe_path(root, relative)
            before = _snapshot_file(target, objects)
            files[PurePosixPath(relative).as_posix()] = {"before": before, "after": None}
        record = {
            "schema_version": 1, "checkpoint_id": checkpoint_id, "task_id": task_id,
            "label": label, "status": "open", "project_root": str(root),
            "created_at_utc": lock.metadata.get("started_at_utc"),
            "completed_at_utc": None, "passed": None, "files": files, "events": [],
        }
        _atomic_json(record_path, record)
    if task_id:
        from .task_journal import TaskJournal
        TaskJournal(state).update(task_id, {
            "checkpoints": [checkpoint_id],
            "next_action": f"Edit only the checkpointed paths, then run targeted verification ({checkpoint_id}).",
        }, event="checkpoint_started")
    return record


def complete_checkpoint(
    state_dir: str | Path,
    project_root: str | Path,
    checkpoint_id: str,
    *,
    passed: bool | None = None,
    run_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """Record agent-edited file contents after targeted verification."""
    root = Path(project_root).expanduser().resolve(strict=True)
    state = Path(state_dir).expanduser().resolve()
    record_path, record = _load_checkpoint(state, checkpoint_id)
    if record.get("status") != "open":
        raise CheckpointError(f"Checkpoint {checkpoint_id} is not open")
    if Path(record.get("project_root", "")).resolve() != root:
        raise CheckpointError("Checkpoint belongs to another project root")
    checkpoint_dir = record_path.parent
    objects = checkpoint_dir / "objects"
    for relative, entry in record["files"].items():
        entry["after"] = _snapshot_file(_safe_path(root, relative), objects)
    record["status"] = "completed"
    record["passed"] = passed
    record["run_ids"] = list(dict.fromkeys(str(item) for item in run_ids))
    record["completed_at_utc"] = __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc
    ).isoformat(timespec="seconds").replace("+00:00", "Z")
    _atomic_json(record_path, record)
    if passed:
        _atomic_json(state / "checkpoints" / "last-good.json", {
            "checkpoint_id": checkpoint_id, "project_root": str(root),
            "completed_at_utc": record["completed_at_utc"],
        })
    if record.get("task_id"):
        from .task_journal import TaskJournal
        status_text = "passed" if passed else "failed" if passed is False else "unverified"
        TaskJournal(state).update(record["task_id"], {
            "run_ids": record["run_ids"],
            "acceptance": [{"checkpoint_id": checkpoint_id, "status": status_text}],
            "next_action": "Continue with the next scoped iteration." if passed else
                           "Review failed evidence or roll back this checkpoint." if passed is False else
                           "Record the targeted verification result.",
        }, event="checkpoint_completed")
    return record


def rollback_checkpoint(
    state_dir: str | Path,
    project_root: str | Path,
    checkpoint_id: str,
) -> dict[str, Any]:
    """Restore the pre-iteration source state without overwriting later user edits."""
    root = Path(project_root).expanduser().resolve(strict=True)
    state = Path(state_dir).expanduser().resolve()
    record_path, record = _load_checkpoint(state, checkpoint_id)
    if record.get("status") != "completed":
        raise CheckpointError("Only a completed checkpoint can be rolled back")
    if Path(record.get("project_root", "")).resolve() != root:
        raise CheckpointError("Checkpoint belongs to another project root")
    conflicts: list[str] = []
    current_paths: dict[str, Path] = {}
    for relative, entry in record["files"].items():
        target = _safe_path(root, relative)
        current_paths[relative] = target
        expected = entry["after"]
        current = _snapshot_file(target, record_path.parent / "rollback-check")
        if current["exists"] != expected["exists"] or current["sha256"] != expected["sha256"]:
            conflicts.append(relative)
    if conflicts:
        result = {"status": "conflict", "checkpoint_id": checkpoint_id,
                  "conflicts": conflicts, "restored": []}
        if record.get("task_id"):
            from .task_journal import TaskJournal
            TaskJournal(state).update(record["task_id"], {
                "unverified": [f"Rollback conflict {checkpoint_id}: {', '.join(conflicts)}"],
                "next_action": "Review the preserved user edits and resolve the rollback conflict.",
            }, event="rollback_conflict")
        return result
    restored: list[str] = []
    objects = record_path.parent / "objects"
    for relative, entry in record["files"].items():
        target = current_paths[relative]
        before = entry["before"]
        if not before["exists"]:
            target.unlink(missing_ok=True)
        else:
            blob = objects / before["object"]
            data = blob.read_bytes()
            if _digest(data) != before["sha256"]:
                raise CheckpointError(f"Checkpoint object is corrupt for {relative}")
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.rollback-", dir=target.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
                if before["mode"] is not None:
                    os.chmod(target, int(before["mode"]))
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        restored.append(relative)
    result = {
        "status": "rolled_back", "checkpoint_id": checkpoint_id,
        "restored": restored, "conflicts": [],
    }
    _atomic_json(record_path.parent / f"rollback-{len(record.get('events', []))+1}.json", result)
    record.setdefault("events", []).append({"type": "rollback", "result": result})
    _atomic_json(record_path, record)
    if record.get("task_id"):
        from .task_journal import TaskJournal
        TaskJournal(state).update(record["task_id"], {
            "next_action": "Replan and rerun the targeted functional checks after rollback.",
        }, event="checkpoint_rolled_back")
    return result


def list_checkpoints(state_dir: str | Path, project_root: str | Path) -> list[dict[str, Any]]:
    state = Path(state_dir).expanduser().resolve()
    root = Path(project_root).expanduser().resolve(strict=True)
    directory = state / "checkpoints"
    records = []
    if not directory.is_dir():
        return records
    for path in sorted(directory.glob("*/checkpoint.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if Path(record.get("project_root", "")).resolve() == root:
            records.append({key: record.get(key) for key in
                            ("checkpoint_id", "task_id", "label", "status", "passed",
                             "created_at_utc", "completed_at_utc", "run_ids")})
    return records
