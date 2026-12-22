"""面向不同 AMD FPGA 项目的构建、验证与板级部署编排引擎。"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import replace
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from string import Formatter
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
from contextvars import copy_context
import uuid

from . import __version__ as FPGA_FLOW_VERSION
from .config import ProfileError, topological_order
from .bundle import BundleError, artifact_producers, record_bundle_cold_boot, record_bundle_deployment, refresh_bundle
from .external import ExternalDependencyError, dependency_path, stage_external_hashes
from .fingerprint import (
    FingerprintError,
    expand_inputs,
    hash_artifact,
    hash_artifacts,
    hash_inputs,
    sha256_file,
    sha256_json,
    stage_fingerprint,
)
from .manifest import ManifestError, ManifestStore, SCHEMA_VERSION, utc_now
from .locking import ProjectRunLock, RunLockError
from .models import FlowConfig, StageConfig
from .project import inventory_data, inventory_toml, project_context
from .runner import CommandResult, run_command
from .toolchains import ToolchainResult, discover_toolchain_executable, probe_toolchain
from .workspace import logical_path, output_paths, run_workspace
from .export import export_bundle


class FlowError(RuntimeError):
    """Flow 操作失败时使用的稳定、机器可读异常。"""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class StageProvider(Protocol):
    """AMD 工具及板卡操作提供器的接口。"""
    def execute(self, stage: StageConfig, profile: FlowConfig, run_dir: Path, target: str | None) -> CommandResult: ...


_PROVIDER_REGISTRY: dict[str, StageProvider] = {}


def register_provider(name: str, provider: StageProvider) -> None:
    if not name or name == "command":
        raise ValueError("提供器名称不能为空，也不能覆盖内置的 command runner")
    _PROVIDER_REGISTRY[name] = provider


def clear_providers_for_tests() -> None:
    _PROVIDER_REGISTRY.clear()


def _new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:10]


def _runner_name(stage: StageConfig) -> str:
    return str(getattr(stage, "runner", "command") or "command")


def _stage_options(stage: StageConfig) -> Mapping[str, Any]:
    value = getattr(stage, "options", {})
    return value if isinstance(value, Mapping) else {}


def _target_profile_fingerprint(profile: FlowConfig, stage: StageConfig, target: str | None) -> dict[str, Any]:
    if target is None:
        return {}
    target_profile = profile.targets.get(target, {})
    if not isinstance(target_profile, Mapping):
        return {}
    explicit = target_profile.get("hardware_identity")
    if isinstance(explicit, Mapping):
        identity = dict(explicit)
    else:
        identity_keys = {"family", "part", "board_part", "device", "board_id"}
        identity = {key: target_profile[key] for key in sorted(identity_keys) if key in target_profile}
    runner = _runner_name(stage)
    if stage.kind in {"build", "test"}:
        return {"hardware_identity": identity}
    transport_keys: set[str] | None = None
    if runner == "amd.zynq.jtag":
        transport_keys = {
            "jtag", "jtag_target", "ps_target_pattern", "pl_target_pattern", "cpu_target_pattern",
            "hw_server_url", "server_url", "ps_init_commands", "run_ms",
        }
    elif runner == "amd.qspi.program":
        transport_keys = {
            "qspi", "flash_type", "offset", "flash_size_bytes", "target_device_name",
            "target_name_contains", "target_idcode", "server_url", "hw_server_url",
        }
    elif runner == "amd.uart.commands":
        transport_keys = {
            "uart", "serial", "serial_number", "serial_id", "vid", "pid", "interface", "port",
            "baud", "baudrate", "prompt_regex", "line_ending", "timeout_seconds",
            "write_timeout_seconds", "idle_seconds",
        }
    if transport_keys is not None:
        transport = {key: target_profile[key] for key in sorted(transport_keys) if key in target_profile}
        return {"hardware_identity": identity, "transport_profile": transport}
    # 自定义运行时检查或部署命令可能会使用 profile 中的任意数据。
    return {"hardware_identity": identity, "target_profile": dict(target_profile)}


def _stage_contract(profile: FlowConfig, stage: StageConfig, target: str | None) -> dict[str, Any]:
    try:
        cwd = stage.cwd.relative_to(profile.root).as_posix()
    except ValueError:
        cwd = str(stage.cwd)
    contract = {
        "name": stage.name, "kind": stage.kind, "runner": _runner_name(stage),
        "options": dict(_stage_options(stage)), "needs": list(stage.needs),
        "inputs": list(stage.inputs), "outputs": list(stage.outputs),
        "command": list(stage.command), "cwd": cwd,
        "toolchains": list(stage.toolchains),
        "toolchain_locks": {name: profile.toolchains[name].expected_version for name in stage.toolchains},
        "toolchain_specs": {
            name: {
                "command": list(profile.toolchains[name].command),
                "version_command": list(profile.toolchains[name].version_command)
                if getattr(profile.toolchains[name], "version_command", None) is not None else None,
                "version_args": list(profile.toolchains[name].version_args),
                "expected_version": profile.toolchains[name].expected_version,
            }
            for name in stage.toolchains
        },
        "env": dict(stage.env), "timeout_seconds": stage.timeout_seconds,
        "success_markers": list(stage.success_markers),
        "failure_markers": list(stage.failure_markers),
        "target": stage.target, "target_context": target,
        "target_profile": _target_profile_fingerprint(profile, stage, target),
        "destructive": stage.destructive,
    }
    # Empty declarations must preserve fingerprints created by earlier Flow versions.
    if stage.mutable_inputs:
        contract["mutable_inputs"] = list(stage.mutable_inputs)
    if stage.external_inputs:
        contract["external_inputs"] = {
            name: {"revision": profile.external_dependencies[name].revision,
                   "inputs": list(profile.external_dependencies[name].inputs),
                   "ignored_committed_paths": list(profile.external_dependencies[name].ignored_committed_paths),
                   "environment_variable": profile.external_dependencies[name].environment_variable}
            for name in stage.external_inputs
        }
    if profile.project_descriptor is not None:
        contract["project_context"] = project_context(profile.project_descriptor, stage.name)
        if profile.project_descriptor.ip is not None:
            from .ip_gates import metrics
            contract["ip_metrics"] = metrics(profile).get(stage.name, [])
    return contract


def _config_summary(profile: FlowConfig) -> dict[str, Any]:
    return {"source": profile.local_config_source, "loaded": profile.local_config_loaded,
            "adjacent_ignored": profile.adjacent_config_ignored}


def _cache_difference(state: Path, record: Mapping[str, Any], contract: Mapping[str, Any],
                      inputs: Mapping[str, str], dependencies: Mapping[str, Any],
                      versions: Mapping[str, str]) -> str | None:
    """Explain a miss from a verified snapshot. Never use a snapshot to grant reuse."""
    run_id = record.get("run_id")
    if not isinstance(run_id, str) or not run_id or not all(c.isalnum() or c == "-" for c in run_id):
        return None
    try:
        old = json.loads((state / "inputs" / f"{run_id}.json").read_text(encoding="utf-8"))
        if not isinstance(old, dict) or not all(isinstance(old.get(k), dict)
                                                for k in ("contract", "inputs", "dependencies", "tools")):
            return None
        before = old["contract"]
        if stage_fingerprint(before, old["inputs"], old["dependencies"], old["tools"]) != record["fingerprint"]:
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    changes = []
    if old["inputs"] != inputs:
        changes.append("输入文件")
    if old["dependencies"] != dependencies:
        changes.append("上游产物或指纹")
    if old["tools"] != versions:
        changes.append("工具版本")
    # Only emit known categories. Never expose command lines, selectors or env values.
    if before != contract:
        keys = {k for k in set(before) | set(contract) if before.get(k) != contract.get(k)}
        for key, label in (("project_context", "工程配置"), ("target_profile", "目标配置"),
                           ("toolchain_specs", "工具配置"), ("env", "阶段环境"), ("command", "命令")):
            if key in keys:
                changes.append(label)
                keys.remove(key)
        if keys:
            changes.append("阶段契约")
    return f"相对 {run_id} 已改变的项目为 " + "、".join(changes) if changes else None


def _stage_input_hashes(profile: FlowConfig, stage: StageConfig) -> dict[str, str]:
    inputs = hash_inputs(profile.root, stage.inputs, require_matches=bool(stage.inputs))
    inputs.update(stage_external_hashes(profile, stage.external_inputs))
    if getattr(profile.project_descriptor, "ip", None) is not None:
        from .ip_gates import preflight
        checked = preflight(profile)
        inputs.update(checked["contracts"])
        inputs.update(checked["constraints"])
    return dict(sorted(inputs.items()))


def _format_value(value: str, fields: Mapping[str, str], where: str) -> str:
    allowed = {"root", "out_dir", "run_dir", "target"}
    try:
        for _, field, _, _ in Formatter().parse(value):
            if field is not None and field not in allowed:
                raise FlowError("FLOW-PLACEHOLDER", f"未知占位符 {{{field}}}（位置：{where}）")
        return value.format_map(fields)
    except (KeyError, ValueError) as exc:
        if isinstance(exc, FlowError):
            raise
        raise FlowError("FLOW-PLACEHOLDER", f"{where} 中的占位符无效：{exc}") from exc


def _format_argv(argv: Sequence[str], fields: Mapping[str, str]) -> tuple[str, ...]:
    if not argv:
        raise FlowError("FLOW-COMMAND-EMPTY", "命令执行器需要非空 argv")
    return tuple(_format_value(item, fields, f"argv[{index}]") for index, item in enumerate(argv))


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _write_text_atomic(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(value, encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def _write_failure_logs(run_dir: Path, command: Sequence[str], message: str, started: str) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "stdout.log").write_text("", encoding="utf-8")
    (run_dir / "stderr.log").write_text(message + "\n", encoding="utf-8")
    _write_json(run_dir / "command.json", {"argv": list(command), "started_without_runner": True})
    _write_json(run_dir / "execution.json", {"started_at_utc": started, "completed_at_utc": utc_now(),
                                               "exit_code": 1, "timed_out": False, "succeeded": False,
                                               "error": message})


def _write_provider_logs(run_dir: Path, stage: StageConfig, target: str | None, result: CommandResult) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "stdout.log").write_text(result.stdout, encoding="utf-8")
    (run_dir / "stderr.log").write_text(result.stderr, encoding="utf-8")
    _write_json(run_dir / "command.json", {"argv": list(result.command), "runner": _runner_name(stage),
                                            "stage": stage.name, "target": target, "cwd": str(result.cwd)})
    _write_json(run_dir / "execution.json", {"started_at_utc": result.started_at_utc,
                                              "completed_at_utc": result.completed_at_utc,
                                              "elapsed_seconds": result.elapsed_seconds,
                                              "exit_code": result.exit_code, "timed_out": result.timed_out,
                                              "succeeded": result.succeeded, "error": result.error})


def _tool_version_value(result: ToolchainResult) -> str:
    return f"{result.resolved_command or ''}\n{result.reported_version or ''}"


def _expand_output_patterns(root: Path, patterns: Sequence[str]) -> tuple[list[str], dict[str, list[str]]]:
    """将每个必需输出模式解析为项目内的具体产物路径。"""
    base = root.resolve(strict=True)
    concrete: set[str] = set()
    by_pattern: dict[str, list[str]] = {}
    for pattern in patterns:
        rel = Path(pattern)
        if rel.is_absolute() or ".." in rel.parts or chr(92) in pattern:
            raise FlowError("FLOW-OUTPUT-PATH", f"输出模式不安全：{pattern!r}")
        try:
            matches = list(base.glob(pattern))
        except (OSError, ValueError) as exc:
            raise FlowError("FLOW-OUTPUT-PATH", f"输出模式 {pattern!r} 无效：{exc}") from exc
        names: list[str] = []
        for match in matches:
            try:
                name = match.relative_to(base).as_posix()
            except ValueError as exc:
                raise FlowError("FLOW-OUTPUT-PATH", f"输出路径超出项目根目录：{pattern!r}") from exc
            names.append(name)
            concrete.add(name)
        if not names:
            raise FlowError("FLOW-OUTPUT-MISSING", f"必需输出模式没有匹配到产物：{pattern}")
        by_pattern[pattern] = sorted(set(names))
    return sorted(concrete), by_pattern


def _outputs_match(record: Mapping[str, Any], fingerprint: str, patterns: Sequence[str], root: Path) -> bool:
    if record.get("status") != "succeeded" or record.get("fingerprint") != fingerprint:
        return False
    expected = record.get("outputs")
    if not isinstance(expected, Mapping):
        return False
    try:
        concrete, per_pattern = _expand_output_patterns(root, output_paths(record, patterns))
        if any(not matches for matches in per_pattern.values()):
            return False
        if set(concrete) != {str(name) for name in expected}:
            return False
        actual = hash_artifacts(root, concrete)
    except (FlowError, FingerprintError, OSError, ValueError):
        return False
    return all(isinstance(value, str) and actual.get(str(name)) == value for name, value in expected.items())


def _evidence_hashes(root: Path, run_dir: Path) -> dict[str, str]:
    """对运行中的所有证据文件计算哈希，但不包含不可变 run.json 本身。"""
    relative = run_dir.resolve(strict=True).relative_to(root.resolve(strict=True)).as_posix()
    files = expand_inputs(root, [f"{relative}/**"], require_matches=False)
    selected = [path.relative_to(root.resolve()).as_posix() for path in files
                if path.name != "run.json" and "work" not in path.relative_to(run_dir).parts]
    return hash_artifacts(root, selected) if selected else {}


def _evidence_status(root: Path, record: Mapping[str, Any] | None, store: ManifestStore) -> str:
    if not isinstance(record, Mapping):
        return "missing"
    evidence = record.get("evidence")
    run_id = record.get("run_id")
    if not isinstance(evidence, Mapping) or not isinstance(run_id, str):
        return "unrecorded"
    try:
        run_dir = store.run_path(run_id).parent
        current = _evidence_hashes(root, run_dir)
    except (ManifestError, FingerprintError, OSError, ValueError):
        return "tampered-or-missing"
    if current == dict(evidence):
        return "verified"
    return "tampered-or-missing"


def _file_contains(path: Path, marker: str) -> bool:
    needle = marker.encode("utf-8")
    overlap = b""
    try:
        with path.open("rb") as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    return False
                data = overlap + chunk
                if needle in data:
                    return True
                overlap = data[-max(0, len(needle) - 1):] if len(needle) > 1 else b""
    except OSError:
        return False


def _marker_in_logs(run_dir: Path, marker: str, fallback: str) -> bool:
    if marker in fallback:
        return True
    for path in run_dir.rglob("*"):
        if path.is_file() and path.name in {"stdout.log", "stderr.log"} and _file_contains(path, marker):
            return True
    return False


def _output_patterns_overlap(left: str, right: str) -> bool:
    def split(pattern: str) -> tuple[tuple[str, ...], bool]:
        parts = tuple(part for part in pattern.replace("\\", "/").split("/") if part)
        prefix = []
        wildcard = False
        for part in parts:
            if any(char in part for char in "*?[]"):
                wildcard = True
                break
            prefix.append(part)
        return tuple(prefix if wildcard else parts), wildcard

    left_base, left_wild = split(left)
    right_base, right_wild = split(right)
    if not left_wild and not right_wild:
        return (left_base == right_base
                or left_base == right_base[:len(left_base)]
                or right_base == left_base[:len(right_base)])
    shorter, longer = (left_base, right_base) if len(left_base) <= len(right_base) else (right_base, left_base)
    return longer[:len(shorter)] == shorter


class FlowEngine:
    """按项目定义的阶段图执行任务，并记录缓存与运行来源。"""
    def __init__(self, profile: FlowConfig, *, providers: Mapping[str, StageProvider] | None = None,
                 progress_callback: Callable[[Mapping[str, Any]], None] | None = None):
        self.profile = profile
        self.store = ManifestStore(
            profile.root,
            profile.output_dir,
            profile.project_name,
            state_dir=profile.state_dir,
        )
        self.providers = dict(_PROVIDER_REGISTRY)
        if providers:
            self.providers.update(providers)
        self.progress_callback = progress_callback
        self._active_run_lock: ProjectRunLock | None = None
        self._wait_lock_current = False
        self._completed_in_session: set[str] = set()
        self._session_lock = threading.RLock()
        self._session_tool_probes: dict[str, tuple[ToolchainResult, str]] = {}

    @classmethod
    def from_file(cls, config_path: str | Path = "fpga-flow.toml", *,
                  providers: Mapping[str, StageProvider] | None = None,
                  progress_callback: Callable[[Mapping[str, Any]], None] | None = None) -> "FlowEngine":
        from .config import load_profile
        return cls(load_profile(config_path), providers=providers, progress_callback=progress_callback)

    def _write_project_inventory(
        self,
        *,
        current_stage: str | None = None,
        current_status: str | None = None,
        current_run_id: str | None = None,
        run_dir: Path | None = None,
    ) -> Path:
        descriptor = self.profile.project_descriptor
        if descriptor is None:
            raise FlowError("FLOW-PROJECT-DESCRIPTOR", "project inventory requires fpga-project.toml")
        manifest = self.store.load()
        stages = manifest.get("stages", {})
        if not isinstance(stages, Mapping):
            stages = {}
        contents = inventory_toml(inventory_data(
            descriptor,
            stages,
            current_stage=current_stage,
            current_status=current_status,
            current_run_id=current_run_id,
        ))
        destination = self.profile.output_dir / "project-inventory.toml"
        _write_text_atomic(destination, contents)
        if run_dir is not None:
            _write_text_atomic(run_dir / "project-inventory.toml", contents)
        return destination

    def write_project_inventory(self, *, wait_lock: bool = False) -> dict[str, Any]:
        with self._mutation_guard("inventory", wait_lock=wait_lock):
            path = self._write_project_inventory()
        descriptor = self.profile.project_descriptor
        assert descriptor is not None
        data = inventory_data(descriptor, self.store.load().get("stages", {}))
        return {
            "status": "succeeded",
            "project": self.profile.project_name,
            "path": str(path),
            "source_count": len(data["sources"]),
            "test_count": len(data["tests"]),
        }

    def _notify(self, event: Mapping[str, Any]) -> None:
        if self.progress_callback is None:
            return
        try:
            self.progress_callback(dict(event))
        except Exception:
            pass

    @contextmanager
    def _mutation_guard(self, action: str, *, wait_lock: bool = False) -> Iterator[ProjectRunLock]:
        lock = ProjectRunLock(self.store.lock_path, action=action, wait=wait_lock)
        try:
            lock.__enter__()
        except RunLockError as exc:
            raise FlowError("FLOW-LOCK-BUSY", str(exc)) from exc
        previous_wait = self._wait_lock_current
        self._active_run_lock = lock
        self._wait_lock_current = wait_lock
        with self._session_lock:
            self._completed_in_session.clear()
            self._session_tool_probes.clear()
        try:
            yield lock
        finally:
            self._wait_lock_current = previous_wait
            self._active_run_lock = None
            lock.__exit__(None, None, None)

    def _target_resource_lock_path(self, target: str | None) -> Path | None:
        if target is None:
            return None
        profile = self.profile.targets.get(target)
        if not isinstance(profile, Mapping):
            return None
        identity = profile.get("hardware_identity")
        if isinstance(identity, Mapping) and identity:
            stable = dict(identity)
        else:
            stable = {
                key: profile[key] for key in ("board_id", "serial_number", "jtag_id", "target_id", "device_id")
                if key in profile
            }
            for section_name in ("uart", "jtag"):
                section = profile.get(section_name)
                if isinstance(section, Mapping):
                    keys = ("serial_number", "serial_id", "port", "vid", "pid", "interface",
                            "target_id", "idcode", "device_id")
                    values = {key: section[key] for key in keys if key in section}
                    if values:
                        stable[section_name] = values
        if not stable:
            return None
        digest = sha256_json(stable)
        override = os.environ.get("FPGA_FLOW_LOCK_DIR")
        if override:
            root = Path(override).expanduser()
        elif os.name == "nt":
            root = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "FPGAFlow" / "target-locks"
        else:
            root = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "fpga-flow" / "target-locks"
        return root / f"{digest}.lock"

    @contextmanager
    def _stage_target_lock(self, stage: StageConfig, target: str | None, run_id: str) -> Iterator[None]:
        if stage.kind not in {"deploy", "validate"}:
            yield
            return
        lock_path = self._target_resource_lock_path(stage.target or target)
        if lock_path is None:
            yield
            return
        lock = ProjectRunLock(lock_path, action=f"{stage.kind}:{stage.name}", wait=self._wait_lock_current)
        try:
            with lock:
                lock.set_stage(stage.name, run_id)
                lock.set_run(run_id)
                try:
                    yield
                finally:
                    lock.clear_stage(run_id)
        except RunLockError as exc:
            raise FlowError("FLOW-TARGET-LOCK-BUSY", str(exc)) from exc

    def _check_side_effects(self, stages: Sequence[str], allow_side_effects: bool) -> None:
        required = [(name, self.profile.stages[name].side_effects) for name in stages
                    if self.profile.stages[name].side_effects]
        if required and not allow_side_effects:
            detail = "; ".join(f"{name}={','.join(effects)}" for name, effects in required)
            raise FlowError("FLOW-SIDE-EFFECT-ACK",
                            "运行这些阶段前必须显式传入 --allow-side-effects：" + detail)

    def _target(self, requested: str | None, stage: StageConfig | None = None) -> str | None:
        selected = requested or (stage.target if stage else None) or self.profile.default_target
        if requested is not None and requested not in self.profile.targets:
            raise FlowError("FLOW-TARGET-UNKNOWN", f"未知目标 profile：{requested}")
        if selected is not None and selected not in self.profile.targets:
            raise FlowError("FLOW-TARGET-UNKNOWN", f"未知目标 profile：{selected}")
        if stage and stage.target and requested and stage.target != requested:
            raise FlowError("FLOW-TARGET-MISMATCH", f"阶段 {stage.name!r} 固定使用目标 {stage.target!r}，不能改用 {requested!r}")
        return selected

    def _toolchain_command(self, name: str) -> tuple[str, tuple[str, ...]]:
        config = self.profile.toolchains[name]
        if config.version_command:
            command, args = config.version_command[0], tuple(config.version_command[1:])
        else:
            command, args = config.command[0], (*config.command[1:], *config.version_args)
        resolved = discover_toolchain_executable(name, command, self.profile.toolchain_roots,
                                                  config.expected_version)
        return resolved or command, args

    def _toolchain_probe_identity(
        self, name: str, config: Any, probe_command: str, probe_args: Sequence[str]
    ) -> str:
        def executable_signature(command: str) -> dict[str, Any]:
            resolved = discover_toolchain_executable(
                name, command, self.profile.toolchain_roots, config.expected_version
            ) or command
            executable = Path(resolved).expanduser().resolve(strict=False)
            try:
                stat = executable.stat() if executable.is_file() else None
            except OSError:
                stat = None
            return {
                "path": str(executable),
                "stat": [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns] if stat else None,
            }

        # Include both the version-probe executable and the executable that
        # performs the actual stage. Some providers probe Vitis for a sibling
        # tool such as program_flash.
        return sha256_json({
            "schema_version": 1,
            "name": name,
            "probe_executable": executable_signature(probe_command),
            "probe_args": list(probe_args),
            "stage_executable": executable_signature(config.command[0]),
            "stage_args": list(config.command[1:]),
            "expected_version": config.expected_version,
            "failure_markers": list(config.failure_markers),
            "toolchain_roots": [str(Path(root).expanduser().resolve(strict=False))
                                 for root in self.profile.toolchain_roots],
        })

    def _toolchain_probe_cache_path(self, identity: str) -> Path:
        return self.store._safe_state_path("toolchain-probes", f"{identity}.json")

    def _read_toolchain_probe_cache(
        self, identity: str
    ) -> tuple[ToolchainResult, str, str] | None:
        path = self._toolchain_probe_cache_path(identity)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None
        if (not isinstance(record, Mapping) or
            record.get("schema_version") != 1 or record.get("identity") != identity):
            return None
        probe_data = record.get("probe")
        if not isinstance(probe_data, Mapping):
            return None
        try:
            probe = ToolchainResult(**dict(probe_data))
        except TypeError:
            return None
        producer_run = record.get("producer_run_id")
        cached_at = record.get("cached_at_utc")
        if (not probe.ok or probe.expected_version is None or
                not isinstance(producer_run, str) or not isinstance(cached_at, str)):
            return None
        return probe, producer_run, cached_at

    def _write_toolchain_probe_cache(
        self, identity: str, probe: ToolchainResult, producer_run_id: str
    ) -> None:
        if not probe.ok or probe.expected_version is None:
            return
        path = self._toolchain_probe_cache_path(identity)
        record = {
            "schema_version": 1,
            "identity": identity,
            "cached_at_utc": utc_now(),
            "producer_run_id": producer_run_id,
            "probe": {
                "name": probe.name,
                "configured_command": probe.configured_command,
                "resolved_command": probe.resolved_command,
                "expected_version": probe.expected_version,
                "reported_version": probe.reported_version,
                "status": probe.status,
                "detail": probe.detail,
            },
        }
        _write_text_atomic(path, json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n")

    def _probe_stage_toolchains(self, stage: StageConfig, run_dir: Path) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        versions: dict[str, str] = {}
        details: dict[str, dict[str, Any]] = {}
        for name in stage.toolchains:
            config = self.profile.toolchains[name]
            command, version_args = self._toolchain_command(name)
            identity = self._toolchain_probe_identity(name, config, command, version_args)
            cache_source = "fresh"
            with self._session_lock:
                cached = self._session_tool_probes.get(identity)
                if cached is not None:
                    probe, producer_run = cached
                    cache_source = "current-operation"
                    _write_json(run_dir / "toolchains" / name / "probe-reference.json",
                        {"run_id": producer_run, "identity": identity, "scope": cache_source})
                else:
                    persistent = self._read_toolchain_probe_cache(identity)
                    if persistent is not None:
                        probe, producer_run, cached_at = persistent
                        self._session_tool_probes[identity] = (probe, producer_run)
                        cache_source = "persistent"
                        _write_json(run_dir / "toolchains" / name / "probe-reference.json",
                            {"run_id": producer_run, "identity": identity,
                             "scope": cache_source, "cached_at_utc": cached_at})
                    else:
                        probe = probe_toolchain(name, command, version_args, config.expected_version,
                            cwd=run_dir if self.profile.project_descriptor else self.profile.root,
                            log_dir=run_dir / "toolchains" / name, failure_markers=config.failure_markers,
                            search_roots=self.profile.toolchain_roots)
                        if probe.ok:
                            self._session_tool_probes[identity] = (probe, run_dir.name)
                            self._write_toolchain_probe_cache(identity, probe, run_dir.name)
            detail = {"name": probe.name, "configured_command": probe.configured_command,
                      "resolved_command": probe.resolved_command, "expected_version": probe.expected_version,
                      "reported_version": probe.reported_version, "status": probe.status,
                      "detail": probe.detail, "unlocked": config.expected_version is None,
                      "probe_cache": cache_source}
            details[name] = detail
            if not probe.ok:
                raise FlowError("FLOW-TOOLCHAIN", f"工具链 {name!r}：{probe.detail}")
            versions[name] = _tool_version_value(probe)
        return versions, details

    def _probe_all_toolchains(
        self, run_dir: Path, names: Sequence[str] | None = None
    ) -> tuple[dict[str, str], dict[str, dict[str, Any]], bool]:
        versions: dict[str, str] = {}
        details: dict[str, dict[str, Any]] = {}
        okay = True
        selected = list(names) if names is not None else list(self.profile.toolchains)
        for name in dict.fromkeys(selected):
            config = self.profile.toolchains.get(name)
            if config is None:
                details[name] = {"name": name, "status": "missing",
                                 "detail": "阶段引用了未配置的工具链", "unlocked": False}
                okay = False
                continue
            command, version_args = self._toolchain_command(name)
            probe = probe_toolchain(
                name, command, version_args, config.expected_version,
                cwd=run_dir if self.profile.project_descriptor else self.profile.root,
                log_dir=run_dir / "toolchains" / name,
                failure_markers=config.failure_markers,
                search_roots=self.profile.toolchain_roots,
            )
            if probe.ok:
                identity = self._toolchain_probe_identity(name, config, command, version_args)
                self._write_toolchain_probe_cache(identity, probe, run_dir.name)
            details[name] = {
                "name": probe.name, "configured_command": probe.configured_command,
                "resolved_command": probe.resolved_command, "expected_version": probe.expected_version,
                "reported_version": probe.reported_version, "status": probe.status,
                "detail": probe.detail, "unlocked": config.expected_version is None,
                "probe_cache": "refreshed" if probe.ok else "miss",
            }
            if probe.ok:
                versions[name] = _tool_version_value(probe)
            elif probe.status != "warning":
                okay = False
        return versions, details, okay

    def _tool_versions_from_record(self, stage: StageConfig, record: Mapping[str, Any]) -> dict[str, str] | None:
        versions = record.get("tool_versions", {})
        details = record.get("toolchain_details", {})
        if not isinstance(versions, Mapping) or not isinstance(details, Mapping):
            return None
        result: dict[str, str] = {}
        for name in stage.toolchains:
            version = versions.get(name)
            detail = details.get(name)
            if not isinstance(version, str) or not isinstance(detail, Mapping):
                return None
            expected = self.profile.toolchains[name].expected_version
            reported = detail.get("reported_version")
            if expected is not None and (not isinstance(reported, str) or expected not in reported):
                return None
            result[name] = version
        return result

    def _dependency_hashes(
        self,
        stage: StageConfig,
        manifest: Mapping[str, Any],
        memo: dict[tuple[str, str | None], tuple[bool, str, Mapping[str, Any] | None]],
        stack: set[str],
        target: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        hashes: dict[str, Any] = {}
        for name in stage.needs:
            dependency = self.profile.stages[name]
            dependency_target = dependency.target or target
            valid, reason, record = self._cache_state(name, manifest, memo, stack, dependency_target)
            if not valid or record is None:
                return None, f"dependency {name!r} is stale: {reason}"
            outputs = record.get("outputs", {})
            if not isinstance(outputs, Mapping):
                return None, f"依赖阶段 {name!r} 的产物哈希格式无效"
            hashes[name] = {"fingerprint": record.get("fingerprint"), "outputs": dict(outputs)}
        return hashes, None

    def _dependency_hashes_from_records(
        self,
        stage: StageConfig,
        records: Mapping[str, Mapping[str, Any]],
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Build dependency fingerprints from records validated in this operation.

        A deploy schedule validates every skipped prerequisite before starting
        its destructive stage. Re-validating the same immutable run records
        only re-hashes identical implementation reports. Selected deployment
        files are still re-hashed immediately before dispatch, and the full
        dependency chain is checked after dispatch.
        """
        hashes: dict[str, Any] = {}
        for name in stage.needs:
            record = records.get(name)
            if not isinstance(record, Mapping):
                return None, f"缺少已验证的依赖阶段记录：{name!r}"
            outputs = record.get("outputs", {})
            if not isinstance(outputs, Mapping):
                return None, f"依赖阶段 {name!r} 的产物哈希格式无效"
            hashes[name] = {"fingerprint": record.get("fingerprint"), "outputs": dict(outputs)}
        return hashes, None

    def _dependency_records_from_memo(
        self,
        stage: StageConfig,
        memo: Mapping[tuple[str, str | None], tuple[bool, str, Mapping[str, Any] | None]],
        target: str | None,
    ) -> tuple[dict[str, Mapping[str, Any]] | None, str | None]:
        """Return the exact successful records selected by `_dependency_hashes`."""
        records: dict[str, Mapping[str, Any]] = {}
        for name in stage.needs:
            dependency = self.profile.stages[name]
            expected_target = dependency.target or target
            entry = memo.get((name, expected_target))
            if entry is None:
                matches = [item for (cached_name, _), item in memo.items() if cached_name == name]
                entry = matches[-1] if len(matches) == 1 else None
            if entry is None:
                return None, f"没有找到已验证的依赖阶段记录：{name!r}"
            valid, reason, record = entry
            if not valid or not isinstance(record, Mapping):
                return None, f"依赖阶段 {name!r} 已过期：{reason}"
            records[name] = record
        return records, None

    def _cache_state(
        self,
        stage_name: str,
        manifest: Mapping[str, Any] | None = None,
        memo: dict[tuple[str, str | None], tuple[bool, str, Mapping[str, Any] | None]] | None = None,
        stack: set[str] | None = None,
        target: str | None = None,
    ) -> tuple[bool, str, Mapping[str, Any] | None]:
        memo = memo if memo is not None else {}
        stack = stack if stack is not None else set()
        if stage_name in stack:
            return False, "依赖关系存在循环", None
        stage = self.profile.stages.get(stage_name)
        if stage is None:
            return False, "profile 中没有该阶段", None
        if manifest is None:
            manifest = self.store.load()
        stages = manifest.get("stages", {})
        summary = stages.get(stage_name) if isinstance(stages, Mapping) else None
        context_target = (stage.target or target
                          or (summary.get("target") if isinstance(summary, Mapping) else None)
                          or self.profile.default_target)
        memo_key = (stage_name, context_target)
        if memo_key in memo:
            return memo[memo_key]
        if stage.kind == "validate" and stage_name not in self._completed_in_session:
            result = (False, "运行时/板级验证是证据，不可作为可复用缓存命中",
                      summary if isinstance(summary, Mapping) else None)
            memo[memo_key] = result
            return result
        try:
            preferred = self.store.successful_stage_record(manifest, stage_name)
            historical = (
                self.store.list_runs(limit=500, stage=stage_name)
                if self.profile.project_descriptor is not None else []
            )
        except ManifestError as exc:
            result = (False, f"运行记录缺失或损坏：{exc}", dict(summary) if isinstance(summary, Mapping) else None)
            memo[memo_key] = result
            return result
        candidates: list[Mapping[str, Any]] = []
        seen_run_ids: set[str] = set()
        for candidate in ([preferred] if isinstance(preferred, Mapping) else []) + historical:
            run_id = candidate.get("run_id")
            if (candidate.get("status") == "succeeded" and isinstance(run_id, str)
                    and run_id not in seen_run_ids):
                candidates.append(candidate)
                seen_run_ids.add(run_id)
        if not candidates:
            result = (False, "没有可复用的成功阶段运行记录", dict(summary) if isinstance(summary, Mapping) else None)
            memo[memo_key] = result
            return result
        stack.add(stage_name)
        try:
            dependency_hashes, error = self._dependency_hashes(stage, manifest, memo, stack, context_target)
        finally:
            stack.remove(stage_name)
        if dependency_hashes is None:
            result = (False, error or "依赖阶段已过期", candidates[0])
            memo[memo_key] = result
            return result
        try:
            inputs = _stage_input_hashes(self.profile, stage)
            contract = _stage_contract(self.profile, stage, context_target)
            last_reason = "输入、依赖、工具链、目标或阶段配置已改变"
            for record in candidates:
                versions = self._tool_versions_from_record(stage, record)
                if versions is None:
                    last_reason = "工具链证据缺失或不符合配置的版本锁"
                    continue
                fingerprint = stage_fingerprint(contract, inputs, dependency_hashes, versions)
                if record.get("fingerprint") != fingerprint:
                    if record is candidates[0] and self.profile.project_descriptor is not None:
                        last_reason = _cache_difference(self.store.state_dir, record, contract, inputs,
                                                        dependency_hashes, versions) or last_reason
                    continue
                if stage.outputs and not _outputs_match(record, fingerprint, stage.outputs, self.profile.root):
                    last_reason = "一个或多个必需产物缺失或哈希无效"
                    continue
                if not stage.outputs and record.get("outputs", {}) != {}:
                    last_reason = "无输出阶段却记录了产物"
                    continue
                result = (True, "匹配到历史输入指纹与有效产物", record)
                memo[memo_key] = result
                return result
            result = (False, last_reason, candidates[0])
        except (FlowError, FingerprintError, ManifestError, OSError, ValueError) as exc:
            result = (False, f"无法验证阶段产物：{exc}", candidates[0])
        memo[memo_key] = result
        return result

    def _require_dependencies(self, stage: StageConfig, target: str | None) -> None:
        manifest = self.store.load()
        memo: dict[tuple[str, str | None], tuple[bool, str, Mapping[str, Any] | None]] = {}
        for name in stage.needs:
            if name in self._completed_in_session:
                continue
            valid, reason, _ = self._cache_state(name, manifest, memo, set(), target)
            if not valid:
                raise FlowError("FLOW-DEPENDENCY-STALE",
                                f"阶段 {stage.name!r} 需要有效的前置阶段 {name!r}：{reason}；请先构建前置阶段，或使用 --with-deps")

    def _check_runner(self, stage: StageConfig) -> None:
        runner = _runner_name(stage)
        if runner == "command":
            if not stage.command:
                raise FlowError("FLOW-COMMAND-EMPTY", f"命令阶段 {stage.name!r} 未配置 argv")
            return
        if runner not in self.providers:
            raise FlowError("FLOW-PROVIDER-UNSUPPORTED",
                            f"阶段 {stage.name!r} 的 runner={runner!r} 不可用；不会回退到 shell 执行")

    def _validate_runner_toolchains(self, stage: StageConfig) -> None:
        if _runner_name(stage) != "amd.zynq.jtag":
            return
        if "xsct" in stage.toolchains:
            raise FlowError(
                "FLOW-JTAG-XSCT-REMOVED",
                f"阶段 {stage.name!r} 仍声明 XSCT；请将 toolchains 改为 ['xsdb'] 并配置 [toolchains.xsdb]",
            )
        if "xsdb" not in stage.toolchains or "xsdb" not in self.profile.toolchains:
            raise FlowError(
                "FLOW-JTAG-XSDB-REQUIRED",
                f"阶段 {stage.name!r} 必须声明并配置 XSDB 工具链",
            )

    def _dispatch(self, stage: StageConfig, run_dir: Path, target: str | None,
                  dependencies: Mapping[str, Any], versions: Mapping[str, str]) -> tuple[CommandResult, tuple[str, ...]]:
        runner = _runner_name(stage)
        if runner == "command":
            workspace = run_workspace(self.profile, run_dir)
            workspace.mkdir(parents=True, exist_ok=True)
            fields = {"root": str(self.profile.root), "out_dir": str(workspace),
                      "run_dir": str(run_dir), "target": target or ""}
            command = _format_argv(stage.command, fields)
            try:
                cwd = stage.cwd.resolve(strict=True)
                cwd.relative_to(self.profile.root.resolve(strict=True))
            except (OSError, ValueError) as exc:
                raise FlowError("FLOW-CWD-INVALID", f"阶段工作目录超出项目根目录或不存在：{stage.cwd}") from exc
            env = {key: _format_value(value, fields, f"stages.{stage.name}.env.{key}")
                   for key, value in stage.env.items()}
            for name in stage.external_inputs:
                dependency = self.profile.external_dependencies[name]
                variable = dependency.environment_variable
                if variable:
                    resolved = str(dependency_path(dependency))
                    if variable in env and Path(env[variable]).expanduser().resolve() != Path(resolved):
                        raise FlowError("FLOW-EXTERNAL-PATH", f"外部依赖 {name!r} 的环境变量与其校验路径不一致")
                    env[variable] = resolved
            # Long-running project-owned test runners can bind each result to
            # exactly the dependency and toolchain records verified by Flow.
            env["FPGA_FLOW_DEPENDENCIES_JSON"] = json.dumps(dependencies, sort_keys=True)
            env["FPGA_FLOW_TOOL_VERSIONS_JSON"] = json.dumps(versions, sort_keys=True)
            env["FPGA_FLOW_RUN_DIR"] = str(run_dir.resolve())
            env["FPGA_FLOW_OUTPUT_DIR"] = str(workspace.resolve())
            env["FPGA_FLOW_PROJECT_OUTPUT_DIR"] = str(self.profile.output_dir.resolve())
            env["FPGA_FLOW_PROJECT_FILE"] = str(self.profile.config_path)
            env["FPGA_FLOW_PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
            # Imports in a fresh checkout must not add files to a stage's input tree.
            env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
            for tool_name, variable in (("vivado", "VIVADO_BIN"), ("vitis", "VITIS_BIN")):
                tool = self.profile.toolchains.get(tool_name)
                if tool and len(tool.command) == 1:
                    env[variable] = (discover_toolchain_executable(tool_name, tool.command[0],
                    self.profile.toolchain_roots, tool.expected_version) or tool.command[0])
            command = list(command)
            if self.profile.project_descriptor is not None:
                for tool_name in stage.toolchains:
                    tool = self.profile.toolchains[tool_name]
                    aliases = {tool_name, "python3", "python3.15"} if tool_name == "python" else {tool_name}
                    if command and command[0] in aliases:
                        resolved_tool = discover_toolchain_executable(tool_name, tool.command[0],
                            self.profile.toolchain_roots, tool.expected_version) or tool.command[0]
                        command = [resolved_tool, *tool.command[1:], *command[1:]]
                    if tool_name == "vivado" and "--vivado" in command:
                        command[command.index("--vivado") + 1] = (discover_toolchain_executable(
                            "vivado", tool.command[0], self.profile.toolchain_roots,
                            tool.expected_version) or tool.command[0])
            env["FPGA_FLOW_STATE_DIR"] = str(self.store.state_dir.resolve())
            env["FPGA_FLOW_MANIFEST_PATH"] = str(self.store.manifest_path.resolve())
            env["FPGA_FLOW_TARGET"] = target or ""
            target_profile = self.profile.targets.get(target or "", {})
            if stage.kind not in {"build", "test"} and isinstance(target_profile, Mapping):
                uart_profile = target_profile.get("uart", {})
                if isinstance(uart_profile, Mapping):
                    uart_port = uart_profile.get("port") or uart_profile.get("device")
                    if isinstance(uart_port, str) and uart_port:
                        env["FPGA_FLOW_UART_PORT"] = uart_port
                hw_server_url = target_profile.get("hw_server_url")
                if isinstance(hw_server_url, str) and hw_server_url:
                    env["FPGA_FLOW_HW_SERVER_URL"] = hw_server_url
            def progress(stats: Mapping[str, object]) -> None:
                self._notify({"event": "stage_progress", "stage": stage.name,
                              "run_id": run_dir.name, **dict(stats)})
            if self.profile.project_descriptor is not None:
                # Profile scripts are explicit inputs; resolve them before
                # changing cwd so vendor tools cannot write in the source root.
                command = tuple(str(self.profile.root / arg)
                    if (self.profile.root / arg).is_file() and not Path(arg).is_absolute()
                    else arg for arg in command)
                cwd = workspace
            timeout = stage.timeout_seconds
            deadline = getattr(self, "_iteration_deadline", None)
            if deadline is not None:
                remaining = int(deadline - time.monotonic())
                if remaining < 1:
                    raise FlowError("FLOW-BUDGET", "本轮验证时间已耗尽")
                timeout = min(remaining, timeout or remaining)
            result = run_command(command, cwd=cwd, env=env,
                                 timeout_seconds=timeout, log_dir=run_dir,
                                 on_progress=progress)
            return result, command
        provider = self.providers[runner]
        result = provider.execute(stage, self.profile, run_dir, target)
        if not isinstance(result, CommandResult):
            raise FlowError("FLOW-PROVIDER-RESULT", f"runner {runner!r} 返回了无效的 CommandResult")
        _write_provider_logs(run_dir, stage, target, result)
        return result, result.command

    def _complete_run(
        self,
        stage: StageConfig,
        run_id: str,
        status: str,
        started: str,
        *,
        target: str | None,
        inputs: Mapping[str, str],
        dependencies: Mapping[str, Any],
        tool_versions: Mapping[str, str],
        toolchain_details: Mapping[str, Any],
        fingerprint: str | None,
        outputs: Mapping[str, str],
        command: Sequence[str] = (),
        cache_hit: bool = False,
        cache_source_record: Mapping[str, Any] | None = None,
        error: FlowError | None = None,
        elapsed_seconds: float | None = None,
    ) -> dict[str, Any]:
        run_dir = self.store.run_path(run_id).parent
        record: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION, "run_id": run_id,
            "fpga_flow_version": FPGA_FLOW_VERSION,
            "stage": stage.name, "kind": stage.kind,
            "status": status, "target": target, "fingerprint": fingerprint,
            "inputs": dict(inputs), "dependencies": dict(dependencies),
            "tool_versions": dict(tool_versions), "toolchain_details": dict(toolchain_details),
            "outputs": dict(outputs), "command": list(command), "cache_hit": cache_hit,
            "started_at_utc": started, "completed_at_utc": utc_now(),
            "log_files": {"stdout": "stdout.log", "stderr": "stderr.log",
                          "command": "command.json", "execution": "execution.json"},
        }
        if self.profile.project_descriptor is not None:
            record["logical_output_root"] = self.profile.output_dir.relative_to(self.profile.root).as_posix()
            record["output_root"] = run_workspace(self.profile, run_dir).relative_to(self.profile.root).as_posix()
            if cache_hit:
                # Cached outputs retain the workspace of the producing run.
                previous = cache_source_record or self.store.successful_stage_record(self.store.load(), stage.name) or {}
                record["output_root"] = previous.get("output_root", record["output_root"])
                record["producer_run_id"] = previous.get("producer_run_id", previous.get("run_id"))
        if elapsed_seconds is not None:
            record["elapsed_seconds"] = elapsed_seconds
        if error is not None:
            record["error_code"] = error.code
            record["error"] = str(error)
        if self.profile.project_descriptor is not None:
            try:
                current_manifest = self.store.load()
                stage_records = current_manifest.get("stages", {})
                if not isinstance(stage_records, Mapping):
                    stage_records = {}
                inventory = inventory_toml(inventory_data(
                    self.profile.project_descriptor,
                    stage_records,
                    current_stage=stage.name,
                    current_status=status,
                    current_run_id=run_id,
                ))
                _write_text_atomic(run_dir / "project-inventory.toml", inventory)
                _write_text_atomic(self.profile.output_dir / "project-inventory.toml", inventory)
            except (OSError, ValueError) as exc:
                if status == "succeeded":
                    raise FlowError(
                        "FLOW-PROJECT-INVENTORY",
                        f"无法生成项目源码和测试清单：{exc}",
                    ) from exc
                record["project_inventory_error"] = str(exc)
        try:
            record["evidence"] = _evidence_hashes(self.profile.root, run_dir)
        except (FingerprintError, ManifestError, OSError, ValueError) as exc:
            if status == "succeeded":
                raise FlowError("FLOW-EVIDENCE-HASH", f"无法为运行证据计算哈希：{exc}") from exc
            record["evidence"] = {}
            record["evidence_hash_error"] = str(exc)
        self.store.record_run(run_id, stage.name, record)
        if self._active_run_lock is not None:
            self._active_run_lock.clear_stage(run_id)
        if status == "succeeded":
            with self._session_lock:
                self._completed_in_session.add(stage.name)
        self._notify({"event": "stage_finished", "stage": stage.name, "run_id": run_id,
                      "status": status, "elapsed_seconds": elapsed_seconds,
                      "error_code": record.get("error_code")})
        return record

    def _execute_stage(
        self,
        stage: StageConfig,
        *,
        target: str | None = None,
        force: bool = False,
        allow_side_effects: bool = False,
        prevalidated_dependencies: Mapping[str, Mapping[str, Any]] | None = None,
        reuse_only: bool = False,
    ) -> dict[str, Any]:
        from .authority import check_action
        check_action(self, "stage", stage=stage.name)
        from .experiment_budget import policy,charge
        original_allocation=policy(self)
        self._check_side_effects((stage.name,), allow_side_effects)
        self._check_runner(stage)
        self._validate_runner_toolchains(stage)
        selected_target = self._target(target, stage)
        if stage.kind == "deploy" and target is None:
            raise FlowError("FLOW-TARGET-REQUIRED", f"部署阶段 {stage.name!r} 必须显式指定 --target")
        pre_manifest = self.store.load()
        if prevalidated_dependencies is None:
            # Non-deploy scheduling can execute prerequisite stages in this
            # operation. Preserve its established before/after validation
            # path; only a deploy with already-cached prerequisites receives
            # the operation-local snapshot from `_execute_schedule`.
            self._require_dependencies(stage, selected_target)
            dependencies: dict[str, Any] = {}
            dependency_records: dict[str, Mapping[str, Any]] = {}
        else:
            dependency_records = dict(prevalidated_dependencies)
            dependencies, dependency_error = self._dependency_hashes_from_records(stage, dependency_records)
            if dependencies is None:
                raise FlowError("FLOW-DEPENDENCY-STALE", dependency_error or "依赖阶段记录无效")
        previous_stage_record = self.store.successful_stage_record(pre_manifest, stage.name) or {}
        run_id = _new_run_id()
        if self._active_run_lock is not None:
            self._active_run_lock.set_stage(stage.name, run_id)
            self._active_run_lock.set_run(run_id)
        run_dir = self.store.run_path(run_id).parent
        started = utc_now()
        inputs: dict[str, str] = {}
        versions: dict[str, str] = {}
        details: dict[str, dict[str, Any]] = {}
        fingerprint: str | None = None
        command_preview = tuple(stage.command)
        if _runner_name(stage) == "command" and stage.command:
            fields = {"root": str(self.profile.root), "out_dir": str(self.profile.output_dir),
                      "run_dir": str(run_dir), "target": selected_target or ""}
            command_preview = _format_argv(stage.command, fields)
        command_result: CommandResult | None = None
        run_dir.mkdir(parents=True, exist_ok=False)
        self.store.update_stage(stage.name, {
            "stage": stage.name, "kind": stage.kind, "status": "running", "run_id": run_id,
            "target": selected_target, "started_at_utc": started, "fingerprint": None, "outputs": {},
        })
        self._notify({"event": "stage_started", "stage": stage.name, "run_id": run_id,
                      "target": selected_target, "kind": stage.kind})
        try:
            inputs = _stage_input_hashes(self.profile, stage)
            versions, details = self._probe_stage_toolchains(stage, run_dir)
            if prevalidated_dependencies is None:
                manifest = self.store.load()
                dependency_memo: dict[tuple[str, str | None], tuple[bool, str, Mapping[str, Any] | None]] = {}
                dependencies, dependency_error = self._dependency_hashes(
                    stage, manifest, dependency_memo, set(), selected_target
                )
                if dependencies is None:
                    raise FlowError("FLOW-DEPENDENCY-STALE", dependency_error or "依赖阶段已过期")
                dependency_records, dependency_record_error = self._dependency_records_from_memo(
                    stage, dependency_memo, selected_target
                )
                if dependency_records is None:
                    raise FlowError("FLOW-DEPENDENCY-STALE", dependency_record_error or "依赖阶段记录无效")
            fingerprint = stage_fingerprint(
                _stage_contract(self.profile, stage, selected_target),
                inputs, dependencies, versions,
            )
            if self.profile.project_descriptor is not None:
                _write_json(self.store.state_dir / "inputs" / f"{run_id}.json", {
                    "stage": stage.name, "fingerprint": fingerprint,
                    "inputs": inputs, "dependencies": dependencies,
                    "tools": versions, "contract": _stage_contract(self.profile, stage, selected_target),
                })
            cacheable = stage.kind in {"build", "test"} and not force
            cache_record: Mapping[str, Any] | None = None
            if cacheable:
                valid, cache_reason, candidate = self._cache_state(
                    stage.name, self.store.load(), {}, set(), selected_target
                )
                if valid and isinstance(candidate, Mapping):
                    if candidate.get("fingerprint") == fingerprint:
                        cache_record = candidate
                    else:
                        cache_reason = "当前工具探测结果或输入与已记录的指纹不同"
            if reuse_only and cache_record is None:
                raise FlowError("FLOW-REUSE-REQUIRED",
                                f"{stage.name}: {cache_reason if cacheable else 'force 禁止复用'}")
            if cache_record is not None:
                outputs = dict(cache_record.get("outputs", {}))
                (run_dir / "stdout.log").write_text("", encoding="utf-8")
                (run_dir / "stderr.log").write_text("", encoding="utf-8")
                _write_json(run_dir / "command.json", {
                    "cache_hit": True, "stage": stage.name,
                    "target": selected_target, "argv": list(command_preview),
                })
                _write_json(run_dir / "execution.json", {
                    "succeeded": True, "cache_hit": True,
                    "started_at_utc": started, "completed_at_utc": utc_now(),
                })
                return self._complete_run(
                    stage, run_id, "succeeded", started, target=selected_target,
                    inputs=inputs, dependencies=dependencies, tool_versions=versions,
                    toolchain_details=details, fingerprint=fingerprint, outputs=outputs,
                    command=command_preview, cache_hit=True, cache_source_record=cache_record,
                    elapsed_seconds=0.0,
                )

            # Inventory serialization also runs at completion. Catch broken XPR
            # references and missing source globs before paying for the backend.
            if stage.kind == "build" and self.profile.project_descriptor is not None:
                try:
                    inventory_toml(inventory_data(self.profile.project_descriptor))
                except (ValueError, OSError) as exc:
                    raise FlowError("FLOW-PROJECT-INVENTORY", str(exc)) from exc

            dispatch_stage = stage
            with self._stage_target_lock(stage, selected_target, run_id):
                if stage.kind == "deploy" and self.profile.bundle is not None:
                    if stage.options.get("bundle_scope") == "dependency_outputs":
                        dispatch_stage = self._resolve_dependency_artifacts(
                            stage, selected_target, dependency_records=dependency_records
                        )
                        _write_json(run_dir / "bundle-selection.json", {
                            "scope": "dependency_outputs",
                            "stage": stage.name,
                            "target": selected_target,
                            "dependency_fingerprints": dependencies,
                        })
                    else:
                        dispatch_stage = stage
                        bundle = self._refresh_bundle(selected_target, required=True)
                        if bundle is None:
                            raise FlowError("FLOW-BUNDLE-STALE", "部署前没有当前 bundle")
                        _write_json(run_dir / "bundle-selection.json", {
                            "bundle_id": bundle["bundle_id"], "artifacts": bundle["artifacts"]})
                        dispatch_stage = stage
                else:
                    dispatch_stage = stage
                allocation=policy(self)
                if allocation!=original_allocation:
                    raise ValueError("Implementation budget changed before stage dispatch")
                if allocation and stage.name in allocation["stages"]:
                    charge(self,allocation,"stage:"+stage.name,run_id)
                command_result, command_preview = self._dispatch(dispatch_stage, run_dir, selected_target, dependencies, versions)
            output_text = command_result.stdout + "\n" + command_result.stderr
            if not command_result.succeeded:
                raise FlowError(
                    "FLOW-COMMAND-FAILED",
                    command_result.error or f"命令退出码为 {command_result.exit_code}",
                )
            failed = [marker for marker in stage.failure_markers
                      if _marker_in_logs(run_dir, marker, output_text)]
            if failed:
                raise FlowError("FLOW-FAILURE-MARKER", f"检测到失败标记：{failed}")
            missing = [marker for marker in stage.success_markers
                       if not _marker_in_logs(run_dir, marker, output_text)]
            if missing:
                raise FlowError("FLOW-SUCCESS-MARKER-MISSING", f"缺少成功标记：{missing}")
            post_inputs = _stage_input_hashes(self.profile, stage)
            if post_inputs != inputs:
                changed_inputs = {
                    path for path in set(inputs) | set(post_inputs)
                    if inputs.get(path) != post_inputs.get(path)
                }
                unexpected_changes = changed_inputs - set(stage.mutable_inputs)
                if unexpected_changes:
                    raise FlowError(
                        "FLOW-INPUT-CHANGED",
                        f"阶段运行期间未声明的输入发生变化：{sorted(unexpected_changes)}",
                    )
                inputs = post_inputs
                fingerprint = stage_fingerprint(
                    _stage_contract(self.profile, stage, selected_target),
                    inputs, dependencies, versions,
                )
                if self.profile.project_descriptor is not None:
                    _write_json(self.store.state_dir / "inputs" / f"{run_id}.json", {
                        "stage": stage.name, "fingerprint": fingerprint,
                        "inputs": inputs, "dependencies": dependencies,
                        "tools": versions, "contract": _stage_contract(self.profile, stage, selected_target),
                    })
            if (prevalidated_dependencies is not None and stage.kind == "deploy"
                    and stage.options.get("bundle_scope") == "dependency_outputs"):
                self._verify_resolved_dependency_artifacts(dispatch_stage)
            else:
                post_dependencies, dependency_error = self._dependency_hashes(
                    stage, self.store.load(), {}, set(), selected_target
                )
                if post_dependencies is None or post_dependencies != dependencies:
                    raise FlowError("FLOW-DEPENDENCY-CHANGED", dependency_error or "阶段运行期间依赖发生变化")
            try:
                output_record = {
                    "logical_output_root": self.profile.output_dir.relative_to(self.profile.root).as_posix(),
                    "output_root": run_workspace(self.profile, run_dir).relative_to(self.profile.root).as_posix(),
                } if self.profile.project_descriptor is not None else {}
                concrete_outputs, _ = _expand_output_patterns(self.profile.root, output_paths(output_record, stage.outputs))
                outputs = hash_artifacts(self.profile.root, concrete_outputs)
                if getattr(self.profile.project_descriptor, "ip", None) is not None:
                    from .ip_gates import evaluate
                    evaluate(self.profile, stage.name, {**output_record, "outputs": outputs})
            except (FlowError, FingerprintError, OSError, ValueError) as exc:
                raise FlowError("FLOW-OUTPUT-INVALID", str(exc)) from exc
            return self._complete_run(
                stage, run_id, "succeeded", started, target=selected_target,
                inputs=inputs, dependencies=dependencies, tool_versions=versions,
                toolchain_details=details, fingerprint=fingerprint, outputs=outputs,
                command=command_preview, elapsed_seconds=command_result.elapsed_seconds,
            )
        except Exception as exc:
            error = exc if isinstance(exc, FlowError) else FlowError(
                "FLOW-EXTERNAL-DEPENDENCY" if isinstance(exc, ExternalDependencyError) else
                "FLOW-STAGE-FAILED", f"{type(exc).__name__}：{exc}"
            )
            if not (run_dir / "stderr.log").is_file() or not (run_dir / "command.json").is_file():
                _write_failure_logs(run_dir, command_preview, f"{error.code}: {error}", started)
            (run_dir / "flow-error.txt").write_text(f"{error.code}: {error}\n", encoding="utf-8")
            self._complete_run(
                stage, run_id, "failed", started, target=selected_target,
                inputs=inputs, dependencies=dependencies, tool_versions=versions,
                toolchain_details=details, fingerprint=fingerprint, outputs={},
                command=command_preview, error=error,
                elapsed_seconds=command_result.elapsed_seconds if command_result else None,
            )
            raise error from exc

    def _require_cached(self, stage_name: str, target: str | None = None) -> Mapping[str, Any]:
        valid, reason, record = self._cache_state(stage_name, target=target)
        if not valid or record is None:
            raise FlowError("FLOW-DEPENDENCY-STALE", f"必需阶段 {stage_name!r} 已过期：{reason}")
        return record

    def _resolve_dependency_artifacts(
        self,
        stage: StageConfig,
        target: str | None,
        *,
        dependency_records: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> StageConfig:
        """Bind selected bundle artifacts directly to current prerequisite run outputs."""
        bundle = self.profile.bundle
        if bundle is None:
            raise FlowError("FLOW-BUNDLE-DEPENDENCY", "dependency_outputs 需要声明 bundle 产物")
        try:
            owners = artifact_producers(self.profile)
        except BundleError as exc:
            raise FlowError("FLOW-BUNDLE-DEPENDENCY", str(exc)) from exc
        resolved: dict[str, dict[str, str]] = {}
        for option_name in ("bitstream", "ps_init_script", "elf"):
            configured = stage.options.get(option_name)
            if not isinstance(configured, str) or not configured:
                raise FlowError("FLOW-BUNDLE-DEPENDENCY", f"JTAG 产物选项 {option_name!r} 未配置")
            keys = [name for name, path in bundle.artifacts.items() if path == configured]
            if len(keys) != 1:
                raise FlowError("FLOW-BUNDLE-DEPENDENCY",
                                f"JTAG 产物必须唯一对应 bundle 声明路径：{configured!r}")
            key = keys[0]
            producer = owners.get(key)
            if producer is None or producer not in stage.needs:
                raise FlowError("FLOW-BUNDLE-DEPENDENCY",
                                f"JTAG 阶段必须直接依赖 {key!r} 的当前产物阶段")
            if dependency_records is None:
                record = self._require_cached(producer, target)
            else:
                record = dependency_records.get(producer)
                if not isinstance(record, Mapping):
                    raise FlowError(
                        "FLOW-BUNDLE-DEPENDENCY",
                        f"JTAG 阶段缺少已验证的产物阶段记录：{producer!r}",
                    )
            source = logical_path(record, configured)
            outputs = record.get("outputs", {})
            expected = outputs.get(source) if isinstance(outputs, Mapping) else None
            if not isinstance(expected, str):
                raise FlowError("FLOW-BUNDLE-DEPENDENCY",
                                f"当前阶段 {producer!r} 没有记录产物 {source!r}")
            try:
                actual = hash_artifact(self.profile.root, source)
            except (FingerprintError, OSError, ValueError) as exc:
                raise FlowError("FLOW-BUNDLE-DEPENDENCY",
                                f"当前阶段产物无法核验：{source}: {exc}") from exc
            if actual != expected:
                raise FlowError("FLOW-BUNDLE-DEPENDENCY",
                                f"当前阶段产物哈希已变化：{source}")
            resolved[configured] = {"producer": producer, "path": source, "sha256": expected}
        options = dict(stage.options)
        options["_dependency_artifact_sources"] = resolved
        return replace(stage, options=options)

    def _verify_resolved_dependency_artifacts(self, stage: StageConfig) -> None:
        """Re-hash exactly the files handed to a dependency-output deploy runner."""
        selected = stage.options.get("_dependency_artifact_sources")
        if not isinstance(selected, Mapping):
            raise FlowError("FLOW-BUNDLE-DEPENDENCY", "JTAG 阶段没有已解析的依赖产物记录")
        for configured, raw in selected.items():
            if not isinstance(configured, str) or not isinstance(raw, Mapping):
                raise FlowError("FLOW-BUNDLE-DEPENDENCY", "JTAG 依赖产物记录格式无效")
            source = raw.get("path")
            expected = raw.get("sha256")
            if not isinstance(source, str) or not isinstance(expected, str):
                raise FlowError("FLOW-BUNDLE-DEPENDENCY", f"JTAG 依赖产物缺少哈希：{configured!r}")
            try:
                actual = hash_artifact(self.profile.root, source)
            except (FingerprintError, OSError, ValueError) as exc:
                raise FlowError("FLOW-BUNDLE-DEPENDENCY",
                                f"JTAG 依赖产物无法在部署后核验：{source}: {exc}") from exc
            if actual != expected:
                raise FlowError("FLOW-DEPENDENCY-CHANGED", f"部署期间 JTAG 产物哈希已变化：{source}")

    def _refresh_bundle(self, target: str | None, *, required: bool) -> dict[str, Any] | None:
        """Publish only when every producer and its full dependency chain are current."""
        if self.profile.bundle is None:
            return None
        try:
            owners = artifact_producers(self.profile)
            manifest = self.store.load()
            memo: dict[tuple[str, str | None], tuple[bool, str, Mapping[str, Any] | None]] = {}
            records: dict[str, Mapping[str, Any]] = {}
            for name in sorted(set(owners.values())):
                valid, reason, record = self._cache_state(name, manifest, memo, set(), target)
                if not valid or record is None:
                    if required:
                        raise FlowError("FLOW-BUNDLE-STALE", f"bundle 阶段 {name!r} 无效：{reason}")
                    return None
                records[name] = record
            bundle = refresh_bundle(self.profile, records)
            export_bundle(self.profile, bundle)
            return bundle
        except FlowError:
            raise
        except (BundleError, FingerprintError, ManifestError, OSError, ValueError) as exc:
            raise FlowError("FLOW-BUNDLE-INVALID", str(exc)) from exc

    def _record_deployments(self, records: Sequence[Mapping[str, Any]]) -> None:
        if self.profile.bundle is None:
            return
        for record in records:
            name = str(record.get("stage", ""))
            stage = self.profile.stages.get(name)
            if stage is None or stage.kind != "deploy" or record.get("status") != "succeeded":
                continue
            runner = _runner_name(stage)
            if runner not in {"amd.qspi.program", "amd.zynq.jtag"}:
                continue
            if stage.options.get("bundle_scope") == "dependency_outputs":
                continue
            run_id = str(record.get("run_id", ""))
            try:
                selection = json.loads((self.store.run_path(run_id).parent / "bundle-selection.json").read_text(encoding="utf-8"))
                options = dict(self.profile.targets.get(stage.target or "", {}))
                options.update(stage.options)
                record_bundle_deployment(self.profile, str(selection["bundle_id"]), runner,
                                         verify=options.get("verify") is True, run_id=run_id)
            except (BundleError, FingerprintError, ManifestError, OSError, ValueError, KeyError) as exc:
                raise FlowError("FLOW-BUNDLE-DEPLOY-RECORD",
                                f"部署已执行，但无法保存 bundle 验证记录；请检查运行 {run_id}：{exc}") from exc

    def _record_validations(self, records: Sequence[Mapping[str, Any]]) -> None:
        if self.profile.bundle is None:
            return
        for record in records:
            stage = self.profile.stages.get(str(record.get("stage", "")))
            if stage is None or stage.kind != "validate" or stage.options.get("bundle_verification") != "cold_boot_verified":
                continue
            run_id = str(record.get("run_id", ""))
            relative = stage.options.get("bundle_evidence")
            if isinstance(relative, str):
                relative = output_paths(record, (relative,))[0]
            outputs = record.get("outputs")
            try:
                if not isinstance(relative, str) or not isinstance(outputs, Mapping) or relative not in outputs:
                    raise BundleError("冷启动报告未作为验证阶段产物记录")
                if hash_artifact(self.profile.root, relative) != outputs[relative]:
                    raise BundleError("冷启动报告哈希不匹配")
                report = json.loads((self.profile.root / relative).read_text(encoding="utf-8"))
                if not isinstance(report, dict) or report.get("status") != "passed" or report.get("cold_boot_verified") is not True:
                    raise BundleError("冷启动报告没有通过")
                record_bundle_cold_boot(self.profile, str(report.get("bundle_id", "")), run_id)
            except (BundleError, FingerprintError, OSError, ValueError) as exc:
                raise FlowError("FLOW-BUNDLE-VALIDATION-RECORD",
                                f"验证已执行，但无法保存 bundle 验证记录；请检查运行 {run_id}：{exc}") from exc

    def _resource_keys(self, stage: StageConfig, target: str | None) -> set[str]:
        keys = {f"resource:{item}" for item in stage.resources}
        exclusive_toolchains = {"vivado", "vitis", "xsdb", "program_flash", "bootgen"}
        for name in stage.toolchains:
            config = self.profile.toolchains[name]
            executable = config.command[0]
            resolved = shutil.which(executable) or executable
            normalized = os.path.normcase(str(Path(resolved).expanduser().resolve(strict=False)))
            if name.lower() in exclusive_toolchains or Path(resolved).name.lower() in exclusive_toolchains:
                keys.add(f"toolchain:{normalized}")
        runner = _runner_name(stage)
        if target and (stage.kind in {"deploy", "validate"} or runner.startswith("amd.")):
            profile = self.profile.targets.get(stage.target or target, {})
            explicit = profile.get("hardware_identity") if isinstance(profile, Mapping) else None
            if isinstance(explicit, Mapping) and explicit:
                identity = dict(explicit)
            elif isinstance(profile, Mapping):
                identity = {key: profile[key] for key in ("board_id", "serial_number", "jtag_id", "target_id")
                            if key in profile}
            else:
                identity = {}
            board_key = json.dumps(identity, sort_keys=True, ensure_ascii=False) if identity else (stage.target or target)
            keys.add(f"target:{board_key}")
        return keys

    def _execute_schedule(
        self,
        order: Sequence[str],
        execute_names: Sequence[str],
        *,
        target: str | None,
        force: bool,
        allow_side_effects: bool,
        deploy_barrier: set[str] | None = None,
        reuse_only: Sequence[str] = (),
    ) -> list[dict[str, Any]]:
        ordered = list(order)
        deploy_barrier = deploy_barrier or set()
        execute_order = [name for name in ordered if name in set(execute_names)]
        execute_set = set(execute_order)
        from .authority import check_action
        for name in execute_order:
            check_action(self, "stage", stage=name)
        protected = set(reuse_only)
        if protected - set(ordered):
            raise FlowError("FLOW-REUSE-SCOPE", f"阶段不在执行计划内：{sorted(protected - set(ordered))}")
        if protected and force:
            raise FlowError("FLOW-REUSE-SCOPE", "不能同时强制执行和要求复用")
        # Check all protected branches before starting even independent workers.
        # _execute_stage checks again with freshly probed tool versions.
        for name in sorted(protected):
            item = self.profile.stages[name]
            if item.kind not in {"build", "test"}:
                raise FlowError("FLOW-REUSE-SCOPE", f"不可缓存的阶段：{name}")
            valid, reason, _ = self._cache_state(name, target=item.target or target)
            if not valid:
                raise FlowError("FLOW-REUSE-REQUIRED", f"{name}: {reason}")
        if (getattr(self.profile.project_descriptor, "ip", None) is not None
                and any(self.profile.stages[n].kind in {"build", "deploy"} for n in execute_set)):
            from .ip_gates import preflight
            preflight(self.profile)
        for name in execute_order:
            stage = self.profile.stages[name]
            self._check_runner(stage)
            self._validate_runner_toolchains(stage)
            self._check_side_effects((name,), allow_side_effects)
            if stage.kind == "deploy" and _runner_name(stage) == "amd.zynq.jtag":
                from .providers.amd import ZynqJTAGProvider, missing_jtag_options
                if isinstance(self.providers.get(_runner_name(stage)), ZynqJTAGProvider):
                    missing = missing_jtag_options(stage, self.profile, stage.target or target)
                    if missing:
                        raise FlowError("FLOW-JTAG-CONFIG",
                                        f"JTAG 缺少 {', '.join(missing)}。请核对 FPGA_FLOW_LOCAL_CONFIG。")
            if stage.kind not in {"build", "test", "validate", "deploy"}:
                raise FlowError("FLOW-STAGE-KIND", f"不支持的阶段类型：{stage.kind}")

        prevalidated_manifest = self.store.load()
        prevalidated_memo: dict[tuple[str, str | None], tuple[bool, str, Mapping[str, Any] | None]] = {}
        prevalidated_skipped: dict[str, Mapping[str, Any]] = {}
        for name in ordered:
            stage = self.profile.stages[name]
            if name not in execute_set:
                valid, reason, record = self._cache_state(
                    name, prevalidated_manifest, prevalidated_memo, set(), stage.target or target
                )
                if not valid or not isinstance(record, Mapping):
                    raise FlowError("FLOW-DEPENDENCY-STALE", f"必需阶段 {name!r} 已过期：{reason}")
                prevalidated_skipped[name] = record

        completed = set(ordered) - execute_set
        pending = list(execute_order)
        running: dict[Any, tuple[str, set[str]]] = {}
        results: dict[str, dict[str, Any]] = {}
        failures: dict[str, Exception] = {}
        blocked: dict[str, str] = {}
        active_resources: set[str] = set()
        max_workers = max(1, self.profile.max_parallel_stages)

        order_set = set(ordered)

        def dependencies_ready(name: str) -> bool:
            stage = self.profile.stages[name]
            needs = all(dep in completed or dep not in order_set for dep in stage.needs)
            if not needs:
                return False
            if stage.kind == "deploy" and deploy_barrier and not deploy_barrier.issubset(completed):
                return False
            return True

        def failed_dependency(name: str) -> str | None:
            stage = self.profile.stages[name]
            dependencies = list(stage.needs)
            if stage.kind == "deploy":
                dependencies.extend(deploy_barrier)
            return next((dep for dep in dependencies if dep in failures or dep in blocked), None)

        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="fpga-flow") as pool:
            while pending or running:
                made_progress = False
                for name in list(pending):
                    failed_dep = failed_dependency(name)
                    if failed_dep is not None:
                        blocked[name] = f"前置阶段 {failed_dep!r} 未通过"
                        pending.remove(name)
                        made_progress = True
                for name in list(pending):
                    if len(running) >= max_workers:
                        break
                    if not dependencies_ready(name):
                        continue
                    stage = self.profile.stages[name]
                    resources = self._resource_keys(stage, target)
                    if resources & active_resources:
                        continue
                    active_stage_names = {entry[0] for entry in running.values()}
                    output_conflict = any(
                        _output_patterns_overlap(left, right)
                        for active_name in active_stage_names
                        for left in stage.outputs
                        for right in self.profile.stages[active_name].outputs
                    )
                    if output_conflict:
                        continue
                    prevalidated_dependencies: dict[str, Mapping[str, Any]] | None = None
                    if (stage.kind == "deploy" and stage.options.get("bundle_scope") == "dependency_outputs"
                            and all(dep not in execute_set for dep in stage.needs)):
                        candidate_records = {dep: prevalidated_skipped.get(dep) for dep in stage.needs}
                        if all(isinstance(record, Mapping) for record in candidate_records.values()):
                            prevalidated_dependencies = {
                                dep: record for dep, record in candidate_records.items()
                                if isinstance(record, Mapping)
                            }
                    future = pool.submit(
                        copy_context().run, self._execute_stage, stage, target=target, force=force,
                        allow_side_effects=allow_side_effects,
                        prevalidated_dependencies=prevalidated_dependencies,
                        reuse_only=name in protected,
                    )
                    running[future] = (name, resources)
                    active_resources.update(resources)
                    pending.remove(name)
                    made_progress = True
                if running:
                    done, _ = wait(tuple(running), return_when=FIRST_COMPLETED)
                    for future in done:
                        name, resources = running.pop(future)
                        active_resources.difference_update(resources)
                        try:
                            results[name] = future.result()
                            completed.add(name)
                        except Exception as exc:
                            failures[name] = exc
                    continue
                if pending and not made_progress:
                    for name in pending:
                        blocked[name] = "依赖阶段未完成，无法调度"
                    pending.clear()

        if len(failures) == 1 and not blocked:
            error = next(iter(failures.values()))
            if isinstance(error, FlowError):
                raise error
            raise FlowError("FLOW-STAGE-FAILED", str(error)) from error
        if failures or blocked:
            details = [f"{name}: {message}" for name, message in failures.items()]
            details.extend(f"{name}: {message}" for name, message in blocked.items())
            raise FlowError("FLOW-SCHEDULE-FAILED", "阶段调度未完成；" + "；".join(details))
        return [results[name] for name in execute_order]

    def build(self, stage: str, *, with_deps: bool = False, force: bool = False,
              target: str | None = None, allow_side_effects: bool = False,
              wait_lock: bool = False, reuse_only: Sequence[str] = ()) -> dict[str, Any]:
        with self._mutation_guard("build", wait_lock=wait_lock):
            requested = self.profile.stages.get(stage)
            if requested is None:
                raise FlowError("FLOW-STAGE-UNKNOWN", f"未知阶段：{stage}")
            if requested.kind != "build":
                raise FlowError("FLOW-STAGE-KIND", f"build 需要 kind=build，但阶段 {stage!r} 的 kind 是 {requested.kind!r}")
            selected_target = self._target(target, requested)
            order = topological_order(self.profile, [stage]) if with_deps else [stage]
            if any(self.profile.stages[name].kind == "deploy" for name in order):
                raise FlowError("FLOW-RELEASE-DEPLOY-BLOCKED", "build --with-deps 不会部署；请显式调用 deploy")
            execute = order if with_deps else [stage]
            completed = self._execute_schedule(
                order, execute, target=selected_target, force=force,
                allow_side_effects=allow_side_effects, reuse_only=reuse_only,
            )
            self._refresh_bundle(selected_target, required=False)
            return {"status": "succeeded", "operation": "build", "project": self.profile.project_name,
                    "target": selected_target, "stages": completed}

    def validate(self, suite: str, *, force: bool = False, target: str | None = None,
                 allow_side_effects: bool = False, wait_lock: bool = False,
                 budget_id: str | None = None, budget_seconds: int | None = None,
                 full_reason: str | None = None) -> dict[str, Any]:
        from .decision import dispatch_policy, prepare
        from .decision_run import execute
        if suite not in self.profile.suites:
            raise FlowError("FLOW-SUITE-UNKNOWN", f"未知验证套件 {suite!r}")
        guarded = set(dispatch_policy(self.profile).get("guard_stages", ()))
        requested = topological_order(self.profile, self.profile.suites[suite])
        if full_reason is not None and (not full_reason.strip() or budget_id is not None):
            raise FlowError("FLOW-SCOPE", "A full regression needs a reason and cannot replace a budgeted request")
        if budget_seconds is not None and not budget_id:
            raise FlowError("FLOW-BUDGET", "Supply --budget-id to share a time limit")
        if budget_id is not None:
            if force or allow_side_effects or wait_lock or target not in (None, self.profile.default_target):
                raise FlowError("FLOW-BUDGET", "Budgeted validation requires default target and bounded options")
            limits = {"budget_id":budget_id, "jobs":2}
            if budget_seconds is not None:
                limits["budget_seconds"] = budget_seconds
            plan = prepare(self, [], goal="quick-validation", limits=limits, task_id=None,
                           stages=[], suites=[suite], rationale="validate " + suite)
            if plan["status"] != "ready":
                return plan
            return execute(self, plan, None)
        if guarded.intersection(requested) and full_reason is None:
            raise FlowError("FLOW-BUDGET", "Use --budget-id ID or request --full-reason TEXT for explicit regression")
        with self._mutation_guard("validate", wait_lock=wait_lock):
            selected_target = self._target(target)
            suite_stages = self.profile.suites[suite]
            order = topological_order(self.profile, suite_stages)
            selected = set(suite_stages)
            for name in suite_stages:
                stage = self.profile.stages[name]
                if stage.kind not in {"test", "validate"}:
                    raise FlowError("FLOW-SUITE-KIND", f"套件阶段 {name!r} 的 kind 必须是 test 或 validate")
                if selected_target and stage.target and stage.target != selected_target:
                    raise FlowError("FLOW-TARGET-MISMATCH", f"套件 {suite!r} 包含为目标 {stage.target!r} 配置的阶段 {name!r}")
            results = self._execute_schedule(
                order, selected, target=selected_target, force=force,
                allow_side_effects=allow_side_effects,
            )
            self._record_validations(results)
            return {"status": "succeeded", "operation": "validate", "suite": suite,
                    **({"full_reason":full_reason} if full_reason else {}),
                    "project": self.profile.project_name, "target": selected_target, "stages": results}

    def _deploy_stages(self, target: str) -> list[str]:
        return [name for name, stage in self.profile.stages.items()
                if stage.kind == "deploy" and stage.target == target]

    def _check_destructive(self, stage_names: Sequence[str], allow_destructive: bool) -> None:
        destructive = [name for name in stage_names if self.profile.stages[name].destructive]
        if destructive and not allow_destructive:
            raise FlowError("FLOW-DESTRUCTIVE-ACK", "破坏性阶段必须使用 --allow-destructive 显式确认：" + ", ".join(destructive))

    def _select_deploy_stages(self, target: str, stage_name: str | None = None) -> list[str]:
        candidates = self._deploy_stages(target)
        if stage_name is not None:
            stage = self.profile.stages.get(stage_name)
            if stage is None or stage.kind != "deploy":
                raise FlowError("FLOW-DEPLOY-STAGE-UNKNOWN", f"未知部署阶段：{stage_name!r}")
            if stage.target != target:
                raise FlowError("FLOW-DEPLOY-TARGET-MISMATCH", f"阶段 {stage_name!r} 未配置用于目标 {target!r}")
            return [stage_name]
        if not candidates:
            raise FlowError("FLOW-DEPLOY-STAGE-MISSING", f"目标 {target!r} 没有配置部署阶段")
        if len(candidates) > 1:
            raise FlowError(
                "FLOW-DEPLOY-AMBIGUOUS",
                f"目标 {target!r} 对应多个部署阶段：{', '.join(candidates)}；请显式指定 --stage",
            )
        return candidates

    def deploy(self, target: str, *, stage_name: str | None = None,
               allow_destructive: bool = False, allow_side_effects: bool = False,
               wait_lock: bool = False) -> dict[str, Any]:
        with self._mutation_guard("deploy", wait_lock=wait_lock):
            selected_target = self._target(target)
            if selected_target is None:
                raise FlowError("FLOW-TARGET-REQUIRED", "deploy 必须显式指定 --target")
            selected = self._select_deploy_stages(selected_target, stage_name)
            self._check_destructive(selected, allow_destructive)
            self._check_side_effects(selected, allow_side_effects)
            order = topological_order(self.profile, selected)
            results = self._execute_schedule(
                order, selected, target=selected_target, force=True,
                allow_side_effects=allow_side_effects,
            )
            self._record_deployments(results)
            return {"status": "succeeded", "operation": "deploy", "project": self.profile.project_name,
                    "target": selected_target, "deploy_stage": selected[0], "stages": results}

    def release(self, *, target: str | None = None, deploy: bool = False,
                deploy_stage: str | None = None, stage_name: str | None = None,
                allow_destructive: bool = False,
                allow_side_effects: bool = False, force: bool = False,
                wait_lock: bool = False, include_optional: bool = False) -> dict[str, Any]:
        with self._mutation_guard("release", wait_lock=wait_lock):
            if stage_name is not None:
                if deploy or deploy_stage is not None:
                    raise FlowError(
                        "FLOW-RELEASE-STAGE-DEPLOY",
                        "--stage cannot be combined with --deploy or --deploy-stage",
                    )
                requested = self.profile.stages.get(stage_name)
                if requested is None:
                    raise FlowError("FLOW-STAGE-UNKNOWN", f"unknown release stage: {stage_name}")
                if requested.kind != "build":
                    raise FlowError(
                        "FLOW-STAGE-KIND",
                        f"release --stage requires kind=build, but {stage_name!r} is {requested.kind!r}",
                    )
                selected_target = self._target(target, requested)
                order = topological_order(self.profile, [stage_name])
                if any(self.profile.stages[name].kind == "deploy" for name in order):
                    raise FlowError("FLOW-RELEASE-DEPLOY-BLOCKED", "stage refresh cannot include deploy stages")
                self._check_side_effects([stage_name], allow_side_effects)
                stages = self._execute_schedule(
                    order, [stage_name], target=selected_target, force=True,
                    allow_side_effects=allow_side_effects,
                )
                self._refresh_bundle(selected_target, required=False)
                return {
                    "status": "succeeded",
                    "operation": "release",
                    "project": self.profile.project_name,
                    "target": selected_target,
                    "deploy_requested": False,
                    "release_stage": stage_name,
                    "stages": stages,
                }
            selected_target = self._target(target)
            if deploy_stage is not None and not deploy:
                raise FlowError("FLOW-RELEASE-DEPLOY-OPTIN", "--deploy-stage 必须与显式的 --deploy 一起使用")
            if deploy and selected_target is None:
                raise FlowError("FLOW-TARGET-REQUIRED", "release --deploy 必须指定 --target")
            matching_deploy = self._select_deploy_stages(selected_target, deploy_stage) if deploy and selected_target else []
            if deploy:
                self._check_destructive(matching_deploy, allow_destructive)
                for name in matching_deploy:
                    stage = self.profile.stages[name]
                    options = dict(self.profile.targets.get(stage.target or selected_target, {}))
                    options.update(stage.options)
                    if _runner_name(stage) == "amd.qspi.program" and options.get("verify") is not True:
                        raise FlowError("FLOW-RELEASE-QSPI-VERIFY", "发布 QSPI 必须启用读回校验")
            def has_deployment_ancestor(name: str) -> bool:
                pending = list(self.profile.stages[name].needs)
                visited: set[str] = set()
                while pending:
                    dependency = pending.pop()
                    if dependency in visited:
                        continue
                    visited.add(dependency)
                    if self.profile.stages[dependency].kind == "deploy":
                        return True
                    pending.extend(self.profile.stages[dependency].needs)
                return False

            release_policy = dict(self.profile.release_policy)
            required_suites: list[str] = []
            optional_suites: list[str] = []
            if self.profile.project_manifest_schema_version == 2:
                required_suites = list(release_policy.get("required_suites", []))
                configured_optional = list(release_policy.get("optional_suites", []))
                unknown_suites = sorted((set(required_suites) | set(configured_optional)) - set(self.profile.suites))
                if unknown_suites:
                    raise FlowError("FLOW-RELEASE-SUITE", f"release policy references unknown suites: {unknown_suites}")
                selected_names = {
                    name for name, stage in self.profile.stages.items()
                    if stage.kind == "build"
                    and (selected_target is None or stage.target is None or stage.target == selected_target)
                }
                for stage_name in release_policy.get("required_stages", []):
                    if stage_name not in self.profile.stages:
                        raise FlowError("FLOW-RELEASE-STAGE", f"release policy references unknown stage: {stage_name}")
                    if self.profile.stages[stage_name].kind == "deploy":
                        raise FlowError("FLOW-RELEASE-DEPLOY-BLOCKED", "release gates cannot contain deploy stages")
                    selected_names.add(stage_name)
                active_suites = required_suites + (configured_optional if include_optional else [])
                for suite_name in active_suites:
                    selected_names.update(self.profile.suites[suite_name])
                selected = [
                    name for name, stage in self.profile.stages.items()
                    if name in selected_names
                    and stage.kind != "deploy"
                    and not has_deployment_ancestor(name)
                    and (selected_target is None or stage.target is None or stage.target == selected_target)
                ]
                skipped_optional_suites = [] if include_optional else configured_optional
            else:
                selected = [name for name, stage in self.profile.stages.items()
                            if stage.kind in {"build", "test", "validate"}
                            and not has_deployment_ancestor(name)
                            and (selected_target is None or stage.target is None or stage.target == selected_target)]
                skipped_optional_suites = []
            if deploy:
                selected.extend(matching_deploy)
            self._check_side_effects(selected, allow_side_effects)
            order = topological_order(self.profile, selected)
            deployment_names = set(matching_deploy)
            if getattr(self.profile.project_descriptor, "ip", None) is not None and not deploy:
                # IP plans include transitive producers. A clean release must run them
                # even when a required suite only names the last stage in a chain.
                if any(self.profile.stages[name].kind == "deploy" for name in order):
                    raise FlowError("FLOW-RELEASE-DEPLOY-BLOCKED", "IP release requires deployment")
                self._check_side_effects(order, allow_side_effects)
                selected = list(order)

            def depends_on_deployment(name: str) -> bool:
                pending = list(self.profile.stages[name].needs)
                visited: set[str] = set()
                while pending:
                    dependency = pending.pop()
                    if dependency in deployment_names:
                        return True
                    if dependency not in visited:
                        visited.add(dependency)
                        pending.extend(self.profile.stages[dependency].needs)
                return False

            barrier = {
                name for name in selected
                if self.profile.stages[name].kind in {"build", "test", "validate"}
                and not depends_on_deployment(name)
            }
            results = self._execute_schedule(
                order, selected, target=selected_target, force=force,
                allow_side_effects=allow_side_effects, deploy_barrier=barrier if deploy else set(),
            )
            self._refresh_bundle(selected_target, required=False)
            self._record_deployments(results)
            return {"status": "succeeded", "operation": "release", "project": self.profile.project_name,
                    "target": selected_target, "deploy_requested": deploy,
                    "deploy_stage": matching_deploy[0] if matching_deploy else None,
                    "required_suites": required_suites, "skipped_optional_suites": skipped_optional_suites,
                    "stages": results}

    def _scope_stages(self, *, target: str | None = None, stage: str | None = None,
                      suite: str | None = None, include_deploy_by_default: bool = True
                      ) -> tuple[str | None, list[str], list[str]]:
        if stage is not None and suite is not None:
            raise FlowError("FLOW-SCOPE-CONFLICT", "stage 与 suite 不能同时指定")
        selected_target = self._target(target)
        if stage is not None:
            if stage not in self.profile.stages:
                raise FlowError("FLOW-STAGE-UNKNOWN", f"未知阶段：{stage}")
            requested = [stage]
        elif suite is not None:
            if suite not in self.profile.suites:
                raise FlowError("FLOW-SUITE-UNKNOWN", f"未知验证套件 {suite!r}")
            requested = list(self.profile.suites[suite])
        else:
            requested = [
                name for name, item in self.profile.stages.items()
                if include_deploy_by_default or item.kind != "deploy"
            ]
        for name in requested:
            item = self.profile.stages[name]
            if selected_target and item.target and item.target != selected_target:
                raise FlowError("FLOW-TARGET-MISMATCH",
                                f"阶段 {name!r} 固定使用目标 {item.target!r}")
        order = topological_order(self.profile, requested) if requested else []
        return selected_target, requested, order

    def _config_argument(self) -> str:
        try:
            return self.profile.config_path.relative_to(self.profile.root).as_posix()
        except ValueError:
            return str(self.profile.config_path)

    @staticmethod
    def _command_text(argv: Sequence[str]) -> str:
        return subprocess.list2cmdline(list(argv)) if os.name == "nt" else shlex.join(list(argv))

    def _cli_argv(self, action: str, *arguments: str) -> list[str]:
        option = "--project" if self.profile.project_descriptor is not None else "--config"
        return ["fpga-flow", option, self._config_argument(), action, *arguments]

    def _stage_action(self, stage: StageConfig, *, target: str | None,
                      suite: str | None = None, with_deps: bool = False) -> list[str] | None:
        if stage.kind == "build":
            args = ["--stage", stage.name]
            affected = topological_order(self.profile, [stage.name]) if with_deps else [stage.name]
            if with_deps:
                args.append("--with-deps")
            action = "build"
        elif stage.kind in {"test", "validate"}:
            matching = [name for name, names in self.profile.suites.items() if stage.name in names]
            selected_suite = suite if suite in matching else (matching[0] if matching else None)
            if selected_suite is None:
                return None
            args = ["--suite", selected_suite]
            affected = list(self.profile.suites[selected_suite])
            action = "validate"
        elif stage.kind == "deploy":
            selected = self._select_deploy_stages(target or stage.target or "", stage.name)
            args = ["--target", target or stage.target or "", "--stage", selected[0]]
            affected = [stage.name]
            if stage.destructive:
                args.append("--allow-destructive")
            action = "deploy"
        else:
            return None
        selected_target = target or stage.target
        if selected_target and "--target" not in args:
            args.extend(["--target", selected_target])
        if any(self.profile.stages[name].side_effects for name in affected):
            args.append("--allow-side-effects")
        return self._cli_argv(action, *args)

    def _file_tail(self, path: Path, count: int) -> list[str]:
        if count <= 0:
            return []
        try:
            from collections import deque
            with path.open("r", encoding="utf-8", errors="replace") as stream:
                return [line.rstrip("\r\n") for line in deque(stream, maxlen=count)]
        except OSError:
            return []

    def doctor(self, *, target: str | None = None, stage: str | None = None,
               suite: str | None = None, wait_lock: bool = False) -> dict[str, Any]:
        selected_target, requested, _ = self._scope_stages(
            target=target, stage=stage, suite=suite, include_deploy_by_default=True
        )
        scope_names = requested if stage is not None or suite is not None else [
            name for name, item in self.profile.stages.items()
            if selected_target is None or item.target is None or item.target == selected_target
        ]
        for name in scope_names:
            self._validate_runner_toolchains(self.profile.stages[name])
        toolchain_names = list(dict.fromkeys(
            toolchain for name in scope_names for toolchain in self.profile.stages[name].toolchains
        ))
        if not scope_names and stage is None and suite is None and selected_target is None:
            toolchain_names = list(self.profile.toolchains)

        with self._mutation_guard("doctor", wait_lock=wait_lock):
            run_id = _new_run_id()
            run_dir = self.store.run_path(run_id).parent
            run_dir.mkdir(parents=True, exist_ok=False)
            if self._active_run_lock is not None:
                self._active_run_lock.set_run(run_id)
            started = utc_now()
            self._notify({"event": "doctor_started", "run_id": run_id, "target": selected_target})
            versions, details, okay = self._probe_all_toolchains(run_dir, toolchain_names)
            preflight: dict[str, dict[str, Any]] = {}
            warnings: list[str] = []
            for name in scope_names:
                item = self.profile.stages[name]
                runner = _runner_name(item)
                if runner == "command":
                    continue
                provider = self.providers.get(runner)
                probe = getattr(provider, "preflight", None) if provider is not None else None
                if not callable(probe):
                    preflight[name] = {"status": "not_probed", "runner": runner,
                                       "detail": "provider 未提供只读预检"}
                    continue
                stage_target = item.target or selected_target
                try:
                    preflight_run_id = f"doctor-{run_id}"
                    with self._stage_target_lock(item, stage_target, preflight_run_id):
                        result = dict(probe(item, self.profile, run_dir / "preflight" / name, stage_target))
                    probe_status = str(result.get("status", "ok"))
                    preflight[name] = {"status": probe_status, "runner": runner, "result": result}
                    if probe_status == "warning":
                        warnings.append(f"{name}: {result.get('detail', '预检警告')}")
                    elif probe_status != "ok":
                        okay = False
                except Exception as exc:
                    preflight[name] = {"status": "failed", "runner": runner,
                                       "error": f"{type(exc).__name__}: {exc}"}
                    okay = False

            toolchain_warnings = [name for name, value in details.items()
                                  if value.get("status") == "warning"]
            warnings.extend(f"{name}: {details[name].get('detail')}" for name in toolchain_warnings)
            status = "failed" if not okay else ("warning" if warnings else "succeeded")
            completed = utc_now()
            record: dict[str, Any] = {
                "schema_version": SCHEMA_VERSION, "stage": "doctor", "status": status,
                "target": selected_target, "scope": {"stage": stage, "suite": suite},
                "selected_stages": scope_names, "tool_versions": versions,
                "local_config": _config_summary(self.profile),
                "toolchain_details": details, "preflight_details": preflight,
                "warnings": warnings, "inputs": {}, "dependencies": {}, "outputs": {},
                "command": [], "started_at_utc": started, "completed_at_utc": completed,
            }
            _write_json(run_dir / "command.json", {"action": "doctor", "target": selected_target,
                                                    "stage": stage, "suite": suite})
            _write_json(run_dir / "execution.json", {"succeeded": okay, "started_at_utc": started,
                                                       "completed_at_utc": completed})
            (run_dir / "stdout.log").write_text(json.dumps(
                {"toolchains": details, "preflight": preflight}, ensure_ascii=False, indent=2
            ) + "\n", encoding="utf-8")
            (run_dir / "stderr.log").write_text("\n".join(warnings) + ("\n" if warnings else ""),
                                                encoding="utf-8")
            record["evidence"] = _evidence_hashes(self.profile.root, run_dir)
            self.store.record_run(run_id, "doctor", record)
            self._notify({"event": "doctor_finished", "run_id": run_id, "status": status})
            return {"run_id": run_id, **record}

    def plan(self, *, target: str | None = None, stage: str | None = None,
             suite: str | None = None) -> dict[str, Any]:
        if self.profile.project_descriptor is not None and not self.profile.stages:
            intake = dict(getattr(self.profile.project_descriptor, "intake", {}))
            return {
                "status": "needs-configuration",
                "project": self.profile.project_name,
                "project_id": self.profile.project_id,
                "target": target or self.profile.default_target,
                "commands_launched": False,
                "stages": [],
                "blockers": [{
                    "code": "workflow_stages_missing",
                    "detail": "fpga-project.toml has no workflow stages yet",
                    "intake_report_id": intake.get("report_id"),
                }],
            }
        selected_target, requested, order = self._scope_stages(
            target=target, stage=stage, suite=suite, include_deploy_by_default=True
        )
        manifest = self.store.load()
        memo: dict[tuple[str, str | None], tuple[bool, str, Mapping[str, Any] | None]] = {}
        rows: list[dict[str, Any]] = []
        for name in order:
            item = self.profile.stages[name]
            summary = manifest.get("stages", {}).get(name, {})
            last_elapsed = summary.get("elapsed_seconds") if isinstance(summary, Mapping) else None
            row: dict[str, Any] = {
                "stage": name, "kind": item.kind, "runner": _runner_name(item),
                "target": item.target, "needs": list(item.needs),
                "toolchains": list(item.toolchains), "resources": list(item.resources),
                "side_effects": list(item.side_effects),
                "requires_side_effect_ack": bool(item.side_effects),
                "description": item.description, "timeout_seconds": item.timeout_seconds,
                "last_run_id": summary.get("run_id") if isinstance(summary, Mapping) else None,
                "last_status": summary.get("status") if isinstance(summary, Mapping) else None,
                "last_success_run_id": (summary.get("last_success_run_id") or (summary.get("run_id") if summary.get("status") == "succeeded" else None)) if isinstance(summary, Mapping) else None,
                "last_elapsed_seconds": last_elapsed,
            }
            try:
                self._check_runner(item)
            except FlowError as exc:
                row.update({"action": "blocked", "status": "fail",
                            "detail": f"{exc.code}: {exc}"})
                rows.append(row)
                continue
            if item.kind == "deploy":
                if _runner_name(item) == "amd.zynq.jtag":
                    from .providers.amd import ZynqJTAGProvider, missing_jtag_options
                    missing = (missing_jtag_options(item, self.profile, item.target or selected_target)
                               if isinstance(self.providers.get(_runner_name(item)), ZynqJTAGProvider) else [])
                    if missing:
                        row["missing_target_options"] = missing
                        row["configuration_hint"] = (
                            "请核对目标与阶段选项。可用 FPGA_FLOW_LOCAL_CONFIG 显式选择已审查的本机配置。")
                if item.target and selected_target and item.target != selected_target:
                    row.update({"action": "skip-target", "status": "not-selected",
                                "detail": f"阶段固定使用目标 {item.target!r}"})
                elif stage == name:
                    if row.get("missing_target_options"):
                        row.update({"action": "blocked", "status": "fail",
                                    "detail": "JTAG 缺少 " + ", ".join(row["missing_target_options"])
                                              + "。" + row["configuration_hint"]})
                    else:
                        row.update({"action": "deploy", "status": "explicit-only",
                                    "detail": "需显式选择该部署阶段"})
                else:
                    row.update({"action": "explicit-deploy-only", "status": "blocked",
                                "detail": "部署阶段不会由 plan 或 release 自动执行"})
                rows.append(row)
                continue
            if item.kind == "validate":
                row.update({"action": "validate", "status": "explicit-only",
                            "detail": "验证阶段每次显式请求都会重新运行"})
                rows.append(row)
                continue
            try:
                valid, detail, record = self._cache_state(name, manifest, memo, set(), selected_target)
                evidence = _evidence_status(self.profile.root, record, self.store) if record else "missing"
                command = list(item.command)
                if _runner_name(item) == "command" and item.command:
                    fields = {"root": str(self.profile.root), "out_dir": str(self.profile.output_dir),
                              "run_dir": "<run_dir>", "target": selected_target or ""}
                    command = list(_format_argv(item.command, fields))
                if valid:
                    row.update({"action": "cache-hit", "status": "succeeded", "detail": detail,
                                "run_id": record.get("run_id") if record else None, "evidence": evidence})
                else:
                    row.update({"action": "run", "status": "pending", "detail": detail,
                                "evidence": evidence, "command_argv": command})
            except FlowError as exc:
                row.update({"action": "blocked", "status": "fail", "detail": f"{exc.code}: {exc}"})
            rows.append(row)
        return {
            "status": "ready", "project": self.profile.project_name, "target": selected_target,
            "scope": {"stage": stage, "suite": suite}, "commands_launched": False,
            "local_config": _config_summary(self.profile),
            "max_parallel_stages": self.profile.max_parallel_stages, "stages": rows,
        }

    def status(self, *, target: str | None = None, stage: str | None = None,
               suite: str | None = None) -> dict[str, Any]:
        manifest = self.store.load()
        plan = self.plan(target=target, stage=stage, suite=suite)
        stage_records = manifest.get("stages", {})
        rows: list[dict[str, Any]] = []
        for row in plan["stages"]:
            summary = stage_records.get(row["stage"], {}) if isinstance(stage_records, Mapping) else {}
            try:
                previous = self.store.stage_record(manifest, row["stage"]) or summary
            except ManifestError:
                previous = summary
            last_status = summary.get("status") if isinstance(summary, Mapping) else None
            status_row = {
                **row,
                "last_status": last_status,
                "last_run_id": summary.get("run_id") if isinstance(summary, Mapping) else None,
                "last_error": previous.get("error") if isinstance(previous, Mapping) else None,
                "last_success_run_id": (summary.get("last_success_run_id") or (summary.get("run_id") if last_status == "succeeded" else None)) if isinstance(summary, Mapping) else None,
                "last_evidence": _evidence_status(self.profile.root, previous, self.store)
                if isinstance(previous, Mapping) else "missing",
            }
            if (row.get("action") in {"explicit-deploy-only", "validate"}
                    and last_status in {"running", "succeeded", "failed"}):
                status_row["status"] = last_status
            rows.append(status_row)
        run_ids = list(manifest.get("run_ids", []))
        return {
            "status": "ok", "project": self.profile.project_name, "target": plan["target"],
            "latest_run_id": manifest.get("latest_run_id"), "run_count": manifest.get("run_count", len(run_ids)),
            "recent_run_ids": run_ids[-10:], "stages": rows,
        }

    def resume(self, *, target: str | None = None, stage: str | None = None,
               suite: str | None = None) -> dict[str, Any]:
        selected_target, requested, order = self._scope_stages(
            target=target, stage=stage, suite=suite, include_deploy_by_default=False
        )
        manifest = self.store.load()
        plan = self.plan(target=selected_target, stage=stage, suite=suite)
        row_by_name = {row["stage"]: row for row in plan["stages"]}
        stage_records = manifest.get("stages", {})
        if stage is not None or suite is not None:
            failure_order = order
        else:
            failure_order = [
                name for name, item in self.profile.stages.items()
                if selected_target is None or item.target is None or item.target == selected_target
            ]
        for name in failure_order:
            summary = stage_records.get(name, {}) if isinstance(stage_records, Mapping) else {}
            if not isinstance(summary, Mapping) or summary.get("status") not in {"running", "failed"}:
                continue
            run_id = summary.get("run_id")
            command = self._cli_argv("watch", "--run-id", str(run_id), "--tail-lines", "80")
            return {
                "status": "needs-attention", "project": self.profile.project_name,
                "target": selected_target, "latest_run_id": manifest.get("latest_run_id"),
                "next_action": {"kind": "inspect-run", "stage": name, "run_id": run_id,
                                "reason": summary.get("error") or "阶段运行尚未完成",
                                "argv": command, "command": self._command_text(command)},
            }
        plan_rows = row_by_name
        if stage is None and suite is None:
            requested = [name for name in order if self.profile.stages[name].kind != "deploy"]
        for name in order:
            if name not in plan_rows:
                continue
            row = plan_rows[name]
            item = self.profile.stages[name]
            action = row.get("action")
            if action == "cache-hit" or action == "skip-target":
                continue
            if action == "blocked" and item.kind != "deploy":
                return {
                    "status": "needs-attention", "project": self.profile.project_name,
                    "target": selected_target, "latest_run_id": manifest.get("latest_run_id"),
                    "next_action": {"kind": "blocked", "stage": name, "reason": row.get("detail")},
                }
            if item.kind == "deploy":
                if stage != name:
                    required = any(name in topological_order(self.profile, [requested_name])[1:]
                                   for requested_name in requested)
                    if not required:
                        continue
                if stage != name:
                    valid_deploy, _, _ = self._cache_state(
                        name, manifest=manifest, target=item.target or selected_target
                    )
                    if valid_deploy:
                        continue
                argv = self._stage_action(item, target=selected_target)
            elif item.kind in {"test", "validate"}:
                matching_suites = [key for key, names in self.profile.suites.items() if name in names]
                chosen_suite = suite if suite in matching_suites else (matching_suites[0] if matching_suites else None)
                if chosen_suite is None:
                    return {
                        "status": "needs-attention", "project": self.profile.project_name,
                        "target": selected_target, "latest_run_id": manifest.get("latest_run_id"),
                        "next_action": {"kind": "blocked", "stage": name,
                                        "reason": "阶段未加入任何验证套件"},
                    }
                argv = self._stage_action(item, target=selected_target, suite=chosen_suite)
            else:
                dependency_stale = any(
                    not self._cache_state(dep, manifest=manifest, target=self.profile.stages[dep].target or selected_target)[0]
                    for dep in item.needs if self.profile.stages[dep].kind != "deploy"
                )
                argv = self._stage_action(item, target=selected_target, with_deps=dependency_stale)
            if argv is None:
                continue
            return {
                "status": "pending", "project": self.profile.project_name,
                "target": selected_target, "latest_run_id": manifest.get("latest_run_id"),
                "next_action": {"kind": action, "stage": name, "reason": row.get("detail"),
                                "side_effects": list(item.side_effects),
                                "argv": argv, "command": self._command_text(argv)},
            }
        return {
            "status": "ready", "project": self.profile.project_name,
            "target": selected_target, "latest_run_id": manifest.get("latest_run_id"),
            "next_action": None, "detail": "所选范围没有待执行阶段",
        }

    def watch(self, run_id: str, *, tail_lines: int = 40) -> dict[str, Any]:
        if type(tail_lines) is not int or not 0 <= tail_lines <= 500:
            raise FlowError("FLOW-WATCH-TAIL", "tail_lines 必须是 0 到 500 之间的整数")
        try:
            record_path = self.store.run_path(run_id)
        except ManifestError as exc:
            raise FlowError("FLOW-RUN-ID", str(exc)) from exc
        run_dir = record_path.parent
        if not run_dir.is_dir():
            raise FlowError("FLOW-RUN-NOT-FOUND", f"没有找到 run_id={run_id}")
        record = None
        if record_path.is_file():
            try:
                record = self.store.read_run_record(run_id)
            except ManifestError:
                record = None
        execution: dict[str, Any] = {}
        execution_path = run_dir / "execution.json"
        if execution_path.is_file():
            try:
                value = json.loads(execution_path.read_text(encoding="utf-8"))
                execution = value if isinstance(value, dict) else {}
            except (OSError, json.JSONDecodeError):
                execution = {}
        summary = None
        manifest = self.store.load()
        for value in manifest.get("stages", {}).values():
            if isinstance(value, Mapping) and value.get("run_id") == run_id:
                summary = value
                break
        status = record.get("status") if isinstance(record, Mapping) else None
        status = status or execution.get("state") or (summary.get("status") if isinstance(summary, Mapping) else "unknown")
        log_files = []
        for path in sorted(run_dir.rglob("*.log"), key=lambda p: p.stat().st_mtime):
            relative = path.relative_to(run_dir).as_posix()
            log_files.append({"path": relative, "tail": self._file_tail(path, tail_lines)})
        return {
            "status": status, "run_id": run_id,
            "stage": (record or summary or {}).get("stage"),
            "target": (record or summary or {}).get("target"),
            "started_at_utc": (record or {}).get("started_at_utc") or execution.get("started_at_utc"),
            "completed_at_utc": (record or {}).get("completed_at_utc") if isinstance(record, Mapping) else None,
            "error_code": (record or {}).get("error_code") if isinstance(record, Mapping) else None,
            "error": (record or {}).get("error") if isinstance(record, Mapping) else None,
            "execution": execution, "logs": log_files,
        }

    def history(self, *, limit: int = 20, before_run_id: str | None = None,
                stage: str | None = None) -> dict[str, Any]:
        try:
            records = self.store.list_runs(limit=limit, before_run_id=before_run_id, stage=stage)
        except ManifestError as exc:
            raise FlowError("FLOW-HISTORY", str(exc)) from exc
        summaries = [{
            "run_id": item.get("run_id"), "stage": item.get("stage"), "kind": item.get("kind"),
            "status": item.get("status"), "target": item.get("target"),
            "started_at_utc": item.get("started_at_utc"),
            "completed_at_utc": item.get("completed_at_utc"),
            "elapsed_seconds": item.get("elapsed_seconds"),
            "error_code": item.get("error_code"), "error": item.get("error"),
        } for item in records]
        return {"status": "ok", "project": self.profile.project_name,
                "count": len(summaries), "stage_filter": stage, "runs": summaries}
