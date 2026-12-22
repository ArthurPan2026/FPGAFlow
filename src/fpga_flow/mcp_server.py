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
    def physical_query(index_id: str | None = None, view: str = "summary", prefix: str = "", depth: int = 2,
                       limit: int = 12, other_id: str | None = None, sort: str = "bram",
                       stage: str = "hardware", run_id: str | None = None, rtl_source: str | None = None,
                       line: int | None = None) -> str:
        """List cached indexes with view=list, or read summary, hierarchy, leaves, cells, memory, regions, fanout, paths, risk, compare, trace, capacity or closure."""
        from .physical_query import query
        return _json(query(_load_engine(project_config), index_id, view, prefix=prefix,
                           depth=depth, limit=limit, other_id=other_id, sort=sort,
                           stage=stage, run_id=run_id, rtl_source=rtl_source, line=line))

    @server.tool()
    def simulation_plan(suite: str, backend: str = "auto", seeds: list[int] | None = None,
                        memory_mib: int = 4096) -> str:
        """Check compatibility, cache hits and predicted costs without executing HDL."""
        from .simulation import simulate
        return _json(simulate(_load_engine(project_config), "plan", suite=suite, backend=backend,
                              seeds=seeds, memory=memory_mib))

    @server.tool()
    def simulation_history(suite: str | None = None, limit: int = 20) -> str:
        """List measurements, comparisons and replay IDs. Does not run a simulator."""
        from .simulation import simulate
        return _json(simulate(_load_engine(project_config), "history", suite=suite, limit=limit))

    @server.tool()
    def simulation_providers() -> str:
        """Discover simulator executables on PATH without starting them."""
        from .simulation import simulate
        return _json(simulate(_load_engine(project_config), "providers"))

    @server.tool()
    def staged_plan(campaign: str, variant: str, start: str = "synth", stop: str = "report",
                    place: str = "Default", route: str = "Default", report_paths: int = 10,
                    max_implementations: int = 0, budget_seconds: int = 600,
                    session: str = "separate", split_after: list[str] | None = None,
                    placed_sha256: str | None = None, audit_reopen: bool = False) -> str:
        """Review proof and checkpoint dependencies without invoking Vivado."""
        from .staged import staged
        return _json(staged(_load_engine(project_config), campaign, variant, start=start, stop=stop,
                            place=place, route=route, report_paths=report_paths,
                            max_implementations=max_implementations, budget_seconds=budget_seconds,
                            session=session, split_after=split_after, placed_sha256=placed_sha256,
                            audit_reopen=audit_reopen))

    @server.tool()
    def transform_review(manifest: str = "transforms.json", name: str | None = None,
                         mode: str = "plan", seconds: int = 60) -> str:
        """Preview a local transformation or read verified outcomes."""
        from .transform import transform
        if mode not in ("plan", "show"):
            raise ValueError("Read-only transformation review")
        return _json(transform(_load_engine(project_config), mode, manifest=manifest, name=name, seconds=seconds))

    @server.tool()
    def design_transfer(manifest: str = "transfer.json", mode: str = "recommend") -> str:
        """Compare historical designs without executing new experiments."""
        from .transfer import transfer
        return _json(transfer(_load_engine(project_config), manifest, mode=mode))

    @server.tool()
    def optimization_plan(manifest: str = "optimization.json", max_implementations: int = 0,
                          budget_seconds: int = 600) -> str:
        """Persist a reviewable local optimization plan. Does not launch tools."""
        from .optimization import optimize
        return _json(optimize(_load_engine(project_config), manifest=manifest, max_implementations=max_implementations,
                              budget_seconds=budget_seconds, persist=True))

    @server.tool()
    def optimization_evidence(plan_id: str, verify_only: bool = False) -> str:
        """Verify the local delivery and optionally include its optimization decision."""
        from .optimization import optimize
        return _json(optimize(_load_engine(project_config), "verify" if verify_only else "show", plan_id=plan_id))

    @server.tool()
    def source_unit(sources: list[str], check: str | None = None) -> str:
        """Verify ordered, self-contained RTL projection without writing files."""
        from .source_unit import inspect
        return _json(inspect(_load_engine(project_config).profile.root,sources,check))

    @server.tool()
    def candidate_review(name: str | None = None, manifest: str = "candidates.json") -> str:
        """Read candidate evidence without promoting or editing a design."""
        from .candidate import review
        from .fingerprint import request_snapshot
        with request_snapshot():
            return _json(review(_load_engine(project_config), manifest, name))

    @server.tool()
    def next_experiment(manifest: str = "optimization.json") -> str:
        """Inspect common scenarios and candidate sensitivity, never launch tools."""
        from .optimization import recommend
        from .fingerprint import request_snapshot
        with request_snapshot():
            return _json(recommend(_load_engine(project_config),manifest))

    @server.tool()
    def design_review(kind: str, inputs: dict[str, Any]) -> str:
        """Offline width, stream, search replay, budget, memory collision or packing review."""
        from .design_review import review
        return _json(review(kind,inputs))

    @server.tool()
    def device_state_review(before: dict[str, Any], proposed: dict[str, Any], allowed: list[str],
                            restored: dict[str, Any] | None = None) -> str:
        """Review caller-supplied snapshots only. Never operates a device."""
        from .workspace_review import state_review
        return _json(state_review(before,proposed,allowed,restored))

    @server.tool()
    def capability_draft(stages: list[str]) -> str:
        """Inspect commands for review. Does not grant approval or write a configuration."""
        from .decision import capability_draft as draft
        return _json(draft(_load_engine(project_config),stages))

    @server.tool()
    def study_plan(campaign: str, intent: str = "verify", steps: int = 1,
                   patience: int = 0, min_trials: int = 4) -> str:
        """Pin study or proof inputs for review and a one-time approval."""
        from .authority import study_plan as plan_study
        return _json(plan_study(_load_engine(project_config),campaign,intent,steps,patience,min_trials))

    @server.tool()
    def timing_recheck(run_id: str, scenarios: list[str] | None = None, min_setup: float = 0.0,
                       min_hold: float = 0.0, min_pulse: float = 0.0, digits: int = 3) -> str:
        """Re-evaluate available raw reports only, preserving every requested scenario."""
        from .timing_recheck import recheck
        return _json(recheck(_load_engine(project_config), run_id, scenarios, min_setup=min_setup,
                             min_hold=min_hold, min_pulse=min_pulse, digits=digits))

    @server.tool()
    def implementation_history(stage: str, target: str | None = None, limit: int = 20,
                               max_attempts: int = 1) -> str:
        """Read the local implementation ledger without importing or scheduling builds."""
        from .impl_history import history
        return _json(history(_load_engine(project_config), stage, target, limit, max_attempts=max_attempts))

    @server.tool()
    def study_report(campaign: str, patience: int = 0, min_trials: int = 4) -> str:
        """Read a project's standalone OOC campaign and its Pareto candidates. Never run trials."""
        from .study_review import study
        return _json(study(_load_engine(project_config), campaign, patience=patience, min_trials=min_trials))

    @server.tool()
    def change_impact(stage: str, run_id: str | None = None, target: str | None = None,
                      changed_paths: list[str] | None = None, timing: bool = False,
                      checks: bool = False) -> str:
        """Compare stage inputs and trace possible consumers. Does not run builds or authorize reuse."""
        from .impact import analyze_impact
        return _json(analyze_impact(_load_engine(project_config), stage, run_id=run_id,
                                    target=target, changed_paths=changed_paths or (), timing=timing, checks=checks))

    @server.tool()
    def build_advice(stage: str, target: str | None = None, limit: int = 100,
                     inspect_logs: bool = False) -> str:
        """Read cache decisions, failures and measured costs without executing jobs."""
        from .advisor import advise
        return _json(advise(_load_engine(project_config), stage, target=target,
                            limit=limit, inspect_logs=inspect_logs))

    @server.tool()
    def timing_review(run_id: str) -> str:
        """Review registered Vivado summaries, including pulse violations. No signoff."""
        from .advisor import review_timing
        return _json(review_timing(_load_engine(project_config), run_id))

    @server.tool()
    def suggest_experiment(campaign: dict[str, Any]) -> str:
        """Propose at most one untried candidate. Never execute a tool or modify a project."""
        from .exploration import suggest
        return _json(suggest(campaign))

    @server.tool()
    def doctor(stage: str | None = None, suite: str | None = None) -> str:
        """Probe configured toolchains and project preflight for the selected scope."""
        return _json(_load_engine(project_config).doctor(stage=stage, suite=suite))

    @server.tool()
    def validate_bounded(suite: str, budget_id: str, budget_seconds: int = 300) -> str:
        """Run a reviewed validation suite under a shared budget without deployment."""
        return _json(_load_engine(project_config).validate(suite, budget_id=budget_id,
                                                          budget_seconds=budget_seconds))

    @server.tool()
    def plan(mode: str = "fast", version: str | None = None, target: str | None = None,
             changed_paths: list[str] | None = None, base_revision: str | None = None,
             additional_stages: list[str] | None = None, additional_suites: list[str] | None = None,
             include_optional: bool = False, rationale: str | None = None,
             task_id: str | None = None, goal: str | None = None,
             limits: dict[str, Any] | None = None) -> str:
        """Plan fast or release work. Optional fast goal and limits bind actions and budgets to the plan."""
        engine = _load_engine(project_config)
        if mode == "fast":
            from .iteration import plan_iteration
            result = plan_iteration(engine, changed_paths=changed_paths, base_revision=base_revision,
                                    additional_stages=additional_stages or (),
                                    additional_suites=additional_suites or (),
                                    rationale=rationale, task_id=task_id, goal=goal, limits=limits)
        elif mode == "release":
            if goal or limits:
                raise ValueError("Bounded goals are available for fast plans only")
            if not version:
                raise ValueError("Release planning requires version")
            from .release_v1 import plan_release
            result = plan_release(engine, version, target=target, include_optional=include_optional,
                                  task_id=task_id)
        else:
            raise ValueError("mode must be fast or release")
        return _json(result)

    @server.tool()
    def plan_status(plan_id: str) -> str:
        """Read bounded plan status and remaining budget without starting any commands."""
        from .decision_run import inspect
        return _json(inspect(_load_engine(project_config), plan_id))

    @server.tool()
    def execute_plan(plan_id: str, mode: str = "fast", approval_id: str | None = None,
                     allow_side_effects: bool = False) -> str:
        """Revalidate a fast, optimization or release plan and execute its declared stages."""
        engine = _load_engine(project_config)
        if mode == "study":
            from .authority import execute_study
            result = execute_study(engine,plan_id,approval_id)
        elif mode == "optimization":
            from .optimization import optimize
            result = optimize(engine, "run", plan_id=plan_id, approval_id=approval_id)
        elif mode == "fast":
            from .iteration import PlanBlocked, execute_iteration_plan
            try:
                result = execute_iteration_plan(engine, plan_id, approval_id=approval_id,
                                                allow_side_effects=allow_side_effects)
            except PlanBlocked as exc:
                result = {"status": "blocked", "plan_id": plan_id, "blockers": exc.blockers,
                          "commands_launched": False}
        elif mode == "release":
            from .release_v1 import execute_release_plan
            result = execute_release_plan(engine, plan_id, approval_id=approval_id,
                                          allow_side_effects=allow_side_effects)
        else:
            raise ValueError("mode must be fast, study, optimization or release")
        return _json(result)

    @server.tool()
    def vivado_project_files(xpr_path: str, used_in: str = "synthesis") -> str:
        """Open a project-local XPR read-only and return Vivado's ordered source/constraint lists."""
        from .vivado_inventory import inspect_vivado_project
        return _json(inspect_vivado_project(_load_engine(project_config), xpr_path, used_in=used_in))

    @server.tool()
    def project_brief(changed_paths: list[str] | None = None, limit: int = 5,
                      plan_id: str | None = None) -> str:
        """Bounded history, implementation ceiling, optional change preview and attempt state."""
        from .experiment_budget import brief
        return _json(brief(_load_engine(project_config),changed_paths,limit,plan_id))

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
