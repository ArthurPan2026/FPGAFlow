"""发现 AMD 主机工具链并检查版本锁。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import os
import shutil
from typing import Sequence

from .runner import run_command


_FATAL_OUTPUT = re.compile(r"^\s*(?:error|fatal)(?:\s*[:\[]|\s)", re.IGNORECASE)


@dataclass(frozen=True)
class ToolchainResult:
    name: str
    configured_command: str
    resolved_command: str | None
    expected_version: str | None
    reported_version: str | None
    status: str
    detail: str

    @property
    def ok(self) -> bool:
        return self.status in {"ok", "warning"}


def discover_toolchain_executable(name: str, command: str, roots: Sequence[Path] = (),
                                   expected_version: str | None = None) -> str | None:
    """Resolve AMD executables from configured installation roots when PATH is sparse."""
    resolved = shutil.which(command)
    if resolved:
        return resolved
    configured = Path(command).expanduser()
    if configured.is_absolute() and configured.is_file():
        return str(configured.resolve())
    binary = configured.name
    names = (binary, binary + ".bat", binary + ".exe")
    def vendor_paths(folders: Sequence[str], executables: Sequence[str]) -> tuple[str, ...]:
        return tuple(f"{folder + '/' if folder else ''}bin/{tool}"
                     for folder in folders for tool in executables)

    aliases = {
        "vivado": vendor_paths(("Vivado", ""), ("vivado", "vivado.bat", "vivado.exe")),
        "vitis": vendor_paths(("Vitis", ""), ("vitis", "vitis.bat", "vitis.exe")),
        "vitis_hls": vendor_paths(("Vitis", "Vivado", ""), ("vitis_hls", "vitis_hls.bat", "vitis_hls.exe")),
        "bootgen": vendor_paths(("Vitis", "Vivado", ""), ("bootgen", "bootgen.bat", "bootgen.exe")),
    }
    relative_candidates = aliases.get(name.casefold(), tuple(f"bin/{item}" for item in names))
    search_roots = list(roots)
    default_root = Path("/tools/AMDDesignTools")
    if default_root.is_dir() and default_root not in search_roots:
        search_roots.append(default_root)
    candidates: list[Path] = []
    for root_value in search_roots:
        root = Path(root_value).expanduser()
        if not root.is_dir():
            continue
        candidates.extend(root / item for item in relative_candidates)
        candidates.extend(root / "bin" / item for item in names)
        try:
            versions = [item for item in root.iterdir() if item.is_dir()]
        except OSError:
            versions = []
        versions.sort(key=lambda item: tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                                             for part in re.split(r"([0-9]+)", item.name)), reverse=True)
        for version_dir in versions:
            candidates.extend(version_dir / item for item in relative_candidates)
            candidates.extend(version_dir.glob(f"*/bin/{binary}"))
    existing = [candidate.resolve() for candidate in candidates if candidate.is_file()
                and (os.name == "nt" or os.access(candidate, os.X_OK))]
    if not existing:
        return None
    if expected_version:
        matching = [item for item in existing if expected_version.casefold() in str(item).casefold()]
        if matching:
            return str(matching[0])
    existing.sort(key=lambda item: str(item), reverse=True)
    return str(existing[0])


def probe_toolchain(
    name: str,
    command: str,
    version_args: Sequence[str] = ("--version",),
    expected_version: str | None = None,
    *,
    cwd: Path,
    log_dir: Path | None = None,
    failure_markers: Sequence[str] = (),
    search_roots: Sequence[Path] = (),
) -> ToolchainResult:
    """解析可执行程序，检查退出状态、致命输出和版本锁。"""
    resolved = discover_toolchain_executable(name, command, search_roots, expected_version)
    if resolved is None:
        return ToolchainResult(name, command, None, expected_version, None, "missing",
                               f"未找到可执行程序：{command}")
    result = run_command([resolved, *version_args], cwd=cwd, timeout_seconds=30, log_dir=log_dir)
    reported = (result.stdout + "\n" + result.stderr).strip()
    if not result.succeeded:
        return ToolchainResult(name, command, resolved, expected_version, reported or None, "error",
                               result.error or f"版本查询命令退出码为 {result.exit_code}")
    fatal_lines = [line.strip() for line in reported.splitlines() if _FATAL_OUTPUT.match(line)]
    configured_failures = [marker for marker in failure_markers if marker and marker in reported]
    if configured_failures:
        return ToolchainResult(name, command, resolved, expected_version, reported, "error",
                               "版本查询输出包含配置的失败标记：" + "；".join(configured_failures[:5]))
    if fatal_lines:
        display_only = all("cannot open display" in line.lower() for line in fatal_lines)
        if display_only and (not expected_version or expected_version in reported):
            return ToolchainResult(name, command, resolved, expected_version, reported, "warning",
                                   "版本已识别，但出现 Cannot open DISPLAY；阶段命令仍需自行验证")
        return ToolchainResult(name, command, resolved, expected_version, reported, "error",
                               "版本查询输出包含错误信息：" + "；".join(fatal_lines[:5]))
    if expected_version and expected_version not in reported:
        return ToolchainResult(name, command, resolved, expected_version, reported, "mismatch",
                               f"输出中未找到预期版本标记 {expected_version!r}")
    return ToolchainResult(name, command, resolved, expected_version, reported, "ok", "版本探测通过")
