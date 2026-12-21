"""Static intake inspection for FPGA project directories and ZIP archives."""
from __future__ import annotations

import difflib
import hashlib
import io
import json
import os
import posixpath
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
import tomllib
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Mapping

REPORT_SCHEMA_VERSION = 1
MAX_FILES = 20_000
MAX_UNPACKED = 2 * 1024 * 1024 * 1024
MAX_TEXT = 2 * 1024 * 1024
HASH_LIMIT = 256 * 1024 * 1024
SKIP_DIRS = {".git", ".hg", ".svn", ".Xil", ".cache", ".venv", "__pycache__", "node_modules", ".idea", ".vscode", "build", "out", "target"}
_TRANSIENT_DIR_PREFIXES = (".fpga-flow-import-",)
_VENDOR_DIRS = {"third-party", "third_party", "vendor", "vendors", "ip-repo", "ip_repo", "node_modules"}
_TEST_SOURCE_SUFFIXES = {".v", ".sv", ".vhd", ".vhdl", ".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp", ".py"}
TCL_SIGNALS = ("create_project", "open_project", "create_bd_design", "create_bd_cell", "set_top",
               "open_solution", "open_component", "launch_runs", "write_bitstream",
               "write_hw_platform", "write_sysdef", "export_hardware", "export_design",
               "ip_repo_paths", "scripts_vivado_version")
HLS_SIGNAL = re.compile(r"#\s*pragma\s+HLS|ap_int\.h|hls_stream\.h", re.I)
HLS_BUILD_SIGNAL = re.compile(
    r"\b(open_solution|csynth_design|csim_design|cosim_design|vitis_hls|vivado_hls|vitis-run|"
    r"config_interface|config_export|config_dataflow)\b", re.I)
_HLS_PROJECT_HINT = re.compile(r"(^|[/_.-])(hls|vitis_hls)([/_.-]|$)", re.I)
_HLS_GENERIC_CONFIG_SIGNAL = re.compile(r"\b(open_project|set_top|set_part)\b", re.I)


class IntakeError(ValueError):
    """Input project could not be inspected safely."""


def _safe_archive_path(name: str) -> str | None:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or not normalized or "\x00" in normalized or ".." in path.parts:
        return None
    if re.match(r"^[A-Za-z]:", normalized):
        return None
    return path.as_posix().rstrip("/")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(root: Path, archive: zipfile.ZipFile | None, members: Mapping[str, str],
          name: str, limit: int = MAX_TEXT) -> bytes | None:
    try:
        if archive is not None:
            member = members.get(name)
            if member is None:
                return None
            info = archive.getinfo(member)
            if info.file_size > limit:
                return None
            return archive.read(member)
        file_path = root / name
        if file_path.is_symlink() or not file_path.is_file() or file_path.stat().st_size > limit:
            return None
        return file_path.read_bytes()
    except (OSError, KeyError, zipfile.BadZipFile):
        return None


