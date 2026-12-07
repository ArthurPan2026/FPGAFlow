"""Constrained Vivado read-only compile-order inspection."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid
from typing import Any

from .engine import FlowEngine
from .toolchains import discover_toolchain_executable, probe_toolchain
from .runner import run_command


_TCL = r'''set project_path [lindex $argv 0]
set used_in [lindex $argv 1]
open_project -read_only $project_path
proc fpga_emit_file {kind file} {
    set path [file normalize $file]
    set library ""
    set file_type ""
    catch {set library [get_property LIBRARY $file]}
    catch {set file_type [get_property FILE_TYPE $file]}
    set enc_path [binary encode base64 -maxlen 0 [encoding convertto utf-8 $path]]
    set enc_library [binary encode base64 -maxlen 0 [encoding convertto utf-8 $library]]
    set enc_type [binary encode base64 -maxlen 0 [encoding convertto utf-8 $file_type]]
    puts "FPGA_FLOW_FILE\t$kind\t$enc_path\t$enc_library\t$enc_type"
}
foreach file [get_files -compile_order sources -used_in $used_in] {
    fpga_emit_file source $file
}
foreach file [get_files -compile_order constraints -used_in $used_in] {
    fpga_emit_file constraint $file
}
close_project
puts "FPGA_FLOW_INVENTORY_COMPLETE"
quit
'''


class VivadoInventoryError(ValueError):
    """Vivado project inspection could not be completed safely."""


def _inside_project(root: Path, xpr: str | Path) -> Path:
    supplied = Path(xpr).expanduser()
    candidate = supplied if supplied.is_absolute() else root / supplied
    try:
        lexical_relative = candidate.relative_to(root)
        current = root.resolve(strict=True)
        for part in lexical_relative.parts:
            current = current / part
            if current.is_symlink():
                raise VivadoInventoryError("XPR path may not cross a symlink")
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
    except VivadoInventoryError:
        raise
    except (OSError, ValueError) as exc:
        raise VivadoInventoryError("XPR must be an existing project-local file") from exc
    if resolved.suffix.casefold() != ".xpr" or not resolved.is_file():
        raise VivadoInventoryError("XPR must be a regular, project-local .xpr file")
    return resolved


def _decode(value: str) -> str:
    return base64.b64decode(value.encode("ascii"), validate=True).decode("utf-8", errors="replace")


def inspect_vivado_project(engine: FlowEngine, xpr: str | Path, *, used_in: str = "synthesis",
                           timeout_seconds: int = 180) -> dict[str, Any]:
    """Open an XPR read-only and ask Vivado for ordered source/constraint files."""
    if used_in not in {"synthesis", "simulation", "implementation"}:
        raise VivadoInventoryError("used_in must be synthesis, simulation or implementation")
    root = engine.profile.root.resolve(strict=True)
    project_file = _inside_project(root, xpr)
    tool = engine.profile.toolchains.get("vivado")
    configured = tool.command[0] if tool and tool.command else "vivado"
    expected = tool.expected_version if tool else None
    executable = discover_toolchain_executable("vivado", configured,
        engine.profile.toolchain_roots, expected)
    if executable is None:
        raise VivadoInventoryError(f"Cannot resolve Vivado executable {configured!r}")
    version_executable = executable
    version_args = (*tool.command[1:], *(tool.version_args if tool else ("-version",)))
    if tool and tool.version_command:
        version_executable = discover_toolchain_executable("vivado", tool.version_command[0],
            engine.profile.toolchain_roots, expected) or tool.version_command[0]
        version_args = tool.version_command[1:]
    run_id = uuid.uuid4().hex
    state_root = engine.profile.state_dir or engine.profile.output_dir / "state"
    diagnostic_dir = state_root / "diagnostics" / f"vivado-project-{run_id}"
    diagnostic_dir.mkdir(parents=True, exist_ok=False)
    probe = probe_toolchain("vivado", version_executable, version_args, expected,
        cwd=diagnostic_dir, log_dir=diagnostic_dir / "toolchain",
        failure_markers=tool.failure_markers if tool else (),
        search_roots=engine.profile.toolchain_roots)
    if not probe.ok:
        result = {"status": "failed", "error": probe.detail, "toolchain": probe.__dict__}
        (diagnostic_dir / "report.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return {**result, "diagnostic_dir": str(diagnostic_dir)}

    with tempfile.TemporaryDirectory(prefix=".vivado-read-only-", dir=state_root) as temporary:
        temporary_root = Path(temporary)
        script = temporary_root / "inventory.tcl"
        script.write_text(_TCL, encoding="utf-8", newline="\n")
        command = [executable, *(tool.command[1:] if tool else ()),
                   "-mode", "batch", "-nolog", "-nojournal",
                   "-notrace", "-source", str(script), "-tclargs", str(project_file), used_in]
        process = run_command(command, cwd=temporary_root, timeout_seconds=timeout_seconds,
                              log_dir=diagnostic_dir / "query")
    records = []
    marker_seen = False
    for line in process.stdout.splitlines():
        if line.strip() == "FPGA_FLOW_INVENTORY_COMPLETE":
            marker_seen = True
        if not line.startswith("FPGA_FLOW_FILE\t"):
            continue
        fields = line.split("\t")
        if len(fields) != 5:
            continue
        try:
            kind, path_text, library, file_type = fields[1], _decode(fields[2]), _decode(fields[3]), _decode(fields[4])
        except (ValueError, UnicodeError):
            continue
        resolved = Path(path_text).resolve(strict=False)
        try:
            relative = resolved.relative_to(root).as_posix()
            within_project = True
        except ValueError:
            relative = None
            within_project = False
        digest = None
        if within_project and resolved.is_file() and not resolved.is_symlink():
            hasher = hashlib.sha256()
            with resolved.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(chunk)
            digest = hasher.hexdigest()
        records.append({"kind": kind, "path": path_text, "project_relative_path": relative,
                        "within_project": within_project, "sha256": digest,
                        "library": library, "file_type": file_type,
                        "source": "Vivado get_files -compile_order"})
    succeeded = process.succeeded and marker_seen
    result = {
        "schema_version": 1, "status": "succeeded" if succeeded else "failed",
        "run_id": run_id, "project_root": str(root), "xpr": str(project_file), "used_in": used_in,
        "project_opened_read_only": True, "toolchain": {
            "resolved_command": probe.resolved_command, "reported_version": probe.reported_version,
            "expected_version": probe.expected_version, "status": probe.status,
        },
        "compile_order": {"sources": [item for item in records if item["kind"] == "source"],
                          "constraints": [item for item in records if item["kind"] == "constraint"]},
        "command_succeeded": process.succeeded, "completion_marker_seen": marker_seen,
        "exit_code": process.exit_code, "timed_out": process.timed_out,
        "error": process.error, "stdout_log": str(diagnostic_dir / "query" / "stdout.log"),
        "stderr_log": str(diagnostic_dir / "query" / "stderr.log"),
        "diagnostic_dir": str(diagnostic_dir),
    }
    (diagnostic_dir / "report.json").write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                                                   encoding="utf-8")
    return result
