"""Local delivery bundles with reproducible manifests and checksums."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import zipfile
from typing import Any, Mapping

from .config import FlowConfig


class DeliveryError(ValueError):
    """Delivery package cannot be created safely."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _project_file(root: Path, value: str) -> Path:
    relative = PurePosixPath(value.replace("\\", "/"))
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise DeliveryError(f"Artifact path must remain inside project: {value!r}")
    target = root.joinpath(*relative.parts)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise DeliveryError(f"Artifact path crosses a symlink: {current}")
    try:
        resolved = target.resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise DeliveryError(f"Artifact is missing or outside project: {value}") from exc
    if not resolved.is_file():
        raise DeliveryError(f"Artifact is not a regular file: {value}")
    return resolved


def create_delivery(
    profile: FlowConfig,
    *,
    version: str,
    source_identity: Mapping[str, Any],
    run_ids: list[str],
    gate_results: list[Mapping[str, Any]],
    artifacts: Mapping[str, str] | None = None,
    patch_text: str | None = None,
    patch_unavailable_reason: str | None = None,
    toolchain_versions: Mapping[str, str] | None = None,
    target: str | None = None,
    directory: str | None = None,
    ip_acceptance: Mapping[str, Any] | None = None,
    pins: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a local release directory and deterministic ZIP, never publish remotely."""
    if not isinstance(version, str) or not version.strip():
        raise DeliveryError("A stable release needs a non-empty version label")
    root = profile.root.resolve(strict=True)
    policy = dict(profile.delivery_policy)
    bundle_manifest: dict[str, Any] = {}
    if profile.bundle is not None and ip_acceptance is None:
        bundle_path = profile.root / profile.bundle.output_dir / "bundle.json"
        if bundle_path.is_file():
            try:
                bundle_manifest = json.loads(bundle_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                bundle_manifest = {}
    chosen = dict(artifacts or policy.get("artifacts", {}))
    if not chosen and bundle_manifest:
        chosen = {name: item["path"] for name, item in bundle_manifest.get("artifacts", {}).items()
                  if isinstance(item, dict) and isinstance(item.get("path"), str)}
    if not chosen:
        raise DeliveryError("delivery.artifacts must name at least one release artifact")
    if not all(isinstance(name, str) and isinstance(path, str) for name, path in chosen.items()):
        raise DeliveryError("delivery.artifacts must map names to project-relative file paths")

    artifact_records = []
    for name, relative in sorted(chosen.items()):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", name):
            raise DeliveryError(f"Invalid delivery artifact name: {name!r}")
        source = _project_file(root, relative)
        bundle_item = bundle_manifest.get("artifacts", {}).get(name, {})
        if ip_acceptance is not None:
            bundle_item = (pins or {}).get(name, {})
            if bundle_item.get("sha256") != _sha256(source):
                raise DeliveryError(f"Delivery source differs from accepted evidence: {name}")
        artifact_records.append({
            "name": name,
            "source": PurePosixPath(relative.replace("\\", "/")).as_posix(),
            "filename": source.name,
            "sha256": bundle_item["sha256"] if ip_acceptance is not None else _sha256(source),
            "size_bytes": source.stat().st_size,
            "producer_run_id": bundle_item.get("run_id") if isinstance(bundle_item, dict) else None,
            "producer_stage": bundle_item.get("stage") if isinstance(bundle_item, dict) else None,
            "producer_fingerprint": bundle_item.get("fingerprint") if isinstance(bundle_item, dict) else None,
        })

    commit = source_identity.get("git_commit")
    snapshot = source_identity.get("snapshot_sha256")
    if not commit and not snapshot:
        raise DeliveryError("Release must have a Git commit or content snapshot identity")
    manifest = {
        "schema_version": 1,
        "project": {"id": profile.project_id, "name": profile.project_name},
        "version": version.strip(),
        "source": {
            "kind": source_identity.get("kind"),
            "git_commit": commit,
            "snapshot_sha256": snapshot,
            "file_count": source_identity.get("file_count"),
        },
        "target": target if target is not None else profile.default_target,
        "toolchains": {name: {"required_version": tool.expected_version,
                               "used_version": (toolchain_versions or {}).get(name)}
                       for name, tool in profile.toolchains.items()},
        "run_ids": list(dict.fromkeys(run_ids)),
        "gates": [dict(item) for item in gate_results],
        "artifacts": artifact_records,
        "bundle_id": bundle_manifest.get("bundle_id"),
        "format": str(policy.get("format", "local_bundle")),
    }
    if ip_acceptance is not None:
        from . import ip_verify
        from importlib.resources import files
        folder = files("fpga_flow").joinpath("knowledge_data", "fpga-flow-ip")
        notices = {name: folder.joinpath(name).read_bytes() for name in ip_verify.RIGHTS}
        if any(a["filename"].casefold() in {n.casefold() for n in notices} for a in artifact_records):
            raise DeliveryError("Reserved FPGAFlow notice filename")
        manifest["fpga_flow_notices"] = {n: hashlib.sha256(b).hexdigest() for n, b in notices.items()}
        report = (json.dumps(ip_acceptance, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        manifest["acceptance_sha256"] = hashlib.sha256(report).hexdigest()
    identity = hashlib.sha256(json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                         separators=(",", ":")).encode("utf-8")).hexdigest()
    safe_version = re.sub(r"[^A-Za-z0-9_.-]+", "-", version).strip("-") or "release"
    delivery_id = f"{safe_version}-{identity[:16]}"
    manifest["delivery_id"] = delivery_id
    parent_text = directory or policy.get("directory") or "build/fpga-flow/deliveries"
    parent_relative = PurePosixPath(str(parent_text).replace("\\", "/"))
    if parent_relative.is_absolute() or ".." in parent_relative.parts:
        raise DeliveryError("Delivery directory must remain inside the project")
    parent = root.joinpath(*parent_relative.parts)
    current = root
    for component in parent_relative.parts:
        current = current / component
        if current.is_symlink():
            raise DeliveryError(f"Delivery directory crosses a symlink: {current}")
    try:
        parent.resolve(strict=False).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise DeliveryError("Delivery directory escapes project root") from exc
    parent.mkdir(parents=True, exist_ok=True)
    safe_version = re.sub(r"[^A-Za-z0-9_.-]+", "-", version).strip("-") or "release"
    delivery_id = f"{safe_version}-{identity[:16]}"
    destination = parent / delivery_id
    if destination.exists() or destination.is_symlink():
        raise DeliveryError(f"Delivery already exists: {destination}")

    temporary = Path(tempfile.mkdtemp(prefix=".delivery-", dir=parent))
    try:
        copied_names: set[str] = set()
        for record in artifact_records:
            filename = record["filename"]
            if filename in copied_names:
                filename = f"{record['name']}-{filename}"
                record["filename"] = filename
            copied_names.add(filename)
            source = root / record["source"]
            copied = temporary / filename
            shutil.copyfile(source, copied)
            if _sha256(copied) != record["sha256"]:
                raise DeliveryError(f"Artifact changed while creating delivery: {record['source']}")
        if patch_text is not None:
            patch_path = temporary / "changes.patch"
            patch_path.write_text(patch_text, encoding="utf-8", newline="\n")
            manifest["patch"] = {"available": True, "filename": patch_path.name,
                                "sha256": _sha256(patch_path)}
        else:
            manifest["patch"] = {"available": False,
                                "reason": patch_unavailable_reason or "No safe source-diff baseline was available."}
        manifest_path = temporary / "delivery.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                                  encoding="utf-8")
        archive_path = temporary / "delivery.zip"
        if ip_acceptance is not None:
            for name, content in notices.items():
                (temporary / name).write_bytes(content)
            (temporary / "acceptance.json").write_bytes(report)
            shutil.copyfile(ip_verify.__file__, temporary / "verify.py")
            checks = "".join(f"{_sha256(path)}  {path.name}\n"
                             for path in sorted(temporary.iterdir(), key=lambda p: p.name))
            (temporary / "SHA256SUMS").write_bytes(checks.encode())
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for file_path in sorted(temporary.iterdir(), key=lambda item: item.name):
                if file_path == archive_path:
                    continue
                info = zipfile.ZipInfo(file_path.name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                archive.writestr(info, file_path.read_bytes())
        if ip_acceptance is not None:
            ip_verify.verify(temporary)
        os.rename(temporary, destination)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {
        "status": "created",
        "delivery_id": delivery_id,
        "directory": str(destination),
        "manifest": str(destination / "delivery.json"),
        "archive": str(destination / "delivery.zip"),
        "manifest_sha256": _sha256(destination / "delivery.json"),
        "archive_sha256": _sha256(destination / "delivery.zip"),
    }
