"""Persistent Agent task records and portable handoff exports."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping
import uuid

from .locking import ProjectRunLock


class TaskJournalError(ValueError):
    """Task state is invalid or unavailable."""


_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_ALLOWED_FIELDS = {
    "goal", "project_root", "project_id", "mode", "status", "source_identity",
    "decisions", "next_action", "checkpoints", "run_ids", "unverified",
    "acceptance", "delivery_id", "owner_agent",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _atomic_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class TaskJournal:
    """Store Agent decisions outside project source trees."""

    def __init__(self, state_dir: str | Path):
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.root = self.state_dir / "tasks"

    def _path(self, task_id: str) -> Path:
        if not _TASK_ID.fullmatch(task_id):
            raise TaskJournalError(f"Invalid task id: {task_id!r}")
        return self.root / f"{task_id}.json"

    def create(self, goal: str, project_root: str | Path, *, project_id: str | None = None,
               mode: str = "fast", source_identity: Mapping[str, Any] | None = None,
               owner_agent: str | None = None) -> dict[str, Any]:
        if mode not in {"fast", "release"}:
            raise TaskJournalError("mode must be 'fast' or 'release'")
        task_id = uuid.uuid4().hex
        path = self._path(task_id)
        lock = ProjectRunLock(self.root / "locks" / f"{task_id}.lock",
                              action="task-create", command=None, wait=True)
        with lock:
            record = {
                "schema_version": 1, "task_id": task_id,
                "created_at_utc": utc_now(), "updated_at_utc": utc_now(),
                "goal": goal.strip(),
                "project_root": str(Path(project_root).expanduser().resolve(strict=True)),
                "project_id": project_id, "mode": mode, "status": "active",
                "owner_agent": owner_agent, "source_identity": dict(source_identity or {}),
                "decisions": [], "checkpoints": [], "run_ids": [], "unverified": [],
                "acceptance": [], "next_action": None,
                "events": [{"at_utc": utc_now(), "type": "task_created"}],
            }
            _atomic_json(path, record)
        return record

    def read(self, task_id: str) -> dict[str, Any]:
        path = self._path(task_id)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TaskJournalError(f"Cannot read task {task_id}: {exc}") from exc
        if record.get("schema_version") != 1 or record.get("task_id") != task_id:
            raise TaskJournalError(f"Task record {task_id} is invalid")
        return record

    def update(self, task_id: str, updates: Mapping[str, Any], *, event: str = "task_updated") -> dict[str, Any]:
        unknown = set(updates) - _ALLOWED_FIELDS
        if unknown:
            raise TaskJournalError(f"Unsupported task fields: {', '.join(sorted(unknown))}")
        path = self._path(task_id)
        lock = ProjectRunLock(self.root / "locks" / f"{task_id}.lock",
                              action="task-update", command=None, wait=True)
        with lock:
            record = self.read(task_id)
            for key, value in updates.items():
                if key in {"decisions", "checkpoints", "run_ids", "unverified", "acceptance"}:
                    old = record.get(key, [])
                    if not isinstance(old, list):
                        old = []
                    additions = value if isinstance(value, list) else [value]
                    record[key] = [*old, *additions]
                else:
                    record[key] = value
            record["updated_at_utc"] = utc_now()
            record.setdefault("events", []).append({"at_utc": utc_now(), "type": event})
            _atomic_json(path, record)
            return record

    def export_handoff(self, task_id: str, *, format: str = "both") -> dict[str, Any]:
        if format not in {"json", "markdown", "both"}:
            raise TaskJournalError("format must be json, markdown, or both")
        record = self.read(task_id)
        destination = self.root / "handoffs"
        destination.mkdir(parents=True, exist_ok=True)
        outputs: dict[str, str] = {}
        if format in {"json", "both"}:
            target = destination / f"{task_id}.json"
            _atomic_json(target, record)
            outputs["json"] = str(target)
        if format in {"markdown", "both"}:
            lines = [
                f"# FPGAFlow handoff {task_id}", "",
                f"- Goal: {record.get('goal', '')}",
                f"- Project: {record.get('project_id') or record.get('project_root')}",
                f"- Mode: {record.get('mode')}",
                f"- Status: {record.get('status')}",
                f"- Updated: {record.get('updated_at_utc')}", "",
                "## Source identity", "",
                json.dumps(record.get("source_identity", {}), ensure_ascii=False, indent=2), "",
                "## Decisions", "",
            ]
            decisions = record.get("decisions", [])
            lines.extend([f"- {item}" for item in decisions] or ["- None recorded"])
            lines.append("")
            for heading, key in (
                ("Checkpoints", "checkpoints"), ("Runs", "run_ids"),
                ("Acceptance", "acceptance"), ("Unverified", "unverified"),
            ):
                lines.extend([f"## {heading}", ""])
                values = record.get(key, [])
                lines.extend([f"- {item}" for item in values] or ["- None recorded"])
                lines.append("")
            lines.extend(["## Next action", "", str(record.get("next_action") or "None recorded")])
            target = destination / f"{task_id}.md"
            temporary = target.with_suffix(".md.tmp")
            temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(temporary, target)
            outputs["markdown"] = str(target)
        return {"task_id": task_id, "outputs": outputs, "record": record}
