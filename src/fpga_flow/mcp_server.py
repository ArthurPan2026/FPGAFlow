"""stdio MCP interface for external agents; every tool delegates to FPGAFlow services."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import ProfileError
from .engine import FlowEngine
from .providers.amd import builtin_providers


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, default=str)


def _state_dir(engine: FlowEngine) -> Path:
    return engine.profile.state_dir or (engine.profile.output_dir / "state")


def _task_summary(record: dict[str, Any]) -> dict[str, Any]:
    result = dict(record)
    source = result.get("source_identity")
    if isinstance(source, dict):
        result["source_identity"] = {key: source.get(key) for key in
            ("kind", "git_root", "git_commit", "snapshot_sha256", "file_count") if key in source}
    return result


def _load_engine(config_path: Path) -> FlowEngine:
    if not config_path.is_file():
        raise FileNotFoundError(f"Project config does not exist: {config_path}")
    engine = FlowEngine.from_file(config_path, providers=builtin_providers())
    if engine.profile.project_manifest_schema_version != 2:
        raise ProfileError("FPGAFlow MCP only executes schema_version=2 fpga-project.toml")
    return engine


def create_server(config_path: str | Path):
    """Create the generic MCP server bound to one reviewed project file."""
    try:
        from mcp.server import MCPServer
    except ImportError as exc:
        raise RuntimeError("Install FPGAFlow with the [mcp] extra to start the MCP server") from exc
    project_config = Path(config_path).expanduser().resolve(strict=True)
    if project_config.name.casefold() != "fpga-project.toml":
        raise ValueError("The MCP project binding must point to fpga-project.toml")
    _load_engine(project_config)
    server = MCPServer(
        "FPGAFlow",
        instructions=("FPGAFlow coordinates FPGA project intake, plans, checks, checkpoints, releases and handoffs. "
                      "Start with inspect_project/doctor, review a plan before execution, and use fast mode by default. "
                      "No tool accepts arbitrary Tcl. Burn, remote push and external publication are separate actions."),
    )

    @server.tool()
    def ip_design_review() -> str:
        """Review declared IP contracts. Does not inspect hardware or prove RTL."""
        from .ip_lifecycle import design
        return _json(design(project_config))

    @server.tool()
    def ip_acceptance_status() -> str:
        """Check recorded IP evidence without launching new tests."""
        from .ip_lifecycle import acceptance
        return _json(acceptance(_load_engine(project_config), "status"))

    @server.tool()
    def ip_docs_review() -> str:
        """Check IP documentation and list manual review items without rendering or writing."""
        from .ip_docs import run_docs
        return _json(run_docs(project_config, "review"))

    @server.tool()
    def ip_delivery_plan() -> str:
        """Inspect the IP artifact selection policy without creating a release."""
        from .ip_delivery import delivery_plan
        return _json(delivery_plan(_load_engine(project_config).profile))

    @server.tool()
    def knowledge_search(term: str) -> str:
        """Search bundled engineering guidance."""
        from .knowledge import query
        return _json(query("search", term))

    @server.tool()
    def knowledge_recommend() -> str:
        """Suggest engineering patterns matching this project's IP features."""
        from .ip_lifecycle import design
        from .knowledge import query
        return _json(query("recommend", features=design(project_config)["features"]))

    @server.tool()
    def ip_catalog() -> str:
        """List pinned IP pairs and their supported parameters."""
        from .ip_manager import catalog
        return _json(catalog())

    @server.tool()
    def ip_validate() -> str:
        """Check installed IP and driver trees against this project's lock."""
        from .ip_manager import load_lock, validate
        entries = load_lock(project_config.parent)["packages"]
        if not entries:
            raise ValueError("No locked packages")
        return _json(validate(project_config.parent, entries))

    @server.tool()
    def inspect_project(source: str, include_manifest_proposal: bool = False,
                        project_id: str | None = None) -> str:
        """Read-only inspect a project directory or ZIP; never executes project scripts."""
        from .intake import inspect_project as inspect, project_manifest_template
        from .ross_bridge import default_local_config
        report = inspect(source)
        if include_manifest_proposal:
            report["manifest_proposal"] = project_manifest_template(report, project_id)
        report_path = default_local_config().parent / "intakes" / f"{report['intake_id']}.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report["report_path"] = str(report_path)
        report_path.write_text(_json(report) + "\n", encoding="utf-8")
        return _json(report)

    @server.tool()
    def preview_project_manifest(manifest_content: str) -> str:
        """Show the unified project-config diff without writing it."""
        from .intake import preview_manifest_write
        return _json(preview_manifest_write(project_config.parent, manifest_content))

    @server.tool()
    def apply_project_manifest(manifest_content: str, expected_current_sha256: str | None = None) -> str:
        """Apply a reviewed schema-v2 project config; stale previews are rejected."""
        from .intake import apply_manifest_write
        from .ross_bridge import default_local_config
        result = apply_manifest_write(project_config.parent, manifest_content,
                                      default_local_config().parent, expected_current_sha256)
        return _json(result)

    @server.tool()
    def doctor(stage: str | None = None, suite: str | None = None) -> str:
        """Probe configured toolchains and project preflight for the selected scope."""
        return _json(_load_engine(project_config).doctor(stage=stage, suite=suite))

    @server.tool()
    def plan(mode: str = "fast", version: str | None = None, target: str | None = None,
             changed_paths: list[str] | None = None, base_revision: str | None = None,
             additional_stages: list[str] | None = None, additional_suites: list[str] | None = None,
             include_optional: bool = False, rationale: str | None = None,
             task_id: str | None = None) -> str:
        """Create a fast-iteration plan or a stable release plan; executes no commands."""
        engine = _load_engine(project_config)
        if mode == "fast":
            from .iteration import plan_iteration
            result = plan_iteration(engine, changed_paths=changed_paths, base_revision=base_revision,
                                    additional_stages=additional_stages or (),
                                    additional_suites=additional_suites or (),
                                    rationale=rationale, task_id=task_id)
        elif mode == "release":
            if not version:
                raise ValueError("Release planning requires version")
            from .release_v1 import plan_release
            result = plan_release(engine, version, target=target, include_optional=include_optional,
                                  task_id=task_id)
        else:
            raise ValueError("mode must be fast or release")
        return _json(result)

    @server.tool()
    def execute_plan(plan_id: str, mode: str = "fast", approval_id: str | None = None,
                     allow_side_effects: bool = False) -> str:
        """Revalidate a previously reviewed plan and execute its declared stages."""
        engine = _load_engine(project_config)
        if mode == "fast":
            from .iteration import execute_iteration_plan
            result = execute_iteration_plan(engine, plan_id, approval_id=approval_id,
                                            allow_side_effects=allow_side_effects)
        elif mode == "release":
            from .release_v1 import execute_release_plan
            result = execute_release_plan(engine, plan_id, approval_id=approval_id,
                                          allow_side_effects=allow_side_effects)
        else:
            raise ValueError("mode must be fast or release")
        return _json(result)

    @server.tool()
    def vivado_project_files(xpr_path: str, used_in: str = "synthesis") -> str:
        """Open a project-local XPR read-only and return Vivado's ordered source/constraint lists."""
        from .vivado_inventory import inspect_vivado_project
        return _json(inspect_vivado_project(_load_engine(project_config), xpr_path, used_in=used_in))

    @server.tool()
    def project_status(target: str | None = None) -> str:
        """Read the latest project state and stage cache status."""
        return _json(_load_engine(project_config).status(target=target))

    @server.tool()
    def run_history(limit: int = 20, before_run_id: str | None = None,
                    stage: str | None = None) -> str:
        """Query immutable build, validation and diagnostic run records."""
        return _json(_load_engine(project_config).history(limit=limit, before_run_id=before_run_id, stage=stage))

    @server.tool()
    def begin_checkpoint(checkpoint_id: str, paths: list[str], label: str,
                         task_id: str | None = None) -> str:
        """Snapshot only declared in-project files before one agent iteration."""
        from .checkpoints import begin_checkpoint as begin
        engine = _load_engine(project_config)
        return _json(begin(engine.profile.root, _state_dir(engine), checkpoint_id, paths,
                           label=label, task_id=task_id))

    @server.tool()
    def complete_checkpoint(checkpoint_id: str, passed: bool | None = None,
                             run_ids: list[str] | None = None) -> str:
        """Record after-edit hashes and the functional gate result."""
        from .checkpoints import complete_checkpoint as complete
        engine = _load_engine(project_config)
        return _json(complete(_state_dir(engine), engine.profile.root, checkpoint_id,
                              passed=passed, run_ids=run_ids or ()))

    @server.tool()
    def list_checkpoints() -> str:
        """List this project's iteration checkpoints."""
        from .checkpoints import list_checkpoints as list_records
        engine = _load_engine(project_config)
        return _json({"checkpoints": list_records(_state_dir(engine), engine.profile.root)})

    @server.tool()
    def rollback_checkpoint(checkpoint_id: str) -> str:
        """Restore pre-iteration contents where no later user edit conflicts."""
        from .checkpoints import rollback_checkpoint as rollback
        engine = _load_engine(project_config)
        return _json(rollback(_state_dir(engine), engine.profile.root, checkpoint_id))

    @server.tool()
    def start_task(goal: str, mode: str = "fast", owner_agent: str | None = None) -> str:
        """Create an external task journal for decisions, runs and handoff context."""
        from .provenance import source_identity
        from .task_journal import TaskJournal
        engine = _load_engine(project_config)
        record = TaskJournal(_state_dir(engine)).create(goal, engine.profile.root,
            project_id=engine.profile.project_id, mode=mode,
            source_identity=source_identity(engine.profile), owner_agent=owner_agent)
        return _json(_task_summary(record))

    @server.tool()
    def update_task(task_id: str, status: str | None = None, next_action: str | None = None,
                    decision: str | None = None, acceptance: list[str] | None = None,
                    unverified: list[str] | None = None, run_ids: list[str] | None = None,
                    checkpoint_ids: list[str] | None = None, delivery_id: str | None = None) -> str:
        """Append task decisions and update resumable status."""
        from .task_journal import TaskJournal
        engine = _load_engine(project_config)
        updates: dict[str, Any] = {}
        for name, value in (("status", status), ("next_action", next_action), ("delivery_id", delivery_id)):
            if value is not None:
                updates[name] = value
        for name, value in (("decisions", decision), ("acceptance", acceptance), ("unverified", unverified),
                            ("run_ids", run_ids), ("checkpoints", checkpoint_ids)):
            if value is not None:
                updates[name] = value
        return _json(TaskJournal(_state_dir(engine)).update(task_id, updates))

    @server.tool()
    def export_handoff(task_id: str, format: str = "both") -> str:
        """Export portable Markdown and JSON task summaries."""
        from .task_journal import TaskJournal
        engine = _load_engine(project_config)
        return _json(TaskJournal(_state_dir(engine)).export_handoff(task_id, format=format))

    @server.tool()
    async def amd_doc_search(query: str, version: list[str] | None = None,
                             family: list[str] | None = None, tool: list[str] | None = None,
                             limit: int = 5) -> str:
        """Query the configured AMD documentation search provider."""
        from .ross_bridge import search_amd_documentation
        return _json(await search_amd_documentation(query, version=version, family=family,
                                                    tool=tool, limit=limit))

    @server.tool()
    async def vivado_diagnostic(operation: str = "vivado_list_sessions",
                               session_id: str | None = None, query: str | None = None) -> str:
        """Call a read-only Vivado diagnostic allowlist; arbitrary Tcl is not exposed."""
        from .ross_bridge import diagnose_vivado_read_only
        return _json(await diagnose_vivado_read_only(operation, session_id=session_id, query=query))

    return server


def run_stdio_server(config_path: str | Path) -> None:
    server = create_server(config_path)
    server.run(transport="stdio")
