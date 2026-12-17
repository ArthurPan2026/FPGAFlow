"""FPGAFlow 的跨平台命令行接口。"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
import time
import tomllib
import uuid
from typing import Any, Sequence

from . import __version__

lazy from .config import ProfileError
lazy from .engine import FlowEngine, FlowError
lazy from .fingerprint import FingerprintError
lazy from .manifest import ManifestError
lazy from .providers.amd import builtin_providers


class ChineseArgumentParser(argparse.ArgumentParser):
    """使用中文帮助提示的参数解析器。"""

    def __init__(self, *args: Any, **kwargs: Any):
        kwargs.setdefault("add_help", False)
        super().__init__(*args, **kwargs)
        self.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")


def build_parser() -> argparse.ArgumentParser:
    parser = ChineseArgumentParser(prog="fpga-flow", description="AMD FPGA 构建、验证与板级流程工具")
    parser._positionals.title = "命令"
    parser._optionals.title = "选项"
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", default=None, help="兼容模式的完整 Flow profile 文件")
    parser.add_argument("--project", default=None, help="声明式 FPGA 项目清单")
    parser.add_argument("--reuse-installed", action="store_true", help="Verify and reuse installed catalog pairs")
    parser.add_argument("--workspace", default=None, help="跨项目 fpga-workspace.toml 清单")
    parser.add_argument("--json", dest="json_output", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--details", action="store_true",
                        help="完整展开输入、输出和证据哈希；默认只返回数量")
    subparsers = parser.add_subparsers(dest="action", required=True, parser_class=ChineseArgumentParser)
    from .ip_manager import parse_args as add_ip_commands
    add_ip_commands(subparsers)
    for group, operations in (
        ("knowledge", ["list", "show", "search", "recommend", "audit", "replay", "contribute"]),
        ("skill", ["list", "info", "install", "doctor"]),
    ):
        item = subparsers.add_parser(group, help="Offline IP engineering guidance")
        item.add_argument("operation", choices=operations)
        item.add_argument("term", nargs="?", default="")
        if group == "knowledge":
            item.add_argument("--apply", action="store_true", help="Save a reviewed general principle locally")
            item.add_argument("--replace", metavar="SHA256", help="Expected hash of a local entry to update")
        item.add_argument("--root", type=Path)
        item.add_argument("--json", action="store_true")

    def common(sub: argparse.ArgumentParser) -> None:
        sub._positionals.title = "位置参数"
        sub._optionals.title = "选项"
        sub.add_argument("--config", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        sub.add_argument("--project", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        sub.add_argument("--workspace", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        sub.add_argument("--json", dest="json_output", action="store_true", default=argparse.SUPPRESS,
                         help="输出机器可读 JSON")
        sub.add_argument("--details", action="store_true", default=argparse.SUPPRESS,
                         help="完整展开输入、输出和证据哈希；默认只返回数量")

    def mutating(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--wait-lock", action="store_true",
                         help="项目输出目录被占用时等待；默认立即报告锁持有者")

    inventory = subparsers.add_parser("inventory", help="解析项目配置与 Vivado XPR 并生成源码清单")
    common(inventory)
    mutating(inventory)

    migration = subparsers.add_parser("migrate-hardware", help="核验旧硬件运行证据并迁移")
    common(migration)
    migration.add_argument("--legacy-run", required=True)
    migration.add_argument("--proof", required=True)

    for name in ("doctor", "plan", "status", "resume"):
        sub = subparsers.add_parser(name, help=f"查看 {name} 状态")
        common(sub)
        sub.add_argument("--target", help="目标 profile 标识")
        sub.add_argument("--stage", help="限定到一个阶段")
        sub.add_argument("--suite", help="限定到一个验证套件")
        if name == "doctor":
            mutating(sub)

    build = subparsers.add_parser("build", help="运行构建阶段")
    common(build)
    mutating(build)
    build.add_argument("--stage", required=True, help="kind=build 的阶段名称")
    build.add_argument("--with-deps", action="store_true", help="按依赖顺序运行前置阶段")
    build.add_argument("--force", action="store_true", help="忽略有效的 build/test 阶段缓存")
    build.add_argument("--target", help="目标 profile 标识")
    build.add_argument("--allow-side-effects", action="store_true",
                       help="确认运行 profile 声明的外部副作用阶段")

    validate = subparsers.add_parser("validate", help="运行配置的验证套件")
    common(validate)
    mutating(validate)
    validate.add_argument("--suite", required=True, help="fpga-flow.toml 中的套件名称")
    validate.add_argument("--force", action="store_true", help="强制运行确定性测试阶段")
    validate.add_argument("--target", help="目标 profile 标识")
    validate.add_argument("--allow-side-effects", action="store_true",
                          help="确认运行 profile 声明的外部副作用阶段")

    deploy = subparsers.add_parser("deploy", help="显式部署到一个目标")
    common(deploy)
    mutating(deploy)
    deploy.add_argument("--target", required=True, help="目标 profile 的精确标识")
    deploy.add_argument("--stage", help="同一目标有多种传输方式时，选择一个部署阶段")
    deploy.add_argument("--allow-destructive", action="store_true",
                        help="确认执行配置中标记为破坏性的部署阶段")
    deploy.add_argument("--allow-side-effects", action="store_true",
                        help="确认执行 profile 声明的外部副作用")

    release = subparsers.add_parser("release", help="稳定点发布请使用 release-plan 与 release-run")
    common(release)
    mutating(release)
    release.add_argument("--target", help="目标 profile 标识")
    release.add_argument("--stage", help="只刷新指定 kind=build 阶段，依赖阶段必须已有有效缓存")
    release.add_argument("--deploy", action="store_true", help="同时运行与 --target 匹配的部署阶段")
    release.add_argument("--deploy-stage", help="存在多种传输方式时选择部署阶段")
    release.add_argument("--allow-destructive", action="store_true",
                         help="确认执行破坏性部署阶段")
    release.add_argument("--allow-side-effects", action="store_true",
                         help="确认运行 profile 声明的外部副作用阶段")
    release.add_argument("--force", action="store_true", help="强制运行确定性 build/test 阶段")

    watch = subparsers.add_parser("watch", help="查看运行状态和实时日志尾部")
    common(watch)
    watch.add_argument("--run-id", required=True, help="运行标识")
    watch.add_argument("--tail-lines", type=int, default=40, help="每个日志文件显示的尾部行数")
    watch.add_argument("--follow", action="store_true", help="持续轮询；JSON 模式按行输出快照")
    watch.add_argument("--poll-seconds", type=float, default=1.0, help="follow 轮询间隔")

    history = subparsers.add_parser("history", help="查询不可变运行记录")
    common(history)
    history.add_argument("--limit", type=int, default=20, help="返回记录数，范围为 1 到 500")
    history.add_argument("--before", help="从此 run_id 之前继续查询")
    history.add_argument("--stage", help="筛选阶段名称")

    workspace_run = subparsers.add_parser("run", help="执行跨项目 workspace DAG")
    common(workspace_run)
    mutating(workspace_run)
    workspace_run.add_argument("--force", action="store_true", help="强制运行 workspace 所选阶段")
    workspace_run.add_argument("--include-optional", action="store_true",
                               help="运行标记为 optional 的 host/RTL 回归节点")
    workspace_run.add_argument("--allow-side-effects", action="store_true",
                               help="确认运行 workspace 中声明的板卡或运行时副作用")
    workspace_run.add_argument("--allow-destructive", action="store_true",
                               help="确认运行 workspace 中声明的破坏性操作")

    inspect = subparsers.add_parser("inspect", help="只读检查目录或 ZIP 工程并生成 intake 报告")
    inspect.add_argument("source", help="项目目录或 ZIP 文件")
    inspect.add_argument("--project-id", help="配置草案中的稳定项目标识")
    inspect.add_argument("--report", help="显式指定报告 JSON 输出路径")
    inspect.add_argument("--make-manifest", action="store_true", help="同时在 JSON 结果中返回配置草案")
    inspect.add_argument("--json", dest="json_output", action="store_true")

    for action, help_text in (("manifest-preview", "显示 fpga-project.toml 草案差异"),
                              ("manifest-apply", "写入已审核的 fpga-project.toml 草案")):
        item = subparsers.add_parser(action, help=help_text)
        item.add_argument("--project-root", required=True)
        item.add_argument("--manifest", required=True, help="包含 schema_version=2 配置内容的 TOML 文件")
        item.add_argument("--expected-sha256", help="写入前要求当前配置哈希仍匹配")
        item.add_argument("--json", dest="json_output", action="store_true")

    migrate = subparsers.add_parser("migrate-config", help="将 0.3 配置转换为单一 schema-v2 项目配置")
    migrate.add_argument("--source", required=True, help="旧 fpga-flow.toml 或旧版 fpga-project.toml")
    migrate.add_argument("--output", help="新配置输出路径，默认为同目录 fpga-project.toml")
    migrate.add_argument("--apply", action="store_true", help="应用转换、备份旧配置并归档 fpga-flow.toml")
    migrate.add_argument("--json", dest="json_output", action="store_true")

    fast_plan = subparsers.add_parser("fast-plan", help="根据本轮改动生成最小功能闭环计划")
    common(fast_plan)
    fast_plan.add_argument("--base-revision", help="Git 比较基线；省略时读取工作区变更")
    fast_plan.add_argument("--changed", action="append", default=[], help="显式增加一个项目内变更路径")
    fast_plan.add_argument("--stage", action="append", default=[], help="Agent 增补一个相关阶段")
    fast_plan.add_argument("--suite", action="append", default=[], help="Agent 增补一个针对性验证套件")
    fast_plan.add_argument("--rationale", help="Agent 选择这些检查的原因")
    fast_plan.add_argument("--task-id", help="关联外部任务记录")

    fast_run = subparsers.add_parser("fast-run", help="重新核对输入哈希并执行快速迭代计划")
    common(fast_run)
    fast_run.add_argument("--plan-id", required=True)
    fast_run.add_argument("--approval-id", help="严格模式的一次性授权")
    fast_run.add_argument("--allow-side-effects", action="store_true",
                          help="确认计划中显式列出的板卡/运行时副作用验证")

    release_plan = subparsers.add_parser("release-plan", help="生成稳定点发布计划，不启动工具")
    common(release_plan)
    release_plan.add_argument("--version", required=True)
    release_plan.add_argument("--target")
    release_plan.add_argument("--include-optional", action="store_true")
    release_plan.add_argument("--task-id", help="关联外部任务记录")

    release_run = subparsers.add_parser("release-run", help="执行已审阅的稳定点发布计划并创建本地交付包")
    common(release_run)
    release_run.add_argument("--plan-id", required=True)
    release_run.add_argument("--approval-id", help="严格模式的一次性授权")
    release_run.add_argument("--allow-side-effects", action="store_true",
                             help="确认计划中显式列出的板卡/运行时副作用门槛")

    task_start = subparsers.add_parser("task-start", help="在主机状态目录中新建 Agent 任务记录")
    common(task_start)
    task_start.add_argument("--goal", required=True)
    task_start.add_argument("--mode", choices=("fast", "release"), default="fast")
    task_start.add_argument("--owner-agent")

    task_update = subparsers.add_parser("task-update", help="追加任务决定、验收和下一步")
    common(task_update)
    task_update.add_argument("--task-id", required=True)
    task_update.add_argument("--status")
    task_update.add_argument("--next-action")
    task_update.add_argument("--decision", action="append", default=[])
    task_update.add_argument("--acceptance", action="append", default=[])
    task_update.add_argument("--unverified", action="append", default=[])
    task_update.add_argument("--run-id", action="append", default=[])
    task_update.add_argument("--checkpoint-id", action="append", default=[])
    task_update.add_argument("--delivery-id")

    task_handoff = subparsers.add_parser("handoff", help="导出任务 Markdown/JSON 交接摘要")
    common(task_handoff)
    task_handoff.add_argument("--task-id", required=True)
    task_handoff.add_argument("--format", choices=("both", "markdown", "json"), default="both")

    checkpoint_begin = subparsers.add_parser("checkpoint-begin", help="在 Agent 修改前保存声明路径快照")
    common(checkpoint_begin)
    checkpoint_begin.add_argument("--checkpoint-id")
    checkpoint_begin.add_argument("--task-id")
    checkpoint_begin.add_argument("--label", required=True)
    checkpoint_begin.add_argument("--paths", nargs="+", required=True)

    checkpoint_complete = subparsers.add_parser("checkpoint-complete", help="记录 Agent 修改后的哈希和验收结果")
    common(checkpoint_complete)
    checkpoint_complete.add_argument("--checkpoint-id", required=True)
    checkpoint_complete.add_argument("--passed", action="store_true")
    checkpoint_complete.add_argument("--failed", action="store_true")
    checkpoint_complete.add_argument("--run-id", action="append", default=[])

    checkpoints = subparsers.add_parser("checkpoints", help="列出项目检查点")
    common(checkpoints)

    rollback = subparsers.add_parser("rollback", help="仅回退本轮 Agent 修改且未被后续改写的文件")
    common(rollback)
    rollback.add_argument("--checkpoint-id", required=True)

    approve = subparsers.add_parser("approve-plan", help="由终端用户对严格模式计划签发一次性授权")
    common(approve)
    approve.add_argument("--plan-id", required=True)
    approve.add_argument("--ttl-minutes", type=int, default=15)

    doc_search = subparsers.add_parser("amd-doc-search", help="查询本机配置的 AMD 文档 MCP 服务")
    doc_search.add_argument("query")
    doc_search.add_argument("--version", action="append")
    doc_search.add_argument("--family", action="append")
    doc_search.add_argument("--tool", action="append")
    doc_search.add_argument("--limit", type=int, default=5)
    doc_search.add_argument("--json", dest="json_output", action="store_true")

    vivado_diag = subparsers.add_parser("vivado-diagnose", help="调用只读 Vivado MCP 诊断操作")
    vivado_diag.add_argument("--operation", default="vivado_list_sessions")
    vivado_diag.add_argument("--session-id")
    vivado_diag.add_argument("--query")
    vivado_diag.add_argument("--json", dest="json_output", action="store_true")

    vivado_files = subparsers.add_parser("vivado-project-files", help="用 Vivado 只读查询 XPR 的源文件与约束顺序")
    common(vivado_files)
    vivado_files.add_argument("--xpr", required=True, help="项目根目录内的 XPR 路径")
    vivado_files.add_argument("--used-in", choices=("synthesis", "simulation", "implementation"), default="synthesis")

    mcp_server = subparsers.add_parser("mcp", help="启动本机 stdio MCP 服务")
    common(mcp_server)

    return parser


_HUMAN_LABELS = {
    "run": "执行", "deploy": "部署", "validate": "验证",
    "explicit-deploy-only": "仅显式部署", "skip-target": "跳过未选目标", "blocked": "被阻止",
    "pending": "待执行", "succeeded": "通过", "failed": "失败", "fail": "失败",
    "running": "运行中", "cache-hit": "缓存命中", "explicit-only": "仅显式执行",
    "not-selected": "未选择", "ready": "就绪", "ok": "通过", "needs-attention": "需要处理",
    "warning": "警告", "verified": "已核验", "missing": "缺失",
    "unrecorded": "未记录", "tampered-or-missing": "证据已损坏或缺失", "unknown": "未知",
}


def _human_label(value: Any) -> str:
    text = str(value)
    return _HUMAN_LABELS.get(text, text)


def _human(result: dict[str, Any], action: str) -> None:
    if action == "plan":
        print(f"Flow 计划：项目={result.get('project')} 目标={result.get('target') or '-'}（未启动命令）")
        for stage in result.get("stages", []):
            print(f"  阶段 {stage.get('stage')}：动作={_human_label(stage.get('action'))}，"
                  f"状态={_human_label(stage.get('status'))}，{stage.get('detail', '')}")
            if stage.get("command_argv"):
                print(f"    argv={stage['command_argv']}")
            if stage.get("side_effects"):
                print(f"    副作用={','.join(stage['side_effects'])}，需 --allow-side-effects")
    elif action == "status":
        print(f"Flow 状态：{_human_label(result.get('status'))} "
              f"（项目={result.get('project')}，目标={result.get('target') or '-'}）")
        print(f"最近运行={result.get('latest_run_id') or '-'}，累计记录={result.get('run_count', 0)}")
        for stage in result.get("stages", []):
            print(f"  {stage.get('stage')}：当前={_human_label(stage.get('action'))}，"
                  f"上次={_human_label(stage.get('last_status') or '-') }，"
                  f"run_id={stage.get('last_run_id') or '-'}，证据={_human_label(stage.get('last_evidence'))}")
    elif action == "resume":
        print(f"恢复建议：{_human_label(result.get('status'))} "
              f"（项目={result.get('project')}，目标={result.get('target') or '-'}）")
        next_action = result.get("next_action")
        if next_action:
            print(f"  阶段={next_action.get('stage') or '-'}：{next_action.get('reason') or ''}")
            if next_action.get("command"):
                print(f"  下一步：{next_action['command']}")
            for option in next_action.get("options", []):
                print(f"    可选部署阶段：{option}")
        else:
            print(f"  {result.get('detail', '没有待执行操作')}")
    elif action == "doctor":
        print(f"环境预检：{_human_label(result.get('status'))}（项目={result.get('project')}）"
              f" run_id={result.get('run_id')}")
        for name, item in result.get("toolchain_details", {}).items():
            print(f"  工具链 {name}：{_human_label(item.get('status'))} — {item.get('detail')}")
        for name, item in result.get("preflight_details", {}).items():
            print(f"  目标阶段 {name}：{_human_label(item.get('status'))} — "
                  f"{item.get('error') or item.get('detail') or item.get('result')}")
    elif action == "watch":
        print(f"运行 {result.get('run_id')}：阶段={result.get('stage') or '-'}，状态={_human_label(result.get('status'))}")
        execution = result.get("execution", {})
        if execution:
            print(f"  执行状态={execution.get('state') or '-'}，PID={execution.get('pid') or '-'}，"
                  f"stdout={execution.get('stdout_bytes', 0)} B，stderr={execution.get('stderr_bytes', 0)} B")
        for log in result.get("logs", []):
            print(f"--- {log.get('path')} ---")
            for line in log.get("tail", []):
                print(line)
    elif action == "history":
        print(f"运行记录：{result.get('count', 0)} 条")
        for run in result.get("runs", []):
            print(f"  {run.get('run_id')} {run.get('stage')} {_human_label(run.get('status'))} "
                  f"{run.get('elapsed_seconds') or '-'} s {run.get('error_code') or ''}")
    elif action == "inventory":
        print(f"项目 inventory 已生成：{result.get('path')}")
        print(f"  源文件={result.get('source_count', 0)}，测试台={result.get('test_count', 0)}")
    else:
        print(f"{action}：{_human_label(result.get('status'))} 目标={result.get('target') or '-'}")
        for stage in result.get("stages", []):
            label = "缓存命中" if stage.get("cache_hit") else _human_label(stage.get("status", "unknown"))
            print(f"  阶段 {stage.get('stage')}：{label}，运行={stage.get('run_id', '-')}")


def _progress(event: dict[str, Any]) -> None:
    kind = event.get("event")
    if kind == "stage_started":
        print(f"[FPGA-FLOW] 阶段 {event.get('stage')} 开始 run_id={event.get('run_id')}", file=sys.stderr, flush=True)
    elif kind == "stage_progress":
        print(f"[FPGA-FLOW] 阶段 {event.get('stage')} 运行 {event.get('elapsed_seconds')} s，"
              f"stdout={event.get('stdout_bytes', 0)} B，stderr={event.get('stderr_bytes', 0)} B",
              file=sys.stderr, flush=True)
    elif kind == "stage_finished":
        print(f"[FPGA-FLOW] 阶段 {event.get('stage')} {event.get('status')} "
              f"run_id={event.get('run_id')}", file=sys.stderr, flush=True)


_DETAIL_FIELDS = {"inputs": "input_count", "outputs": "output_count", "evidence": "evidence_count"}

def _compact_json_result(value: Any) -> Any:
    """压缩默认 JSON 阶段报告，完整哈希映射仍保留在 run.json。"""
    def compact_record(record: Any) -> Any:
        if not isinstance(record, dict):
            return record
        result = dict(record)
        for field, count_field in _DETAIL_FIELDS.items():
            details = result.pop(field, None)
            if isinstance(details, (dict, list, tuple)):
                result.setdefault(count_field, len(details))
            elif details is not None:
                result.setdefault(count_field, 1)
        run_id = result.get("run_id")
        if isinstance(run_id, str) and run_id:
            result.setdefault("record_path", f"runs/{run_id}/run.json")
        return result

    compact = compact_record(value)
    if not isinstance(compact, dict):
        return compact
    for field in ("stages", "runs"):
        records = compact.get(field)
        if isinstance(records, list):
            compact[field] = [compact_record(record) for record in records]
    return compact


def _state_dir(engine: FlowEngine) -> Path:
    return engine.profile.state_dir or (engine.profile.output_dir / "state")


def _task_summary(record: dict[str, Any]) -> dict[str, Any]:
    """Return compact task metadata; full source hashes remain in host state."""
    result = dict(record)
    source = result.get("source_identity")
    if isinstance(source, dict):
        result["source_identity"] = {key: source.get(key) for key in
            ("kind", "git_root", "git_commit", "snapshot_sha256", "file_count") if key in source}
    return result


def _require_unified_config(config_path: str | Path) -> Path:
    path = Path(config_path).expanduser().resolve(strict=True)
    if path.name.casefold() != "fpga-project.toml":
        raise ValueError("FPGAFlow 1.1 runtime config must be named fpga-project.toml; use migrate-config for legacy files")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"无法读取项目配置：{path}: {exc}") from exc
    if raw.get("schema_version") != 2 or not isinstance(raw.get("project"), dict):
        raise ValueError(f"FPGAFlow 1.1 执行只读取 schema_version=2 的 fpga-project.toml；请先运行 migrate-config --source {path}")
    return path


def _runtime_engine(args: argparse.Namespace) -> FlowEngine:
    project_arg = getattr(args, "project", None)
    config_arg = getattr(args, "config", None)
    if project_arg and config_arg:
        raise ValueError("--project 和 --config 不能同时指定")
    config_path = project_arg or config_arg or "fpga-project.toml"
    path = _require_unified_config(config_path)
    return FlowEngine.from_file(path, providers=builtin_providers(), progress_callback=_progress)


def _pre_engine_action(args: argparse.Namespace) -> int | None:
    action = args.action
    as_json = bool(getattr(args, "json_output", False))
    result: dict[str, Any] | None = None
    try:
        if action == "inspect":
            from .intake import inspect_project, project_manifest_template
            from .ross_bridge import default_local_config
            result = inspect_project(args.source)
            if args.make_manifest:
                result["manifest_proposal"] = project_manifest_template(result, args.project_id)
            if args.report:
                report_path = Path(args.report).expanduser().resolve()
            else:
                report_path = default_local_config().parent / "intakes" / f"{result['intake_id']}.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            result["report_path"] = str(report_path)
        elif action in {"manifest-preview", "manifest-apply"}:
            from .intake import apply_manifest_write, preview_manifest_write
            root = Path(args.project_root).expanduser().resolve(strict=True)
            content = Path(args.manifest).expanduser().read_text(encoding="utf-8")
            preview = preview_manifest_write(root, content, args.expected_sha256)
            if action == "manifest-apply":
                from .ross_bridge import default_local_config
                result = apply_manifest_write(root, content, default_local_config().parent,
                                              args.expected_sha256)
            else:
                result = preview
        elif action == "migrate-config":
            from .config_migration import apply_legacy_config_migration, convert_legacy_config
            from .ross_bridge import default_local_config
            if args.apply:
                result = apply_legacy_config_migration(args.source, default_local_config().parent, args.output)
            else:
                result = convert_legacy_config(args.source, args.output)
        elif action in {"amd-doc-search", "vivado-diagnose"}:
            from .ross_bridge import diagnose_vivado_read_only, search_amd_documentation
            if action == "amd-doc-search":
                result = asyncio.run(search_amd_documentation(args.query, version=args.version,
                    family=args.family, tool=args.tool, limit=args.limit))
            else:
                result = asyncio.run(diagnose_vivado_read_only(args.operation,
                    session_id=args.session_id, query=args.query))
        elif action == "mcp":
            from .mcp_server import run_stdio_server
            path = _require_unified_config(getattr(args, "project", None) or
                                           getattr(args, "config", None) or "fpga-project.toml")
            run_stdio_server(path)
            return 0
        elif action in {"fast-plan", "fast-run", "release-plan", "release-run", "task-start", "task-update", "handoff",
                        "checkpoint-begin", "checkpoint-complete", "checkpoints", "rollback", "approve-plan",
                        "vivado-project-files"}:
            engine = _runtime_engine(args)
            state_dir = _state_dir(engine)
            if action == "vivado-project-files":
                from .vivado_inventory import inspect_vivado_project
                result = inspect_vivado_project(engine, args.xpr, used_in=args.used_in)
            elif action == "fast-plan":
                from .iteration import plan_iteration
                result = plan_iteration(engine, changed_paths=args.changed or None,
                    base_revision=args.base_revision, additional_stages=args.stage,
                    additional_suites=args.suite, rationale=args.rationale, task_id=args.task_id)
            elif action == "fast-run":
                from .iteration import execute_iteration_plan
                result = execute_iteration_plan(engine, args.plan_id, approval_id=args.approval_id,
                                                allow_side_effects=args.allow_side_effects)
            elif action == "release-plan":
                from .release_v1 import plan_release
                result = plan_release(engine, args.version, target=args.target,
                                      include_optional=args.include_optional, task_id=args.task_id)
            elif action == "release-run":
                from .release_v1 import execute_release_plan
                result = execute_release_plan(engine, args.plan_id, approval_id=args.approval_id,
                                              allow_side_effects=args.allow_side_effects)
            elif action == "task-start":
                from .provenance import source_identity
                from .task_journal import TaskJournal
                record = TaskJournal(state_dir).create(args.goal, engine.profile.root,
                    project_id=engine.profile.project_id, mode=args.mode,
                    source_identity=source_identity(engine.profile), owner_agent=args.owner_agent)
                result = _task_summary(record)
            elif action == "task-update":
                from .task_journal import TaskJournal
                updates: dict[str, Any] = {}
                for name in ("status", "next_action", "delivery_id"):
                    value = getattr(args, name)
                    if value is not None:
                        updates[name] = value
                for name, value in (("decisions", args.decision), ("acceptance", args.acceptance),
                                    ("unverified", args.unverified), ("run_ids", args.run_id),
                                    ("checkpoints", args.checkpoint_id)):
                    if value:
                        updates[name] = value
                result = TaskJournal(state_dir).update(args.task_id, updates)
            elif action == "handoff":
                from .task_journal import TaskJournal
                result = TaskJournal(state_dir).export_handoff(args.task_id, format=args.format)
            elif action == "checkpoint-begin":
                from .checkpoints import begin_checkpoint
                checkpoint_id = args.checkpoint_id or uuid.uuid4().hex
                result = begin_checkpoint(engine.profile.root, state_dir, checkpoint_id,
                    args.paths, label=args.label, task_id=args.task_id)
            elif action == "checkpoint-complete":
                from .checkpoints import complete_checkpoint
                if args.passed and args.failed:
                    raise ValueError("--passed 与 --failed 不能同时使用")
                passed = True if args.passed else False if args.failed else None
                result = complete_checkpoint(state_dir, engine.profile.root, args.checkpoint_id,
                                             passed=passed, run_ids=args.run_id)
            elif action == "checkpoints":
                from .checkpoints import list_checkpoints
                result = {"checkpoints": list_checkpoints(state_dir, engine.profile.root)}
            elif action == "rollback":
                from .checkpoints import rollback_checkpoint
                result = rollback_checkpoint(state_dir, engine.profile.root, args.checkpoint_id)
            elif action == "approve-plan":
                if not sys.stdin.isatty():
                    raise ValueError("计划授权必须在交互式终端中签发")
                from .approvals import issue_plan_approval
                expected = f"AUTHORIZE {args.plan_id}"
                typed = input(f"确认授权此计划，请输入 {expected}: ")
                result = issue_plan_approval(state_dir, args.plan_id, typed,
                                             ttl_minutes=args.ttl_minutes)
        else:
            return None
    except (OSError, ValueError, ImportError, RuntimeError) as exc:
        failure = {"status": "failed", "error_code": getattr(exc, "code", type(exc).__name__),
                   "error": str(exc)}
        if as_json:
            print(json.dumps(failure, ensure_ascii=False, sort_keys=True))
        else:
            print(f"[{failure['error_code']}] {failure['error']}", file=sys.stderr)
        return 1
    if result is None:
        return None
    if as_json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 1 if result.get("status") in {
        "failed", "error", "needs-mapping", "needs-agent-plan", "needs-fast-gate",
        "needs-change-scope", "needs-release-configuration", "blocked", "conflict",
    } else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.reuse_installed and (not args.workspace or args.action not in {"plan", "run"}):
        parser.error("--reuse-installed requires a workspace plan or run")
    if args.action in {"ip", "knowledge", "skill"}:
        import zipfile
        import xml.etree.ElementTree as ET
        from .ip_lifecycle import execute
        from .locking import RunLockError
        try:
            result = execute(args)
        except (OSError, ValueError, FlowError, KeyError, TypeError, RunLockError, zipfile.BadZipFile, ET.ParseError) as exc:
            print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if isinstance(result, dict) and result.get("status") in ("blocked", "failed") else 0
    workspace_path = getattr(args, "workspace", None)
    as_json = bool(getattr(args, "json_output", False))
    if workspace_path:
        if args.config or args.project:
            parser.error("--workspace 不能与 --config 或 --project 同时使用")
        if args.action not in {"plan", "status", "history", "run"}:
            parser.error("--workspace 只支持 plan/status/history/run")
        try:
            from .workspace_dag import WorkspaceDAG
            workspace = WorkspaceDAG.from_file(workspace_path)
            if args.action == "plan":
                result = workspace.plan(pinned=args.reuse_installed)
            elif args.action == "status":
                result = workspace.status()
            elif args.action == "history":
                result = workspace.history(limit=args.limit)
            else:
                result = workspace.run(force=args.force, pinned=args.reuse_installed, include_optional=args.include_optional,
                                      allow_side_effects=args.allow_side_effects,
                                      allow_destructive=args.allow_destructive, wait_lock=args.wait_lock)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
            return 1 if result.get("status") == "failed" else 0
        except (OSError, ValueError) as exc:
            failure = {"status": "failed", "error_code": getattr(exc, "code", type(exc).__name__),
                       "error": str(exc)}
            print(json.dumps(failure, ensure_ascii=False, sort_keys=True))
            return 1
    pre_engine_result = _pre_engine_action(args)
    if pre_engine_result is not None:
        return pre_engine_result
    if args.action == "run":
        parser.error("run 需要 --workspace <fpga-workspace.toml>")
    if args.config and args.project:
        parser.error("--config 和 --project 不能同时指定")
    config_path = args.project or args.config
    if config_path is None:
        config_path = "fpga-project.toml"
    # Progress is written to stderr, so JSON stdout remains parseable while long runs stay visible.
    progress = _progress
    try:
        config_path = _require_unified_config(config_path)
        engine = FlowEngine.from_file(config_path, providers=builtin_providers(), progress_callback=progress)
        strict_mode = (engine.profile.iteration_policy.get("strict_mode") is True
                       or engine.profile.release_policy.get("strict_mode") is True)
        if args.action == "release":
            raise ValueError("FPGAFlow 1.1 稳定点发布必须先运行 release-plan，再运行 release-run")
        if strict_mode and args.action in {"build", "validate", "deploy"}:
            raise ValueError("严格模式要求通过 fast-plan/fast-run 或 release-plan/release-run 操作")
        if args.action == "inventory":
            result = engine.write_project_inventory(wait_lock=args.wait_lock)
        elif args.action == "migrate-hardware":
            from .migration import migrate_hardware
            result = dict(migrate_hardware(engine, Path(args.legacy_run), Path(args.proof)))
        elif args.action == "doctor":
            result = engine.doctor(target=args.target, stage=args.stage, suite=args.suite,
                                   wait_lock=args.wait_lock)
        elif args.action == "plan":
            result = engine.plan(target=args.target, stage=args.stage, suite=args.suite)
        elif args.action == "status":
            result = engine.status(target=args.target, stage=args.stage, suite=args.suite)
        elif args.action == "resume":
            result = engine.resume(target=args.target, stage=args.stage, suite=args.suite)
        elif args.action == "build":
            result = engine.build(args.stage, with_deps=args.with_deps, force=args.force,
                                  target=args.target, allow_side_effects=args.allow_side_effects,
                                  wait_lock=args.wait_lock)
        elif args.action == "validate":
            result = engine.validate(args.suite, force=args.force, target=args.target,
                                     allow_side_effects=args.allow_side_effects,
                                     wait_lock=args.wait_lock)
        elif args.action == "deploy":
            result = engine.deploy(args.target, stage_name=args.stage,
                                   allow_destructive=args.allow_destructive,
                                   allow_side_effects=args.allow_side_effects,
                                   wait_lock=args.wait_lock)
        elif args.action == "release":
            result = engine.release(target=args.target, deploy=args.deploy,
                                    deploy_stage=args.deploy_stage, stage_name=args.stage,
                                    allow_destructive=args.allow_destructive,
                                    allow_side_effects=args.allow_side_effects,
                                    force=args.force, wait_lock=args.wait_lock)
        elif args.action == "history":
            result = engine.history(limit=args.limit, before_run_id=args.before, stage=args.stage)
        elif args.action == "watch":
            if not args.follow:
                result = engine.watch(args.run_id, tail_lines=args.tail_lines)
            else:
                if args.poll_seconds <= 0:
                    parser.error("--poll-seconds 必须大于 0")
                previous = None
                previous_logs: dict[str, list[str]] = {}
                previous_progress = None
                while True:
                    result = engine.watch(args.run_id, tail_lines=args.tail_lines)
                    serialized = json.dumps(result, ensure_ascii=False, sort_keys=True)
                    if serialized != previous:
                        if as_json:
                            payload = result if getattr(args, "details", False) else _compact_json_result(result)
                            print(json.dumps(payload, ensure_ascii=False, sort_keys=True), flush=True)
                        else:
                            execution = result.get("execution", {})
                            progress = (result.get("status"), execution.get("stdout_bytes"),
                                        execution.get("stderr_bytes"), execution.get("last_activity_at_utc"))
                            if progress != previous_progress:
                                print(f"运行 {args.run_id}：阶段={result.get('stage') or '-'}，"
                                      f"状态={result.get('status')}，stdout={execution.get('stdout_bytes', 0)} B，"
                                      f"stderr={execution.get('stderr_bytes', 0)} B", flush=True)
                                previous_progress = progress
                            for log in result.get("logs", []):
                                path = log.get("path", "")
                                current = list(log.get("tail", []))
                                old = previous_logs.get(path, [])
                                overlap = 0
                                for size in range(min(len(old), len(current)), 0, -1):
                                    if old[-size:] == current[:size]:
                                        overlap = size
                                        break
                                for line in current[overlap:]:
                                    print(line, flush=True)
                                previous_logs[path] = current
                        previous = serialized
                    if result.get("status") not in {"running", "draining"}:
                        if not as_json:
                            _human(result, "watch")
                        break
                    time.sleep(args.poll_seconds)
        else:
            parser.error(f"不支持的子命令 {args.action!r}")
            return 2
        if as_json:
            if not (args.action == "watch" and args.follow):
                payload = result if getattr(args, "details", False) else _compact_json_result(result)
                print(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))
        elif args.action != "watch" or not args.follow:
            _human(result, args.action)
        return 1 if result.get("status") == "failed" else 0
    except (FlowError, ProfileError, ManifestError, FingerprintError, OSError, ValueError) as exc:
        failure = {"status": "failed", "error_code": getattr(exc, "code", type(exc).__name__),
                   "error": str(exc)}
        if as_json:
            # JSON 模式只在 stdout 写一个可解析的结果对象；退出码仍表示失败。
            print(json.dumps(failure, ensure_ascii=False, sort_keys=True))
        else:
            print(f"[{failure['error_code']}] {failure['error']}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