def _git_context(root: Path) -> dict[str, Any] | None:
    try:
        result = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                                capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    vcs_root = Path(result.stdout.strip()).resolve()
    relative = root.resolve().relative_to(vcs_root).as_posix()
    try:
        status = subprocess.run(["git", "-C", str(vcs_root), "status", "--porcelain=v1",
                                 "--untracked-files=normal", "--", relative],
                                capture_output=True, text=True, timeout=5, check=False)
        tracked = subprocess.run(["git", "-C", str(vcs_root), "ls-files", "--", relative],
                                 capture_output=True, text=True, timeout=5, check=False)
        head = subprocess.run(["git", "-C", str(vcs_root), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        status = tracked = head = None
    lines = status.stdout.splitlines() if status and status.returncode == 0 else []
    return {"root": str(vcs_root), "head": head.stdout.strip() if head and head.returncode == 0 else None,
            "project_relative_path": relative, "project_is_repository_root": relative == ".",
            "project_has_tracked_files": bool(tracked and tracked.stdout.strip()),
            "project_working_tree_status": lines[:80], "status_truncated": len(lines) > 80}


def _is_transient_agent_dir(name: str) -> bool:
    lowered = name.casefold()
    return lowered == ".vivado-ai" or any(lowered.startswith(prefix) for prefix in _TRANSIENT_DIR_PREFIXES)


def _is_test_source(name: str) -> bool:
    path = PurePosixPath(name.replace("\\", "/"))
    parts = tuple(part.casefold() for part in path.parts)
    if any(part in _VENDOR_DIRS or part.endswith((".gen", ".runs", ".cache"))
           for part in parts):
        return False
    if path.suffix.casefold() not in _TEST_SOURCE_SUFFIXES:
        return False
    basename = path.name.casefold()
    scoped = any(part in {"test", "tests", "verification", "sim", "simulation"} for part in parts[:-1])
    named = basename.startswith(("tb_", "test_")) or "testbench" in basename or bool(
        re.search(r"_test\.(?:v|sv|vhd|vhdl|c|h|cc|cpp|cxx|py)$", basename))
    return scoped or named


def _classify(name: str) -> str:
    suffix, lower = Path(name).suffix.casefold(), name.casefold()
    if suffix == ".xpr": return "vivado_project"
    if suffix in {".xsa", ".hdf"}: return "hardware_platform"
    if suffix in {".bit", ".pdi", ".dcp", ".elf"}: return "existing_artifact"
    if suffix == ".tcl": return "build_script_or_hook"
    if suffix in {".sv", ".v", ".vhd", ".vhdl", ".xci", ".bd", ".xdc", ".xml"}: return "hardware_source_or_metadata"
    if suffix in {".cpp", ".cc", ".hpp"}: return "hls_or_software_source"
    if suffix in {".c", ".h"} and ("sdk_appsrc" in lower or "vitis" in lower): return "software_source"
    if Path(name).name.casefold().startswith("readme") or Path(name).name.casefold() == "makefile": return "project_instruction"
    if suffix == ".rpt": return "historical_report"
    return "project_file"


def inspect_project(path: str | Path) -> dict[str, Any]:
    """Inspect a directory or ZIP without executing project commands."""
    source = Path(path).expanduser().resolve(strict=True)
    archive: zipfile.ZipFile | None = None
    skipped: list[dict[str, str]] = []
    entries: list[tuple[str, str | None, int]] = []
    if source.is_dir():
        for current_dir, dirs, files in os.walk(source, followlinks=False):
            base = Path(current_dir)
            kept = []
            for folder in dirs:
                child = base / folder
                if folder in SKIP_DIRS or _is_transient_agent_dir(folder) or child.is_symlink():
                    reason = "transient_agent_directory" if _is_transient_agent_dir(folder) else "generated_or_linked_directory"
                    skipped.append({"path": child.relative_to(source).as_posix(), "reason": reason})
                else:
                    kept.append(folder)
            dirs[:] = kept
            for filename in files:
                item = base / filename
                relative = item.relative_to(source).as_posix()
                if item.is_symlink():
                    skipped.append({"path": relative, "reason": "file_symlink"})
                    continue
                try:
                    entries.append((relative, None, item.stat().st_size))
                except OSError:
                    skipped.append({"path": relative, "reason": "stat_failed"})
                if len(entries) > MAX_FILES:
                    raise IntakeError(f"Project contains more than {MAX_FILES} files")
    elif source.is_file() and source.suffix.casefold() == ".zip":
        try:
            archive = zipfile.ZipFile(source)
            infos = archive.infolist()
        except (OSError, zipfile.BadZipFile) as exc:
            raise IntakeError(f"Cannot open ZIP archive: {exc}") from exc
        if len(infos) > MAX_FILES or sum(item.file_size for item in infos) > MAX_UNPACKED:
            archive.close()
            raise IntakeError("ZIP exceeds the intake file-count or expanded-size limit")
        for info in infos:
            relative = _safe_archive_path(info.filename)
            if relative is None:
                skipped.append({"path": info.filename, "reason": "unsafe_archive_path"})
            elif any(_is_transient_agent_dir(part) for part in PurePosixPath(relative).parts):
                skipped.append({"path": relative, "reason": "transient_agent_directory"})
            elif stat.S_ISLNK(info.external_attr >> 16):
                skipped.append({"path": relative, "reason": "archive_symlink"})
            elif not info.is_dir():
                entries.append((relative, info.filename, info.file_size))
    else:
        raise IntakeError("Input must be a directory or a .zip archive")

    members = {name: member for name, member, _ in entries if member is not None}
    sizes = {name: size for name, _, size in entries}
    paths = list(sizes)

    def read_file(name: str, limit: int = MAX_TEXT) -> bytes | None:
        if sizes.get(name, limit + 1) > limit:
            return None
        try:
            if archive is not None:
                member = members.get(name)
                return archive.read(member) if member is not None else None
            file_path = source / name
            if file_path.is_symlink() or not file_path.is_file():
                return None
            return file_path.read_bytes()
        except (OSError, KeyError, zipfile.BadZipFile):
            return None

    def resolve_xpr_reference(raw: str, xpr: str) -> dict[str, str]:
        value = raw.replace("\\", "/")
        if re.match(r"^[A-Za-z]:/", value) or value.startswith("//"):
            return {"path": raw, "status": "external", "reason": "absolute_path"}
        parent = PurePosixPath(xpr).parent
        stem = PurePosixPath(xpr).stem
        for token, prefix in {
            "$PPRDIR": parent.as_posix(),
            "$PSRCDIR": (parent / f"{stem}.srcs").as_posix(),
            "$PGENDIR": (parent / f"{stem}.gen").as_posix(),
        }.items():
            value = value.replace(token, prefix)
        if "$" in value:
            return {"path": raw, "status": "unresolved", "reason": "unknown_project_variable"}
        resolved = PurePosixPath(posixpath.normpath(value)).as_posix()
        if resolved == ".." or resolved.startswith("../") or resolved.startswith("/"):
            return {"path": raw, "status": "external", "reason": "path_escapes_project"}
        if resolved in sizes:
            return {"path": raw, "resolved_path": resolved, "status": "present"}
        if any(name.startswith(resolved.rstrip("/") + "/") for name in paths):
            return {"path": raw, "resolved_path": resolved, "status": "present_directory"}
        generated = any(part.casefold().endswith((".gen", ".runs", ".cache")) or part.casefold() in {"runs", "cache"}
                        for part in PurePosixPath(resolved).parts)
        reason = "generated_reference_not_archived" if generated else "referenced_file_missing"
        return {"path": raw, "resolved_path": resolved, "status": "missing", "reason": reason}

    def inspect_platform(name: str) -> dict[str, Any]:
        data = read_file(name, HASH_LIMIT)
        result: dict[str, Any] = {"path": name, "sha256": _digest(data) if data else None,
                                  "embedded_files": [], "metadata": {}}
        if not data:
            result["status"] = "too_large_or_unreadable"
            return result
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as nested:
                nested_names = [item.filename for item in nested.infolist() if not item.is_dir()]
                result["embedded_files"] = [
                    item for item in nested_names
                    if Path(item).suffix.casefold() in {".bit", ".pdi", ".hwh", ".hwdef", ".sysdef", ".elf"}
                ][:80]
                metadata_name = next((item for item in nested_names
                                      if Path(item).name.casefold() == "xsa.json"), None)
                if metadata_name:
                    metadata = json.loads(nested.read(metadata_name))
                    devices = metadata.get("devices", [])
                    device = devices[0] if isinstance(devices, list) and devices else {}
                    part_data = device.get("part", {}) if isinstance(device, dict) else {}
                    result["metadata"] = {
                        "board_id": metadata.get("boardId"),
                        "part": part_data.get("name") if isinstance(part_data, dict) else None,
                        "top_module": metadata.get("topModuleName"),
                        "bitstream": metadata.get("files", []),
                    }
                result["status"] = "readable"
        except (OSError, ValueError, zipfile.BadZipFile, KeyError) as exc:
            result["status"] = "not_xsa_or_hdf_zip"
            result["detail"] = str(exc)
        return result

    try:
        xprs = [name for name in paths if name.casefold().endswith(".xpr")]
        tcls = [
            name for name in paths if name.casefold().endswith(".tcl")
            and not any(part.casefold() in {"runs", "cache", "ip_user_files"}
                        or part.casefold().endswith((".runs", ".cache"))
                        or _is_transient_agent_dir(part)
                        for part in PurePosixPath(name).parts)
        ]
        code = [name for name in paths if Path(name).suffix.casefold() in
                {".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp"}]
        version = part = board = board_id = None
        version_source = part_source = board_source = board_id_source = None
        version_parser = part_parser = board_parser = board_id_parser = None
        xpr_evidence: list[dict[str, Any]] = []
        xpr_references: list[dict[str, Any]] = []
        tcl_evidence: list[dict[str, Any]] = []
        hls_evidence: list[dict[str, Any]] = []
        readme_evidence: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        ip_repos: list[dict[str, Any]] = []
        for name in xprs:
            data = read_file(name)
            if data is None:
                continue
            text = data.decode("utf-8-sig", errors="replace")
            match = re.search(r"Vivado\s+v?([0-9]+\.[0-9]+(?:\.[0-9]+)?)", text, re.I)
            if version is None and match:
                version = match.group(1)
                version_source = name
                version_parser = "xpr_product_version_scan"
            try:
                for node in ET.fromstring(text).iter():
                    if node.tag.rsplit("}", 1)[-1] != "Option":
                        continue
                    key, value = node.attrib.get("Name", ""), node.attrib.get("Val", "")
                    if key.casefold() == "part" and not part:
                        part = value
                        part_source = name
                        part_parser = "xpr_xml_option_scan"
                    elif key.casefold() == "boardpart" and not board:
                        board = value
                        board_source = name
                        board_parser = "xpr_xml_option_scan"
                    elif key.casefold() == "iprepopath":
                        resolved = resolve_xpr_reference(value, name)
                        ip_repos.append({"source": name, **resolved})
                        if resolved["status"] not in {"present", "present_directory"}:
                            unresolved.append({"source": name, **resolved})
            except ET.ParseError as exc:
                xpr_evidence.append({"source": name, "kind": "parse_error", "detail": str(exc)})
            xpr_evidence.append({"source": name, "kind": "vivado_project"})
            for raw in re.findall(r"<File\s+Path=\"([^\"]+)\"", text):
                resolved = resolve_xpr_reference(raw, name)
                xpr_references.append({"source": name, **resolved})
                if resolved["status"] not in {"present", "present_directory"}:
                    unresolved.append({"source": name, **resolved})

        for name in tcls:
            data = read_file(name)
            if data is None:
                continue
            for number, line in enumerate(data.decode("utf-8-sig", errors="replace").splitlines(), 1):
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                for signal in TCL_SIGNALS:
                    if re.search(r"(?<![A-Za-z0-9_])" + re.escape(signal) + r"(?![A-Za-z0-9_])", line, re.I):
                        tcl_evidence.append({"source": name, "line": number, "kind": signal,
                                             "excerpt": line.strip()[:220]})
                        if signal == "scripts_vivado_version" and version is None:
                            match = re.search(r"([0-9]+\.[0-9]+(?:\.[0-9]+)?)", line)
                            if match:
                                version = match.group(1)
                                version_source = name
                                version_parser = "tcl_version_comment_scan"

        for name in code:
            data = read_file(name)
            if data is None:
                continue
            for number, line in enumerate(data.decode("utf-8-sig", errors="replace").splitlines(), 1):
                if HLS_SIGNAL.search(line):
                    hls_evidence.append({"source": name, "line": number, "excerpt": line.strip()[:220]})
                    if len(hls_evidence) >= 120:
                        break
            if len(hls_evidence) >= 120:
                break

        hls_configs = []
        config_suffixes = {".tcl", ".cfg", ".ini", ".mk", ".json", ".yaml", ".yml"}
        for name in paths:
            path_obj = Path(name)
            basename = path_obj.name.casefold()
            if path_obj.suffix.casefold() not in config_suffixes and basename not in {"makefile", "justfile"}:
                continue
            data = read_file(name)
            if data is None:
                continue
            text = data.decode("utf-8-sig", errors="replace")
            lines = [(number, line.strip()) for number, line in enumerate(text.splitlines(), 1)
                     if line.strip() and not line.lstrip().startswith(("#", "//"))]
            strong_matching = [(number, line[:220]) for number, line in lines if HLS_BUILD_SIGNAL.search(line)]
            generic_matching = [(number, line[:220]) for number, line in lines
                                if _HLS_GENERIC_CONFIG_SIGNAL.search(line)]
            hls_context = bool(_HLS_PROJECT_HINT.search(name))
            matching = strong_matching or (generic_matching if hls_context else [])
            named_config = (hls_context and basename in {"hls_config.cfg", "hls_project.tcl", "solution.tcl", "vitis_hls.tcl"})
            if matching or named_config:
                hls_configs.append({
                    "path": name, "sha256": _digest(data), "parser": "static_hls_config_keyword_scan",
                    "confidence": "high" if matching else "low",
                    "matching_lines": [{"line": number, "excerpt": line} for number, line in matching[:20]],
                    "executed": False,
                })

        readmes = [name for name in paths if Path(name).name.casefold() in {"readme", "readme.md", "readme.txt"}]
        readme_texts = []
        for name in readmes[:10]:
            data = read_file(name)
            if data is None:
                continue
            text = data.decode("utf-8-sig", errors="replace")
            readme_texts.append(text)
            for number, line in enumerate(text.splitlines(), 1):
                if re.search(r"Vivado|SDK|Vitis|HDF|XSA|HLS|hardware platform|Launch SDK", line, re.I):
                    readme_evidence.append({"source": name, "line": number, "excerpt": line.strip()[:220]})
                    if len(readme_evidence) >= 100:
                        break

        artifacts = {
            ext[1:]: sorted(name for name in paths if Path(name).suffix.casefold() == ext)[:80]
            for ext in (".bit", ".pdi", ".xsa", ".hdf", ".elf", ".dcp", ".rpt", ".sysdef", ".hwdef")
        }
        platform_metadata = [inspect_platform(name) for name in (artifacts["xsa"] + artifacts["hdf"])[:30]]
        for platform in platform_metadata:
            metadata = platform.get("metadata", {})
            if not isinstance(metadata, Mapping):
                continue
            if not part and isinstance(metadata.get("part"), str) and metadata["part"]:
                part = metadata["part"]
                part_source = platform["path"]
                part_parser = "nested_xsa_metadata_scan"
            if not board_id and isinstance(metadata.get("board_id"), str) and metadata["board_id"]:
                board_id = metadata["board_id"]
                board_id_source = platform["path"]
                board_id_parser = "nested_xsa_metadata_scan"
        software = sorted(name for name in paths if
                          name.casefold().startswith(("sdk_appsrc/", "vitis-ps/", "vitis_ps/"))
                          or name.casefold().endswith((".mss", "vitis-comp.json", "app.yaml")))[:100]
        tests = sorted(name for name in paths if _is_test_source(name))[:200]
        hls_sources = sorted({item["source"] for item in hls_evidence})
        hls_test_sources = [name for name in tests
                            if re.search(r"(^|/)(hls|vitis-hls|vitis_hls)(/|$)", name, re.I)
                            or ("hls" in name.casefold() and re.search(r"testbench|_test\.", name, re.I))]
        legacy_sdk = (
            any("sdk_appsrc/" in name.casefold() for name in software)
            or any(name.casefold().endswith(".mss") for name in paths)
            or bool(re.search(r"Xilinx\s+SDK|Launch SDK", "\n".join(readme_texts), re.I))
        )
        migration_options = []
        if legacy_sdk:
            missing_legacy_artifacts = []
            if not artifacts["hdf"] and not artifacts["xsa"]:
                missing_legacy_artifacts.append("HDF or XSA hardware export")
            if not artifacts["elf"]:
                missing_legacy_artifacts.append("SDK ELF")
            documented_steps = [item for item in readme_evidence
                                if re.search(r"HDF|Launch SDK|Export Hardware|SDK", item.get("excerpt", ""), re.I)]
            migration_options.append({
                "id": "reproduce_original_legacy_sdk",
                "status": "blocked_missing_artifacts" if missing_legacy_artifacts else "review_required",
                "toolchain_requirements": [f"Vivado {version or 'project-declared version'}", "Xilinx SDK from the matching release"],
                "missing_artifacts": missing_legacy_artifacts,
                "documented_order_evidence": documented_steps,
                "next_step": "Use a host with the exact legacy release, regenerate the HDF when missing, then rebuild the SDK application and compare behavior.",
                "commands_executed": False,
            })
            migration_options.append({
                "id": "migrate_to_modern_vitis",
                "status": "proposal_requires_hardware_rebuild_and_revalidation",
                "toolchain_requirements": ["A selected supported Vivado release", "Matching Vitis release"],
                "steps": [
                    "Open and review the original XPR and local IP with the chosen Vivado release.",
                    "Rebuild hardware and export a fresh XSA; do not treat the archived bitstream as evidence for this rebuild.",
                    "Inspect the XSA part, board metadata, processor handoff and embedded bitstream.",
                    "Create a Vitis platform from the fresh XSA, then recreate the application domain, BSP, linker settings and startup code.",
                    "Build the ELF and boot outputs, then run host and board acceptance checks against the original behavior.",
                ],
                "required_outputs": ["fresh XSA", "Vitis platform", "application ELF", "board validation evidence"],
                "commands_executed": False,
            })

        workflows = []
        if xprs:
            workflows.append({"id": "vivado_project", "confidence": "high", "evidence": xprs[:20]})
        if tcls and not xprs:
            workflows.append({"id": "vivado_tcl", "confidence": "medium", "evidence": tcls[:20]})
        if hls_sources:
            workflows.append({"id": "vitis_hls", "confidence": "high",
                              "evidence": hls_sources[:20] + [item["path"] for item in hls_configs[:10]]})
        if software:
            workflows.append({"id": "legacy_xilinx_sdk" if legacy_sdk else "embedded_software",
                              "confidence": "high" if legacy_sdk else "medium", "evidence": software[:20]})
        if artifacts["xsa"] or artifacts["hdf"]:
            workflows.append({"id": "hardware_platform_reuse", "confidence": "high",
                              "evidence": artifacts["xsa"][:12] + artifacts["hdf"][:12]})

        gaps = []
        if tcls and not xprs:
            gaps.append({"id": "dynamic_tcl_unverified", "detail": "Tcl was statically inspected and has not been executed.",
                         "source_files": tcls[:20], "parser": "static_tcl_keyword_scan", "confidence": "low"})
        if hls_sources and not hls_configs:
            gaps.append({"id": "hls_build_config_missing",
                         "detail": "HLS source evidence exists, but no explicit project/solution/command configuration was found; top, part, directives, testbench and rebuild steps need Agent review.",
                         "source_files": hls_sources[:20], "parser": "static_hls_source_and_config_scan", "confidence": "medium"})
        if hls_sources and not hls_test_sources:
            gaps.append({"id": "hls_testbench_not_found", "detail": "No obvious HLS testbench filename was found.",
                         "source_files": hls_sources[:20], "parser": "testbench_filename_scan", "confidence": "low"})
        if len(xprs) > 1:
            gaps.append({"id": "multiple_vivado_projects", "detail": "Multiple XPR files require target relationship review.",
                         "source_files": xprs[:20], "parser": "vivado_project_filename_scan", "confidence": "high"})
        if legacy_sdk and not (artifacts["hdf"] or artifacts["xsa"]):
            gaps.append({"id": "sdk_hardware_export_missing", "detail": "SDK sources exist but no HDF/XSA hardware export was found.",
                         "source_files": software[:20], "parser": "legacy_sdk_and_artifact_scan", "confidence": "high"})
        if legacy_sdk and not artifacts["elf"]:
            gaps.append({"id": "software_binary_missing", "detail": "Software source exists but no ELF was found.",
                         "source_files": software[:20], "parser": "legacy_sdk_and_artifact_scan", "confidence": "high"})
        if unresolved:
            gaps.append({"id": "unresolved_project_references", "detail": f"{len(unresolved)} XPR/IP references need review.",
                         "source_files": sorted({item.get("source") for item in unresolved if item.get("source")}),
                         "parser": "xpr_xml_reference_scan", "confidence": "high"})

        selected = set(xprs + tcls + code + readmes + software + [item["path"] for item in hls_configs])
        selected.update(name for name in paths if Path(name).suffix.casefold() in {".bd", ".xci", ".xdc", ".xml"})
        selected.update(name for group in artifacts.values() for name in group)
        inventory = []
        for name in sorted(selected, key=str.casefold):
            data = read_file(name, HASH_LIMIT)
            inventory.append({"path": name, "size_bytes": sizes[name], "role": _classify(name),
                              "sha256": _digest(data) if data is not None else None,
                              "parser": "filename_extension_and_path_classifier", "confidence": "medium"})
        source_hashes = {item["path"]: item.get("sha256") for item in inventory}

        def evidence_record(source_path: str, parser: str, confidence: str, **details: Any) -> dict[str, Any]:
            return {"source": source_path, "sha256": source_hashes.get(source_path), "parser": parser,
                    "confidence": confidence, **details}

        enriched_groups = {
            "xpr": (xpr_evidence, "xpr_xml_project_scan", "high"),
            "xpr_references": (xpr_references, "xpr_xml_reference_scan", "high"),
            "tcl": (tcl_evidence, "static_tcl_keyword_scan", "medium"),
            "hls": (hls_evidence, "hls_source_keyword_scan", "medium"),
            "readme": (readme_evidence, "readme_instruction_scan", "medium"),
        }
        enriched_evidence: dict[str, list[dict[str, Any]]] = {}
        for group_name, (rows, parser_name, confidence) in enriched_groups.items():
            enriched_evidence[group_name] = []
            for item in rows:
                path = str(item.get("source", ""))
                extra = {key: value for key, value in item.items() if key != "source"}
                enriched_evidence[group_name].append(evidence_record(path, parser_name, confidence, **extra))
        enriched_evidence["hls_build_configs"] = [
            evidence_record(item["path"], item.get("parser", "static_hls_config_keyword_scan"),
                            item.get("confidence", "low"),
                            matching_lines=item.get("matching_lines", []), executed=False)
            for item in hls_configs
        ]
        enriched_evidence["platforms"] = [
            evidence_record(item["path"], "nested_xsa_hdf_metadata_scan",
                            "high" if item.get("status") == "readable" else "low",
                            embedded_files=item.get("embedded_files", []), metadata=item.get("metadata", {}),
                            status=item.get("status"))
            for item in platform_metadata
        ]
        artifact_records = []
        for artifact_kind, artifact_paths in artifacts.items():
            artifact_records.extend(evidence_record(path, "artifact_extension_and_path_scan", "high",
                artifact_kind=artifact_kind, status="present") for path in artifact_paths)
        enriched_evidence["artifacts"] = artifact_records
        enriched_unresolved = [
            evidence_record(str(item.get("source", "")), "xpr_xml_reference_scan", "high", **{
                key: value for key, value in item.items() if key != "source"})
            for item in unresolved
        ]
        enriched_ip_repos = [
            evidence_record(str(item.get("source", "")), "xpr_ip_repository_path_scan", "high", **{
                key: value for key, value in item.items() if key != "source"})
            for item in ip_repos
        ]
        claims = []
        for claim, value, path, parser_name, confidence in (
            ("vivado_version", version, version_source, version_parser, "high"),
            ("part", part, part_source, part_parser, "high"),
            ("board_part", board, board_source, board_parser, "high"),
            ("board_id", board_id, board_id_source, board_id_parser, "high"),
        ):
            if value is not None and path is not None:
                claims.append(evidence_record(path, parser_name or "static_project_scan", confidence,
                                              claim=claim, value=value))
        enriched_evidence["claims"] = claims
        for route in migration_options:
            route_id = route.get("id")
            source_paths = []
            if route_id == "reproduce_original_legacy_sdk":
                source_paths = list(software[:20]) + list(xprs[:10])
                route["confidence"] = "review_required"
                route["host_toolchain_assessment"] = {
                    "status": "not_probed_during_read_only_intake",
                    "detail": "Run doctor after creating the schema-v2 project config to verify the configured legacy Vivado/SDK host.",
                }
            else:
                source_paths = list(xprs[:10]) + list(software[:20]) + list(artifacts["xsa"][:10])
                route["confidence"] = "proposal"
            route["evidence"] = [evidence_record(path, "legacy_sdk_and_artifact_scan", "high")
                                 for path in dict.fromkeys(source_paths)]
            if route.get("documented_order_evidence"):
                route["documented_order_evidence"] = [
                    evidence_record(item["source"], "readme_instruction_scan", "medium",
                                    line=item.get("line"), excerpt=item.get("excerpt"))
                    for item in route["documented_order_evidence"]
                ]
        for workflow in workflows:
            parser_name = {"vivado_project": "xpr_filename_scan", "vivado_tcl": "tcl_filename_scan",
                           "vitis_hls": "hls_source_keyword_scan", "legacy_xilinx_sdk": "legacy_sdk_path_and_readme_scan",
                           "embedded_software": "software_path_scan", "hardware_platform_reuse": "artifact_extension_scan"}.get(
                               workflow["id"], "static_project_scan")
            workflow["evidence_records"] = [
                evidence_record(str(path), parser_name, workflow.get("confidence", "low"))
                for path in workflow.get("evidence", [])
            ]
        for gap in gaps:
            paths_for_gap = gap.pop("source_files", [])
            gap.setdefault("parser", "static_project_scan")
            gap.setdefault("confidence", "low")
            gap["evidence"] = [evidence_record(str(path), gap["parser"], gap["confidence"])
                               for path in paths_for_gap]
        vcs = _git_context(source) if source.is_dir() else None
        if vcs is not None:
            vcs["parser"] = "git_rev_parse_and_status"
            vcs["confidence"] = "high"
        identity = {"source": str(source), "inventory": inventory, "unresolved": unresolved}
        intake_id = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
                                              separators=(",", ":")).encode()).hexdigest()[:20]
        return {
            "report_schema_version": REPORT_SCHEMA_VERSION, "intake_id": intake_id,
            "source": str(source), "project_root": None if source.is_file() else str(source), "vcs": vcs,
            "summary": {"project_file_count": len(paths), "project_type": "zip" if source.is_file() else "directory",
                        "vivado_projects": xprs, "vivado_tcl": tcls, "vivado_version": version,
                        "part": part, "board_part": board, "ip_repositories": enriched_ip_repos,
                        "hls_source_count": len(hls_sources), "hls_directive_count": len(hls_evidence),
                        "hls_build_configs": [item["path"] for item in hls_configs], "board_id": board_id,
                        "hls_test_sources": hls_test_sources, "test_sources": tests,
                        "software_markers": software, "readme_files": readmes,
                        "artifacts": artifacts, "platform_metadata": platform_metadata},
            "inventory": inventory,
            "evidence": enriched_evidence,
            "candidate_workflows": workflows, "migration_options": migration_options,
            "gaps": gaps, "unresolved_references": enriched_unresolved,
            "skipped_paths": skipped[:200], "skipped_paths_truncated": len(skipped) > 200,
            "read_only": True, "scripts_executed": False,
        }
    finally:
        if archive is not None:
            archive.close()



