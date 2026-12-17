"""Reusable engineering guidance and project-local skill installation."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import tomllib

from .locking import ProjectRunLock
from .project import host_state_root
from .task_journal import _atomic_json

_DATA = Path(__file__).parent / "knowledge_data"
_NAME = "fpga-flow-ip"
_ALIASES = {
    "axi4_stream": "stream", "axis": "axi4_stream", "async_fifo": "asynchronous_fifo",
    "fifo": "buffers", "cdc": "multiple_clocks", "clocks": "multiple_clocks",
    "ps_driver": "firmware", "measurement": "counters",
    "axi_lite": "axi4_lite", "board_verified": "board", "i2s": "audio",
}
_FIELDS = ("title", "kind", "stage", "features")
_SEARCH_TERMS = {
    "asynchronous_fifo": "async fifo 异步队列", "stream": "axi4-stream axis",
    "multiple_clocks": "cdc 时钟域 跨域", "timing": "时序", "reset": "复位",
    "runtime_configuration": "动态配置", "cache": "缓存", "board": "实板",
    "formal": "形式化", "counters": "计数器", "packaging": "ip package 封装",
    "audio": "音频", "video": "视频", "release": "发布", "axi4_lite": "axi-lite axil",
}


def _validate(data: dict) -> dict:
    if not isinstance(data, dict) or not data:
        raise ValueError("Empty engineering guidance")
    for key, row in data.items():
        if not re.fullmatch("[A-Z]+-[0-9]{3}", key) or not isinstance(row, dict):
            raise ValueError(f"Invalid knowledge key {key}")
        unknown = set(row) - {*_FIELDS, "principle", "when", "check", "boundary", "requires"}
        if unknown:
            raise ValueError(f"{key}: unsupported fields {sorted(unknown)}")
        for name in ("title", "kind", "stage", "principle", "when", "check", "boundary"):
            if not isinstance(row.get(name), str) or not row[name].strip():
                raise ValueError(f"{key}: invalid {name}")
        if row["kind"] not in {"decision", "diagnosis", "pattern"} or row["stage"] not in {
            "architecture", "verification", "board", "implementation", "delivery"
        }:
            raise ValueError(f"{key}: invalid classification")
        tags = row.get("features")
        if not isinstance(tags, list) or not tags or not all(
            isinstance(tag, str) and re.fullmatch("[a-z][a-z0-9_]*", tag) for tag in tags
        ) or len(set(tags)) != len(tags):
            raise ValueError(f"{key}: invalid feature tags")
        required = row.get("requires", [])
        if (not isinstance(required, list) or any(tag not in tags for tag in required)
                or len(set(required)) != len(required)):
            raise ValueError(f"{key}: requires must select unique feature tags")
    return data


def _store() -> Path:
    return _safe_path(host_state_root(), Path("knowledge") / "guidance.json")


def _read() -> tuple[dict, dict]:
    bundled = _validate(tomllib.loads((_DATA / "cases.toml").read_text(encoding="utf-8")))
    store = _store()
    local = _validate(json.loads(store.read_bytes())) if store.exists() else {}
    collisions = [key for key in local.keys() & bundled.keys() if local[key] != bundled[key]]
    if collisions:
        raise ValueError(f"Local IDs conflict with bundled guidance in {store}: {sorted(collisions)}")
    return bundled, local


def _digest(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def contribute(path: Path, *, apply=False, replace=None) -> dict:
    """Preview or persist one reviewed, reusable entry. Never copy raw notes or comments."""
    candidate = _validate(tomllib.loads(path.read_text(encoding="utf-8-sig")))
    if len(candidate) != 1:
        raise ValueError("Submit one engineering principle at a time")
    key, row = next(iter(candidate.items()))
    store = _store()

    def process():
        bundled, local = _read()
        data = bundled | local
        result = {"id": key, "item": row, "path": str(store), "sha256": _digest(row)}
        if data.get(key) == row:
            return {**result, "status": "unchanged"}
        if key in bundled:
            raise ValueError(f"Cannot overwrite bundled {key}. Submit a source revision or a distinct rule")
        for other, record in data.items():
            if key != other and any(_normalize(row[field]) == _normalize(record[field])
                                    for field in ("title", "principle")):
                raise ValueError(f"Review existing guidance {other} first")
        expected = _digest(local[key]) if key in local else None
        if not apply:
            return {**result, "status": "preview", "previous_sha256": expected}
        if expected != replace:
            raise ValueError("Local entry changed or already exists. Preview and use --replace with previous_sha256")
        _atomic_json(store, {**local, key: row})
        return {**result, "status": "updated" if expected else "added"}

    if not apply:
        return process()
    lock = _safe_path(host_state_root(), Path("knowledge") / "write.lock")
    with ProjectRunLock(lock, action="knowledge-contribute", wait=True):
        return process()


def _normalize(value: str) -> str:
    return re.sub(r"[-_\s]+", " ", value.casefold()).strip()


def query(action: str, term: str = "", features: list[str] | None = None) -> dict:
    """Return recommendations only when all declared prerequisites hold."""
    bundled, local = _read()
    data = bundled | local
    if action == "audit":
        return {"status": "pass", "count": len(data), "scope": "reusable_guidance",
                "bundled_count": len(bundled), "local_count": len(local), "local_path": str(_store()),
                "by_stage": {stage: sum(row["stage"] == stage for row in data.values())
                             for stage in sorted({row["stage"] for row in data.values()})},
                "feature_tags": sorted({t for row in data.values() for t in row["features"]})}
    if action == "show":
        key = term.strip().upper()
        if key not in data:
            raise ValueError(f"Unknown knowledge ID {key}")
        return {"status": "pass", "origin": "bundled" if key in bundled else "local",
                "sha256": _digest(data[key]), "item": {"id": key, **data[key]}}
    if action not in {"list", "search", "recommend"}:
        raise ValueError(f"Unknown knowledge action {action}")
    words = _normalize(term).split()
    if action == "search" and not words:
        raise ValueError("Provide a non-empty search term")
    tags = {tag.lower().replace("-", "_") for tag in features or []}
    tags |= {_ALIASES[tag] for tag in tags if tag in _ALIASES}
    if "axi4_stream" in tags:
        tags.add("stream")
    matches = []
    for key, row in data.items():
        item = {"id": key, "origin": "bundled" if key in bundled else "local",
                **{field: row[field] for field in _FIELDS}}
        if "requires" in row:
            item["requires"] = row["requires"]
        if action == "search":
            terms = [key, *row["features"], *(_SEARCH_TERMS.get(f, "") for f in row["features"])]
            terms.extend(str(value) for value in row.values())
            haystack = _normalize(" ".join(terms))
            if not all(word in haystack for word in words):
                continue
        if action == "recommend":
            applicable = tags.intersection(row["features"])
            if not applicable or not tags.issuperset(row.get("requires", [])):
                continue
            item.update(matched=sorted(applicable), principle=row["principle"],
                        when=row["when"], boundary=row["boundary"])
        matches.append(item)
    matches.sort(key=lambda item: (-len(item.get("matched", [])), item["id"]))
    return {"status": "pass", "count": len(matches), "items": matches}


def _files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in folder.rglob("*") if p.is_file() and p.suffix in {".md", ".drawio", ".json", ".svg", ".txt"}}


def _safe_path(root: Path, relative: Path) -> Path:
    current = root
    for part in relative.parts:
        current /= part
        if current.is_symlink() or current.is_junction():
            raise ValueError(f"Refusing linked data path {current}")
    return current


def skill(action: str, destination: Path | None = None) -> dict:
    """Install a bundled skill without modifying an existing or edited folder."""
    if action == "list":
        return {"status": "pass", "items": [_NAME]}
    if action not in {"info", "install", "doctor"}:
        raise ValueError(f"Unknown skill action {action}")
    contents = _files(_DATA / _NAME)
    if "SKILL.md" not in contents or not any(name.startswith("references/") for name in contents):
        raise ValueError("Missing IP skill data in the installation")
    root = Path(destination or Path.cwd()).resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Expected a project directory at {root}")
    target = _safe_path(root, Path(".agents") / "skills" / _NAME)
    result = {"status": "pass", "name": _NAME, "path": str(target),
              "files": {p: hashlib.sha256(content).hexdigest() for p, content in sorted(contents.items())}}
    if action == "info":
        return result
    changed = []
    for key, content in contents.items():
        file = _safe_path(target, Path(key))
        if not file.is_file() or file.read_bytes() != content:
            changed.append(key)
    if not changed:
        return {**result, "installed": True, "created": False}
    if action == "doctor":
        return {**result, "status": "blocked", "installed": False, "missing_or_modified": sorted(changed)}
    if target.exists():
        raise ValueError(f"Existing skill differs from packaged files. Preserving {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".fpga-flow-ip-", dir=target.parent))
    try:
        for key, content in contents.items():
            out = staging / key
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(content)
        os.rename(staging, target)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return {**result, "installed": True, "created": True}
