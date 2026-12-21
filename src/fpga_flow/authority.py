"""Common dispatch boundary for reviewed actions and strict standalone studies."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import json
import re

from .fingerprint import _safe_relative, sha256_file, sha256_json
from .iteration import _atomic_json, _state_dir

_grant = ContextVar("flow_approved_action", default=None)


def strict(engine):
    return any(getattr(engine.profile, name, {}).get("strict_mode") is True
               for name in ("iteration_policy", "release_policy"))


@contextmanager
def authorized(engine, plan):
    """Internal scoped grant. Call only after checking identity and consuming approval."""
    scope = plan["mode"]
    if scope not in {"fast", "release", "optimization", "study"}:
        raise ValueError("Unsupported approval scope")
    token = _grant.set((engine, plan))
    try:
        yield
    finally:
        _grant.reset(token)


def check_action(engine, action, *, stage=None, path=None, steps=None):
    if not strict(engine):
        return
    grant = _grant.get()
    if grant and grant[0] is engine:
        plan = grant[1]
        mode = plan["mode"]
        if mode == "study" and action == "study-"+plan["intent"]:
            if (path is None or path == plan["campaign"]) and (steps is None or steps <= plan["steps"]):
                return
        if mode == "release" and action in ("release", "stage"):
            return
        if mode == "optimization" and action in ("sim-run","staged-run"):
            return
        if mode == "fast":
            if action == "stage" and any(n.get("stage")==stage for n in plan["nodes"]):
                return
            if action == "sim-run" and any(n.get("suite")==stage for n in plan["nodes"]):
                return
    raise ValueError(f"Strict project requires a reviewed, one-use approval for {action}")


def _study_plan(engine, campaign, intent, steps, patience, min_trials):
    from .proof import inputs, tools
    if (intent not in ("verify","run") or type(steps) is not int or not 1 <= steps <= 32
            or type(patience) is not int or not 0 <= patience <= 10000
            or type(min_trials) is not int or not 2 <= min_trials <= 10000):
        raise ValueError("Invalid study request")
    root = engine.profile.root
    path = _safe_relative(root, campaign, must_exist=True)
    config = json.loads(path.read_text())
    try:
        files = {v: {key:sha256_file(file) for key,file in inputs(root,config,v).items()}
                 for v in config["variants"]}
        constraints = sha256_file(_safe_relative(root, config["constraints"], must_exist=True))
    except (KeyError, TypeError) as exc:
        raise ValueError("Invalid study inputs") from exc
    commands = ("sby","eqy","yosys","yosys-smtbmc","bitwuzla")
    report = {}
    if intent == "run":
        from .study_review import study
        current = study(engine,campaign,"show",patience=patience,min_trials=min_trials)
        report = {k:current.get(k) for k in ("design","status","attempts","candidate_id","archive_only")}
        if report["archive_only"]:
            raise ValueError("Historical study is read-only. Use a new reviewed campaign for new trials")
        commands += ("vivado",)
    plan = dict(mode="study",schema_version=1,project=engine.profile.project_id,root=str(root),
                config=sha256_file(engine.profile.config_path),campaign=campaign,
                campaign_digest=sha256_file(path),sources=files,constraints=constraints,
                intent=intent,steps=steps,patience=patience,min_trials=min_trials,
                tools=tools(commands), observation=report,
                code={f:sha256_file(Path(__file__).with_name(f)) for f in
                      ("proof.py","study.py","study.tcl","study_review.py","authority.py")},
                max_implementations=steps if intent=="run" else 0,
                status="planned", commands_launched=False,signoff=False)
    from .experiment_budget import policy
    plan["implementation_budget"]=policy(engine)
    return dict(plan,plan_id=sha256_json(plan)[:24])


def study_plan(engine, campaign, intent="verify", steps=1, patience=0, min_trials=4):
    plan = _study_plan(engine,campaign,intent,steps,patience,min_trials)
    _atomic_json(_state_dir(engine)/"plans"/(plan["plan_id"]+".json"),plan)
    return plan


def execute_study(engine, plan_id, approval_id=None, *, expected=None):
    from .approvals import consume_plan_approval
    from .study_review import study
    if not re.fullmatch("[0-9a-f]{24}",plan_id or ""):
        raise ValueError("Supply the reviewed study plan ID")
    with engine._mutation_guard("study-"+plan_id):
        plan = json.loads((_state_dir(engine)/"plans"/(plan_id+".json")).read_text())
        keys = ("campaign","intent","steps","patience","min_trials")
        if plan.get("mode") != "study" or plan.get("plan_id") != plan_id:
            raise ValueError("Not a study plan")
        if expected and any(plan.get(k) != v for k,v in expected.items()):
            raise ValueError("Study request differs from approval scope")
        if _study_plan(engine, **{k:plan[k] for k in keys}) != plan:
            raise ValueError("Study inputs or candidate changed after review")
        if strict(engine) or approval_id is not None:
            consume_plan_approval(_state_dir(engine),plan_id,approval_id)
        with authorized(engine, plan):
            return study(engine, *(plan[k] for k in keys))