def project_manifest_template(report: Mapping[str, Any], project_id: str | None = None) -> str:
    """Create a reviewable schema-v2 single-file project manifest draft."""
    summary = report.get("summary", {})
    if not isinstance(summary, Mapping):
        raise IntakeError("intake report has no summary")
    root = str(report.get("project_root") or report.get("source") or "")
    name = Path(root).name or "fpga-project"
    slug = project_id or re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-").lower() or "fpga-project"
    if not slug[0].isalnum():
        slug = "fpga-" + slug
    lines = [
        "schema_version = 2", "", "[project]",
        f"id = {_toml_string(slug[:64])}",
        f"name = {_toml_string(name)}",
        'profile = "custom"',
        'version = "0.1.0"',
        'description = "Agent-generated FPGA project workflow"',
        "", "[build]", 'output_dir = "build/fpga-flow"', "",
        "[intake]",
        f"report_id = {_toml_string(str(report.get('intake_id', '')))}",
        f"project_type = {_toml_string(str(summary.get('project_type', 'unknown')))}",
        f"vivado_version = {_toml_string(str(summary.get('vivado_version') or ''))}",
        f"part = {_toml_string(str(summary.get('part') or ''))}",
        "", "[workflow]", "schema_version = 1",
        "", "[workflow.project]",
        f"name = {_toml_string(name)}",
        f"description = {_toml_string('Agent-generated workflow for ' + name)}",
        "", "[workflow.flow]", 'output_dir = "build/fpga-flow"',
        "", "[workflow.toolchains]", "",
        "[workflow.targets]", "",
        "[workflow.stages]", "",
        "[workflow.suites]", "",
        "[iteration]", 'default_mode = "fast"', "",
        "[iteration.rules]", "",
        "[release]", "required_suites = []", "",
        "[delivery]", 'format = "local_bundle"', "",
        "# Agent must define commands, inputs, outputs and gates from intake evidence.",
    ]
    return "\n".join(lines) + "\n"


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def preview_manifest_write(
    project_root: str | Path,
    content: str,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate and preview an fpga-project.toml write without modifying files."""
    root = Path(project_root).expanduser().resolve(strict=True)
    target = root / "fpga-project.toml"
    if target.is_symlink():
        raise IntakeError("fpga-project.toml is a symlink")
    if not target.resolve(strict=False).is_relative_to(root):
        raise IntakeError("fpga-project.toml escapes the project root")
    try:
        document = tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        raise IntakeError(f"proposed project manifest is invalid TOML: {exc}") from exc
    if document.get("schema_version") != 2 or not isinstance(document.get("project"), dict):
        raise IntakeError("proposed manifest must use schema_version=2 and contain [project]")
    current = target.read_text(encoding="utf-8") if target.is_file() else ""
    current_hash = hashlib.sha256(current.encode("utf-8")).hexdigest() if target.is_file() else None
    if expected_sha256 is not None and current_hash != expected_sha256:
        raise IntakeError("project manifest changed after preview")
    difference = "".join(difflib.unified_diff(
        current.splitlines(keepends=True), content.splitlines(keepends=True),
        fromfile="fpga-project.toml (current)", tofile="fpga-project.toml (proposed)",
    ))
    return {
        "project_root": str(root), "target": str(target), "exists": target.is_file(),
        "current_sha256": current_hash,
        "proposed_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "diff": difference, "write_required": current != content,
    }


def apply_manifest_write(
    project_root: str | Path,
    content: str,
    state_dir: str | Path,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Atomically apply a reviewed manifest and keep replaced content in host state."""
    preview = preview_manifest_write(project_root, content, expected_sha256)
    if preview["exists"] and expected_sha256 is None:
        raise IntakeError("Updating an existing manifest requires the current SHA-256 from manifest-preview")
    target = Path(preview["target"])
    if not preview["write_required"]:
        return {**preview, "status": "unchanged", "backup": None}
    backup: Path | None = None
    if target.is_file():
        backup_root = Path(state_dir).expanduser().resolve() / "config-backups"
        backup_root.mkdir(parents=True, exist_ok=True)
        backup = backup_root / f"{preview['current_sha256']}.fpga-project.toml"
        if not backup.exists():
            fd, backup_temp = tempfile.mkstemp(prefix=".config-backup-", dir=backup_root)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(target.read_bytes())
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(backup_temp, backup)
            finally:
                if os.path.exists(backup_temp):
                    os.unlink(backup_temp)
    fd, temporary_name = tempfile.mkstemp(prefix=".fpga-project-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return {**preview, "status": "written", "backup": str(backup) if backup else None}
