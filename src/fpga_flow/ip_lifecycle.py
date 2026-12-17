"""AI-facing IP producer commands. These views never execute project commands."""
from pathlib import Path
import tomllib

from .engine import FlowEngine
from .ip_delivery import delivery_plan, evidence
from .ip_gates import configured, metrics
from .ip_review import review
from .knowledge import query, skill
from .release_v1 import plan_release


def design(config):
    config = Path(config)
    return review(config.parent, tomllib.loads(config.read_text(encoding="utf-8")))


def acceptance(engine, action):
    profile = engine.profile
    if not configured(profile):
        return {"status": "blocked", "reason": "IP contracts not configured", "commands_launched": False}
    plan = plan_release(engine, profile.project_descriptor.project_version, preview=True)
    if plan["status"] != "ready":
        return {**plan, "status": "blocked"}
    result = {"status": "planned", "scope": "declared_requirements", "commands_launched": False,
              "requirements": plan["ip_acceptance"], "gates": metrics(profile),
              "delivery": plan["delivery_plan"], "stages": [s["stage"] for s in plan["stages"]]}
    if action == "plan":
        return result
    records, failures, memo = {}, {}, {}
    manifest = engine.store.load()
    for name in result["stages"]:
        latest = engine.store.stage_record(manifest, name)
        if not latest or latest.get("status") != "succeeded":
            failures[name] = latest.get("status") if latest else "not_run"
            continue
        ok, reason, record = engine._cache_state(name, manifest, memo, target=plan["target"])
        if not ok or not record or record["run_id"] != latest["run_id"]:
            failures[name] = reason if not ok else "latest_run_stale"
            continue
        records[name] = record
    if not failures:
        try:
            proof = evidence(engine, records, design(profile.config_path))
            result.update(status="pass", evidence=proof["stages"], requirements=proof["requirements"],
                          metrics=proof["metrics"])
        except (ValueError, OSError) as exc:
            failures["evidence"] = str(exc)
    if failures:
        result.update(status="blocked" if action == "audit" else "incomplete", blockers=failures)
    return result


def _inspect(engine, checked):
    profile = engine.profile
    descriptor = profile.project_descriptor
    return {"status": checked["status"], "project": profile.project_name,
            "version": descriptor.project_version, "review": checked,
            "workflow": {n: s.kind for n, s in profile.stages.items()},
            "delivery": delivery_plan(profile), "commands_launched": False,
            "recommendations": query("recommend", features=checked["features"])["items"]}


def execute(args):
    op = args.operation
    root = args.root or (Path(args.project).parent if args.project else Path.cwd())
    config = Path(args.project) if args.project else root / "fpga-project.toml"
    if args.action == "ip" and op not in {"init", "inspect", "review", "analyze", "acceptance", "delivery", "docs"}:
        if args.template or args.apply:
            raise ValueError("--template and --apply are only valid for ip init")
        from .ip_manager import execute as manage
        return manage(args)
    if args.root and args.project and args.root.resolve() != config.parent.resolve():
        raise ValueError("Conflicting --root and --project")
    if args.action == "skill":
        if args.term not in ("", "fpga-flow-ip"):
            raise ValueError("Unknown skill")
        return skill(op, root)
    if args.action == "knowledge":
        if op == "contribute":
            from .knowledge import contribute
            if not args.term:
                raise ValueError("Provide a TOML file with one reviewed engineering principle")
            return contribute(root / args.term, apply=args.apply, replace=args.replace)
        if args.apply or args.replace is not None:
            raise ValueError("--apply and --replace are only valid for knowledge contribute")
        if args.term and op not in ("search", "show"):
            raise ValueError("Unexpected knowledge argument")
        if op == "replay":
            from .ip_replay import replay
            return replay()
        return query(op, args.term, design(config)["features"] if op == "recommend" else None)
    names = args.names
    if args.offline or args.set or args.local or args.manifest:
        raise ValueError("Package management flags do not apply to IP development")
    if op == "init" and len(names) == 1 and args.template:
        from .ip_scaffold import initialize, project_destination
        destination = project_destination(root, names[0], args.root)
        return initialize(destination, names[0], args.template, apply=args.apply, git_init=True)
    if op == "init" or args.template or args.apply:
        raise ValueError("Use ip init NAME --template TEMPLATE [--root PATH] [--apply]")
    if op == "docs" and len(names) == 1:
        from .ip_docs import run_docs
        return run_docs(config, names[0])
    if op == "delivery" and len(names) == 2 and names[0] == "verify":
        from .ip_verify import verify
        return verify(root / names[1])
    if op == "review" and (not names or names in (["architecture"], ["rtl"], ["cdc"], ["constraints"])):
        checked = design(config)
        checked.update(focus=names[0] if names else "all")
        return checked
    groups = {"fifo": ("buffers",), "clocks": ("clocks", "clock_relations", "resets", "crossings"),
              "throughput": ("throughput",), "counters": ("counters",), "timing": ("timing",)}
    if op == "analyze" and (not names or (len(names) == 1 and names[0] in groups)):
        checked = design(config)
        if names:
            checked["analyses"] = {k: checked["analyses"].get(k, []) for k in groups[names[0]]}
        return checked
    if op == "inspect" and not names:
        return _inspect(FlowEngine.from_file(config), design(config))
    if op == "delivery" and names == ["plan"]:
        return delivery_plan(FlowEngine.from_file(config).profile)
    if op == "acceptance" and len(names) == 1 and names[0] in ("plan", "status", "audit"):
        return acceptance(FlowEngine.from_file(config), names[0])
    raise ValueError(f"Invalid ip {op} arguments: {names}")
