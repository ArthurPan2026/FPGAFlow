"""Human-issued one-time approvals for strict plan execution."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from .locking import ProjectRunLock


class ApprovalError(ValueError):
    """A strict execution plan lacks a valid human authorization."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _json_digest(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def _atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def issue_plan_approval(state_dir: str | Path, plan_id: str, typed_confirmation: str,
                        *, actor: str | None = None, ttl_minutes: int = 15) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Fa-f0-9]{24}", plan_id):
        raise ApprovalError("Invalid plan id")
    if typed_confirmation != f"AUTHORIZE {plan_id}":
        raise ApprovalError("Typed confirmation does not match this plan id")
    if ttl_minutes < 1 or ttl_minutes > 60:
        raise ApprovalError("Approval lifetime must be between 1 and 60 minutes")
    root = Path(state_dir).expanduser().resolve()
    plan_path = root / "plans" / f"{plan_id}.json"
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ApprovalError(f"Cannot read plan {plan_id}: {exc}") from exc
    if plan.get("plan_id") != plan_id:
        raise ApprovalError("Plan record id does not match")
    approval_id = secrets.token_urlsafe(32)
    issued = _utc_now()
    record = {
        "schema_version": 1, "approval_id": approval_id, "plan_id": plan_id,
        "plan_sha256": _json_digest(plan), "actor": actor or os.environ.get("USER") or os.environ.get("USERNAME") or "unknown",
        "issued_at_utc": issued.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "expires_at_utc": (issued + timedelta(minutes=ttl_minutes)).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "status": "approved",
    }
    _atomic(root / "approvals" / f"{plan_id}.json", record)
    return record


def consume_plan_approval(state_dir: str | Path, plan_id: str, approval_id: str | None) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Fa-f0-9]{24}", plan_id):
        raise ApprovalError("Invalid plan id")
    if not approval_id:
        raise ApprovalError("Strict mode requires a one-time approval id")
    root = Path(state_dir).expanduser().resolve()
    approval_path = root / "approvals" / f"{plan_id}.json"
    lock = ProjectRunLock(root / "locks" / f"approval-{plan_id}.lock",
                          action="consume-approval", command=None, wait=True)
    with lock:
        try:
            approval = json.loads(approval_path.read_text(encoding="utf-8"))
            plan = json.loads((root / "plans" / f"{plan_id}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ApprovalError(f"No valid approval exists for plan {plan_id}") from exc
        if approval.get("approval_id") != approval_id or approval.get("plan_id") != plan_id:
            raise ApprovalError("Approval id does not match this plan")
        if approval.get("status") != "approved":
            raise ApprovalError("Approval has already been consumed or revoked")
        if approval.get("plan_sha256") != _json_digest(plan):
            raise ApprovalError("Plan changed after approval")
        expires = datetime.fromisoformat(str(approval.get("expires_at_utc", "")).replace("Z", "+00:00"))
        if expires <= _utc_now():
            raise ApprovalError("Plan approval has expired")
        approval["status"] = "consumed"
        approval["consumed_at_utc"] = _utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")
        _atomic(approval_path, approval)
        return approval
