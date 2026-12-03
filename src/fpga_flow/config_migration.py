"""One-time conversion from FPGAFlow 0.3 manifests into schema-v2 projects."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import tomllib
from typing import Any, Mapping

from .intake import preview_manifest_write, apply_manifest_write
from .project import ProjectError, load_project
from .profiles import load_project_profile


class MigrationError(ValueError):
    """Legacy project configuration could not be migrated safely."""


def _key(value: str) -> str:
    return value if re.fullmatch(r"[A-Za-z0-9_-]+", value) else json.dumps(value, ensure_ascii=False)


def _value(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise MigrationError("TOML cannot contain a non-finite float")
        return repr(value)
    if isinstance(value, list):
        if any(isinstance(item, dict) for item in value):
            return "[" + ", ".join(_inline(item) for item in value) + "]"
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return _inline(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise MigrationError(f"Unsupported TOML value type: {type(value).__name__}")


def _inline(value: Mapping[str, Any]) -> str:
    return "{ " + ", ".join(f"{_key(str(key))} = {_value(item)}" for key, item in sorted(value.items())) + " }"


def dumps_toml(data: Mapping[str, Any]) -> str:
    """Serialize the TOML value types used by FPGAFlow project configuration."""
    lines: list[str] = []

    def emit(table: Mapping[str, Any], path: tuple[str, ...], header: str | None = None) -> None:
        if header is not None:
            lines.append(header)
        scalars = []
        nested = []
        arrays = []
        for name, value in sorted(table.items()):
            if isinstance(value, dict):
                nested.append((str(name), value))
            elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
                arrays.append((str(name), value))
            else:
                scalars.append((str(name), value))
        for name, value in scalars:
            lines.append(f"{_key(name)} = {_value(value)}")
        for name, values in arrays:
            for item in values:
                if lines and lines[-1] != "":
                    lines.append("")
                table_path = path + (name,)
                lines.append("[[" + ".".join(_key(part) for part in table_path) + "]]")
                emit(item, table_path)
        for name, value in nested:
            table_path = path + (name,)
            if lines and lines[-1] != "":
                lines.append("")
            emit(value, table_path, "[" + ".".join(_key(part) for part in table_path) + "]")

    emit(data, ())
    return "\n".join(lines).strip() + "\n"


def _safe_id(value: str) -> str:
    result = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-").lower() or "fpga-project"
    if not result[0].isalnum():
        result = "fpga-" + result
    return result[:64]


def _workflow_from_source(source: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    try:
        raw = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise MigrationError(f"Cannot read legacy TOML {source}: {exc}") from exc
    project_raw = raw.get("project")
    if not isinstance(project_raw, dict):
        raise MigrationError("Legacy config needs a [project] table")
    if "profile" in project_raw:
        try:
            descriptor = load_project(source)
            workflow = load_project_profile(descriptor)
        except ProjectError as exc:
            raise MigrationError(str(exc)) from exc
        project_meta = {
            "id": descriptor.project_id, "name": descriptor.name,
            "version": descriptor.project_version or descriptor.package_version or "0.1.0",
            "description": descriptor.description or "Migrated FPGA project",
        }
        entrypoints = {}
        if descriptor.vivado_project:
            entrypoints["vivado_project"] = descriptor.vivado_project
        if descriptor.vitis_app_config:
            entrypoints["vitis_app_config"] = descriptor.vitis_app_config
        intake = {
            "project_type": "migrated_project_manifest",
            "entrypoints": entrypoints,
            "software_source_roots": list(descriptor.software_source_roots),
            "package_source_roots": list(descriptor.package_source_roots),
        }
        preserved_tables = {key: raw[key] for key in ("board", "tools", "dependencies", "tests", "exports", "validation", "adapters")
                            if key in raw}
        legacy_package = raw.get("ip_package")
        if isinstance(legacy_package, dict):
            preserved_tables["package"] = {
                key: legacy_package[key] for key in ("component_xml", "version_file", "source_roots")
                if key in legacy_package
            }
        return workflow, project_meta, intake, preserved_tables
    if type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        raise MigrationError("Legacy full-flow config must use schema_version=1")
    if not isinstance(raw.get("stages"), dict) or not raw["stages"]:
        raise MigrationError("Legacy full-flow config has no [stages] table")
    name = project_raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise MigrationError("Legacy [project].name is missing")
    workflow = dict(raw)
    workflow["schema_version"] = 1
    workflow["project"] = {
        "name": name.strip(),
        "description": str(project_raw.get("description", "Migrated FPGA project")),
    }
    flow = workflow.get("flow", {})
    if not isinstance(flow, dict):
        raise MigrationError("Legacy [flow] must be a table")
    project_meta = {"id": _safe_id(name), "name": name.strip(),
                    "version": "0.1.0", "description": str(project_raw.get("description", "Migrated FPGA project"))}
    return workflow, project_meta, {"project_type": "migrated_full_flow_config"}, {}


def convert_legacy_config(source: str | Path, output_path: str | Path | None = None) -> dict[str, Any]:
    """Create a deterministic schema-v2 manifest proposal without writing it."""
    source_path = Path(source).expanduser().resolve(strict=True)
    workflow, project, intake, preserved_tables = _workflow_from_source(source_path)
    flow = workflow.get("flow", {})
    output_dir = flow.get("output_dir", "build/fpga-flow") if isinstance(flow, dict) else "build/fpga-flow"
    workflow_suites = workflow.setdefault("suites", {})
    legacy_tests = preserved_tables.get("tests", {})
    legacy_suite_map = legacy_tests.get("suite_stages", {}) if isinstance(legacy_tests, dict) else {}
    if isinstance(legacy_suite_map, dict):
        for suite_name, stage_name in legacy_suite_map.items():
            if not isinstance(suite_name, str) or not isinstance(stage_name, str):
                continue
            members = workflow_suites.setdefault(suite_name, [])
            if stage_name not in members:
                members.append(stage_name)
    suite_names = sorted(workflow_suites)
    required_suites = []
    optional_suites = []
    suites = workflow.get("suites", {})
    stages = workflow.get("stages", {})
    for suite_name in suite_names:
        members = suites.get(suite_name, []) if isinstance(suites, dict) else []
        hardware_touch = False
        for stage_name in members if isinstance(members, list) else []:
            stage = stages.get(stage_name, {}) if isinstance(stages, dict) else {}
            if (not isinstance(stage, dict) or stage.get("kind") == "deploy" or stage.get("side_effects")
                    or stage.get("target") or str(stage.get("runner", "command")).startswith("amd.")):
                hardware_touch = True
        (optional_suites if hardware_touch else required_suites).append(suite_name)
    unified = {
        "schema_version": 2,
        "project": {
            "id": project["id"], "name": project["name"], "profile": "custom",
            "version": project["version"], "description": project["description"],
        },
        "build": {"output_dir": output_dir},
        "intake": intake,
        "workflow": workflow,
        "iteration": {"default_mode": "fast", "fast_suites": [], "rules": {}},
        "release": {"required_suites": required_suites, "optional_suites": optional_suites},
        "delivery": {"format": "local_bundle"},
    }
    # Preserve project-descriptor tables separately for inventory and future adapters;
    # the executable workflow DAG above is the resolved mapping used by schema v2.
    unified.update(preserved_tables)
    target = Path(output_path).expanduser().resolve() if output_path else source_path.parent / "fpga-project.toml"
    manifest_text = dumps_toml(unified)
    preview = preview_manifest_write(target.parent, manifest_text)
    old_hash = hashlib.sha256(source_path.read_bytes()).hexdigest()
    try:
        old_document = tomllib.loads(source_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise MigrationError(f"Cannot inspect migration source fields: {exc}") from exc
    source_fields = sorted(str(item) for item in old_document)
    if isinstance(old_document.get("project"), dict) and "profile" in old_document["project"]:
        field_map = {
            "schema_version": "project.schema_version",
            "project": "project.id/name/profile/version/description",
            "board": "outer board + workflow.targets",
            "vivado": "workflow.stages + intake.entrypoints",
            "vitis": "workflow.stages + intake.entrypoints",
            "tools": "outer tools + workflow.toolchains",
            "ip_package": "package + workflow.bundle",
            "dependencies": "outer dependencies + workflow bundle locks",
            "tests": "outer tests/bench inventory + workflow.suites",
            "build": "build.output_dir + workflow.flow",
            "exports": "delivery.artifacts (manual review required)",
            "validation": "outer validation metadata + resolved workflow stages/suites",
            "adapters": "workflow.stages",
        }
        review_items = [key for key in source_fields
                        if key in {"board", "tools", "tests", "dependencies", "exports", "validation", "ip_package", "adapters"}]
    else:
        allowed_legacy = {"schema_version", "project", "flow", "toolchains", "targets", "stages",
                          "suites", "bundle", "external_dependencies"}
        field_map = {key: ("project.id/name/description" if key == "project" else
                           "project.version" if key == "schema_version" else
                           "build.output_dir + workflow.flow" if key == "flow" else
                           f"workflow.{key}")
                     for key in source_fields if key in allowed_legacy}
        review_items = []
    unmapped_fields = sorted(set(source_fields) - set(field_map))
    migration_report = {
        "schema_version": 1, "source_schema_version": old_document.get("schema_version"),
        "source_fields": source_fields, "field_map": field_map,
        "unmapped_fields": unmapped_fields, "review_items": review_items,
        "requires_review": bool(unmapped_fields or review_items),
        "note": "Review each mapping before applying; FPGAFlow does not infer project commands or missing hardware exports.",
    }
    return {
        "status": "needs-mapping" if unmapped_fields else "ready",
        "source": str(source_path),
        "source_sha256": old_hash,
        "target": str(target),
        "target_preview": preview,
        "manifest": manifest_text,
        "project_id": project["id"],
        "required_suites": required_suites,
        "optional_suites": optional_suites,
        "migration_report": migration_report,
    }


def apply_legacy_config_migration(
    source: str | Path,
    state_dir: str | Path,
    output_path: str | Path | None = None,
    expected_target_sha256: str | None = None,
) -> dict[str, Any]:
    """Apply a previewed migration and archive the superseded fpga-flow.toml."""
    proposal = convert_legacy_config(source, output_path)
    source_path = Path(proposal["source"])
    target = Path(proposal["target"])
    if proposal["migration_report"].get("unmapped_fields"):
        return {"status": "needs-mapping", "source": str(source_path), "target": str(target),
                "migration_report": proposal["migration_report"], "commands_launched": False}
    expected_hash = expected_target_sha256 or proposal["target_preview"].get("current_sha256")
    result = apply_manifest_write(target.parent, proposal["manifest"], state_dir,
                                  expected_sha256=expected_hash)
    archived_source = None
    if source_path != target and source_path.name.casefold() == "fpga-flow.toml":
        archive_dir = Path(state_dir).expanduser().resolve() / "migrations"
        archive_dir.mkdir(parents=True, exist_ok=True)
        archived_source = archive_dir / f"{proposal['source_sha256']}-fpga-flow.toml"
        if not archived_source.exists():
            fd, temporary = tempfile.mkstemp(prefix=".legacy-config-", dir=archive_dir)
            os.close(fd)
            try:
                shutil.copyfile(source_path, temporary)
                if hashlib.sha256(Path(temporary).read_bytes()).hexdigest() != proposal["source_sha256"]:
                    raise MigrationError("Legacy config changed during migration")
                os.replace(temporary, archived_source)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        source_path.unlink()
    report_dir = Path(state_dir).expanduser().resolve() / "migrations"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"{proposal['source_sha256']}-report.json"
    report_payload = {**proposal["migration_report"], "source": str(source_path),
                      "target": str(target), "source_sha256": proposal["source_sha256"],
                      "target_sha256": result["proposed_sha256"]}
    report_path.write_text(json.dumps(report_payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                           encoding="utf-8")
    return {
        "status": "migrated",
        "source": str(source_path),
        "source_sha256": proposal["source_sha256"],
        "target": str(target),
        "target_sha256": result["proposed_sha256"],
        "archived_source": str(archived_source) if archived_source else None,
        "backup": result.get("backup"),
        "project_id": proposal["project_id"],
        "required_suites": proposal["required_suites"],
        "migration_report": proposal["migration_report"],
        "migration_report_path": str(report_path),
    }
