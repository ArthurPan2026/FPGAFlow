"""Opt-in physical dispatch ceiling shared by trusted sibling projects."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time

from .fingerprint import sha256_json


def _unique(pairs):
    result=dict(pairs)
    if len(result)!=len(pairs):
        raise ValueError("Duplicate budget field")
    return result


def _load(engine):
    path = Path(engine.profile.root) / "implementation-budget.json"
    if path.is_symlink():
        raise ValueError("Implementation budget cannot be a symlink")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("Invalid implementation budget file")
    data = json.loads(path.read_text(encoding="utf-8"),object_pairs_hook=_unique)
    if (not isinstance(data,dict) or set(data)!={"account","ceiling","stages"}
            or not isinstance(data["account"],str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",data["account"])
            or type(data["ceiling"]) is not int or not 0 <= data["ceiling"] <= 10000
            or not isinstance(data["stages"],list)
            or any(not isinstance(s,str) or s not in engine.profile.stages for s in data["stages"])
            or len(set(data["stages"]))!=len(data["stages"])):
        raise ValueError("Invalid implementation-budget.json: expected account, ceiling and known stages")
    return data


def policy(engine):
    from .authority import _grant
    data=_load(engine)
    grant=_grant.get()
    if grant and grant[0] is engine and "implementation_budget" in grant[1] and grant[1]["implementation_budget"]!=data:
        raise ValueError("Implementation budget changed during dispatch")
    return data


def _access(engine, settings, event=None):
    root = Path(engine.profile.root).resolve(strict=True)
    db = root.parent / ".fpga-flow-implementations.sqlite3"
    name, ceiling = settings["account"],settings["ceiling"]
    if db.is_symlink() or (db.exists() and (not db.is_file() or db.stat().st_nlink!=1)):
        raise ValueError("Unsafe implementation ledger")
    def summary(used, recent):
        return dict(account=name,ceiling=ceiling,spent=used,remaining=ceiling-used,
                    stages=settings["stages"],recent=recent,authorizes_execution=False)
    if event is None and not db.exists():
        return summary(0,[])
    try:
        uri=db.as_uri()+("?mode=ro" if event is None else "?mode=rwc")
        with closing(sqlite3.connect(uri,uri=True,timeout=10)) as conn, conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN" if event is None else "BEGIN IMMEDIATE")
            if event is not None:
                conn.execute("CREATE TABLE IF NOT EXISTS limits (name TEXT PRIMARY KEY, ceiling INTEGER)")
                conn.execute("CREATE TABLE IF NOT EXISTS charges (name TEXT, idx INTEGER, payload TEXT, digest TEXT, PRIMARY KEY(name,idx))")
                conn.execute("INSERT OR IGNORE INTO limits VALUES(?,?)",(name,ceiling))
            row=conn.execute("SELECT ceiling FROM limits WHERE name=?",(name,)).fetchone()
            if row and row[0]!=ceiling:
                raise ValueError("Implementation ceiling differs from the registered account")
            used=0
            recent=[]
            for idx,raw,digest in conn.execute("SELECT idx,payload,digest FROM charges WHERE name=? ORDER BY idx",(name,)):
                record=json.loads(raw)
                used+=1
                if not row or idx!=used or sha256_json([name,idx,record])!=digest or used>ceiling:
                    raise ValueError("Inconsistent implementation ledger")
                recent=(recent+[record])[-5:]
            if event is not None:
                if used>=ceiling:
                    raise ValueError("Shared implementation budget exhausted: "+name)
                record=dict(event,project=root.name,time_ns=time.time_ns())
                used+=1
                conn.execute("INSERT INTO charges VALUES(?,?,?,?)",
                             (name,used,json.dumps(record),sha256_json([name,used,record])))
                recent=(recent+[record])[-5:]
            return summary(used,recent)
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot access implementation budget: {exc}") from exc


def balance(engine):
    settings=policy(engine)
    return _access(engine,settings) if settings else None


def charge(engine, expected, entry, identity):
    if policy(engine)!=expected:
        raise ValueError("Implementation budget changed after review")
    if expected:
        return _access(engine,expected,dict(entry=entry,identity=identity))


def _busy(path):
    # The owner record survives unlock. Test the OS lock without creating a file.
    import os
    try:
        with path.open("rb") as f:
            if os.name=="nt":
                import msvcrt
                msvcrt.locking(f.fileno(),msvcrt.LK_NBRLCK,1)
                msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                fcntl.flock(f,fcntl.LOCK_SH|fcntl.LOCK_NB)
                fcntl.flock(f,fcntl.LOCK_UN)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def brief(engine, paths=None, limit=5, plan_id=None):
    from . import __version__
    from .decision import prepare
    from .decision_run import inspect
    from .locking import ProjectRunLock
    from .iteration import _safe_changed_path
    if type(limit) is not int or not 1<=limit<=20:
        raise ValueError("Brief limit must be 1..20")
    wallet=balance(engine)
    busy=_busy(engine.store.lock_path)
    lock=(ProjectRunLock.read_owner(engine.store.lock_path) or {}) if busy else {}
    recent=engine.store.list_runs(limit=limit)
    result=dict(status="report-only",project=engine.profile.project_id,version=__version__,
                commands_launched=False,signoff=False,implementation_budget=wallet,lock_busy_or_unavailable=busy,
                lock={k:lock[k] for k in ("action","host","pid") if k in lock},
                recent=[{k:r.get(k) for k in ("run_id","stage","status","elapsed_seconds","error_code")}
                        for r in recent], next_action="review-recent-evidence")
    if paths:
        if not isinstance(paths,list) or len(paths)>64 or not all(isinstance(p,str) for p in paths):
            raise ValueError("At most 64 changed paths")
        changed=sorted({_safe_changed_path(engine.profile.root,p) for p in paths})
        plan=prepare(engine,changed,goal="quick-validation",limits={},task_id=None,stages=[],
                     suites=[],rationale="brief",persist=False)
        result["preview"]={k:plan[k] for k in ("status","required","diagnostic_nodes","blockers","minimum_budget")}
        result["preview"]["changed"]=changed
        result["next_action"]="review-blockers" if plan["blockers"] else "create-reviewed-plan"
        if wallet and any(n.get("stage") in wallet["stages"] and not n.get("reuse_only") for n in plan["nodes"]):
            required=sum(n.get("stage") in wallet["stages"] and not n.get("reuse_only") for n in plan["nodes"])
            result["preview"]["charged_stage_upper_bound"]=required
            if required>wallet["remaining"]:
                result["next_action"]="stop-insufficient-budget"
    if plan_id:
        from .iteration import _state_dir
        from .fingerprint import _safe_relative
        if not isinstance(plan_id,str) or not re.fullmatch("[a-f0-9]{24}",plan_id):
            raise ValueError("Invalid plan ID")
        plan=json.loads(_safe_relative(_state_dir(engine),"plans/"+plan_id+".json",must_exist=True).read_text(encoding="utf8"))
        if not isinstance(plan,dict):
            raise ValueError("Malformed plan")
        if plan.get("mode")=="optimization":
            if plan.get("plan_id")!=plan_id or sha256_json({k:v for k,v in plan.items() if k!="plan_id"})[:24]!=plan_id:
                raise ValueError("Changed optimization plan")
            folder=engine.store._safe_output_path("optimization",plan_id)
            if (folder/"result.json").is_file():
                from .optimization import optimize
                data=optimize(engine,"show",plan_id=plan_id)
                result["attempt"]=dict(status=data["status"],historical_only=True,
                                       archived_selected=data["selected"],budget=data["budget"])
                result["next_action"]="revalidate-current-evidence"
            elif folder.exists():
                journal=folder/"budget.json"
                from .fingerprint import _safe_relative
                state=json.loads(_safe_relative(folder,"budget.json",must_exist=True).read_text()) if journal.is_file() else None
                result["attempt"]=dict(status="unfinished",recorded_budget=state)
                result["next_action"]="review-journal-and-workers-before-replanning"
            else:
                result["attempt"]=dict(status="planned",maximum=plan["max_implementations"])
                result["next_action"]="review-plan"
        elif plan.get("mode")=="fast":
            state=inspect(engine,plan_id)
            result["attempt"]={k:state.get(k) for k in ("status","attempt_id","brief","remaining_seconds","remaining_implementations")}
            result["next_action"]=state.get("next_action") or "review-attempt"
        else:
            raise ValueError("Expected fast or optimization plan")
    if busy:
        result["next_action"]="inspect-lock-before-dispatch"
    return result
