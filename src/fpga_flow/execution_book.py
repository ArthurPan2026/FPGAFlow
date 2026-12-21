"""Project-scoped transactional budget reservations and fenced execution records."""
from __future__ import annotations

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import socket
import sqlite3
import time

from .fingerprint import sha256_json
from .iteration import IterationError, _state_dir

_child = ContextVar("bounded_worker", default=None)


def token(pid):
    if os.name=="posix":
        try:
            return Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")",1)[1].split()[19]
        except (OSError, ValueError, IndexError):
            return None
    return None


def _file(engine):
    return _state_dir(engine)/"decisions"/"execution.sqlite3"


def _shared(plan):
    return bool(plan and (plan["limits"].get("budget_id") or "").startswith("workspace."))


def _accounts(plan):
    return "wallet.accounts" if _shared(plan) else "accounts"


def account(plan):
    # Explicit accounts may span distinct execution keys within one project.
    label = plan["limits"].get("budget_id") or plan.get("task_id") or plan["execution_key"]
    if _shared(plan):
        return sha256_json(["workspace",str(Path(plan["project_root"]).parent),label])
    return sha256_json([plan["project_id"],plan["project_root"],label])


@contextmanager
def _connection(engine,write=False,plan=None):
    file=_file(engine)
    wallet=None
    if _shared(plan):
        root=engine.profile.root.resolve(strict=True)
        if str(root)!=plan["project_root"] or root.parent==root:
            raise IterationError("Workspace root changed")
        wallet=root.parent/".fpga-flow-budgets.sqlite3"
        if wallet.is_symlink() or (wallet.exists() and (not wallet.is_file() or wallet.stat().st_nlink!=1)):
            raise IterationError("Unsafe workspace budget file")
        if not write and not wallet.exists():
            if not file.exists():
                yield None
                return
            # A missing wallet may be the first use. Refuse to resume a
            # recorded shared attempt without its original balance.
            with _connection(engine) as prior:
                row=_get(prior,"work",plan["execution_key"])
                if row and row["account"]==account(plan):
                    raise IterationError("Missing shared budget")
            yield None
            return
    if not write and not file.exists() and not wallet:
        yield None
        return
    if write:
        file.parent.mkdir(parents=True,exist_ok=True)
    try:
        uri=file.as_uri()+("?mode=rwc" if write else "?mode=ro") if write or file.exists() else ":memory:"
        with closing(sqlite3.connect(uri,
                                     uri=True,timeout=15)) as conn, conn:
            conn.execute("pragma trusted_schema=OFF")
            if wallet:
                conn.execute("ATTACH DATABASE ? AS wallet",
                             (wallet.as_uri()+("?mode=rwc" if write else "?mode=ro"),))
                if uri==":memory:":
                    conn.execute("CREATE TABLE work (id TEXT PRIMARY KEY, data TEXT, digest TEXT)")
                if write and any(conn.execute(f"PRAGMA {db}.journal_mode").fetchone()[0] not in
                                 ("delete","truncate","persist") for db in ("main","wallet")):
                    raise IterationError("Shared reservations require rollback journals")
            if write:
                if wallet:
                    conn.execute("CREATE TABLE IF NOT EXISTS wallet.accounts (id TEXT PRIMARY KEY, data TEXT, digest TEXT)")
                conn.execute("CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, data TEXT, digest TEXT)")
                conn.execute("CREATE TABLE IF NOT EXISTS work (id TEXT PRIMARY KEY, data TEXT, digest TEXT)")
                conn.execute("CREATE TABLE IF NOT EXISTS children (attempt TEXT, node TEXT, pid INTEGER,"
                             " started TEXT, host TEXT, log_path TEXT, PRIMARY KEY(attempt,node,pid))")
                conn.execute("CREATE TABLE IF NOT EXISTS events (attempt TEXT, at_ns INTEGER, state TEXT)")
                conn.execute("BEGIN IMMEDIATE")
            yield conn
    except sqlite3.Error as exc:
        raise IterationError(f"Execution ledger error: {exc}") from exc


def _get(conn,table,key):
    if conn is None:
        return {}
    row=conn.execute(f"SELECT data,digest FROM {table} WHERE id=?", (key,)).fetchone()
    if not row:
        return {}
    data=json.loads(row[0])
    if sha256_json([key,data]) != row[1]:
        raise IterationError("Corrupt execution ledger")
    return data


def _put(conn,table,key,data):
    conn.execute(f"INSERT OR REPLACE INTO {table} VALUES(?,?,?)",
                 (key,json.dumps(data,allow_nan=False),sha256_json([key,data])))


def _state(conn,plan):
    key=plan["execution_key"]
    row=_get(conn,"work",key)
    budget=_get(conn,_accounts(plan),account(plan))
    if row and row["account"]==account(plan) and _shared(plan) and not budget:
        raise IterationError("Missing shared budget")
    if row and row["account"]!=account(plan):
        if row["status"]=="running":
            raise IterationError("Equivalent work has an unresolved owner under a different account")
        row={}
    if budget:
        if budget.get("owner") and budget["owner"]!=key:
            raise IterationError("Another execution holds this budget")
        row.update(remaining_seconds=min(plan["limits"]["budget_seconds"],budget["seconds"]),
                   remaining_implementations=min(plan["limits"]["max_implementations"],budget["implementations"]))
    return row


def read(engine,plan):
    with _connection(engine,plan=plan) as conn:
        row=_state(conn,plan)
        if row.get("attempt_id"):
            row["children"]=[dict(node=n,pid=p,started=t,host=h,log_path=log)
                    for n,p,t,h,log in conn.execute(
                        "SELECT node,pid,started,host,log_path FROM children WHERE attempt=?",(row["attempt_id"],))]
        return row


def _store(conn,plan,state,*,initial=False):
    key=plan["execution_key"]
    prev=_state(conn,plan)
    if initial:
        if prev.get("status")=="running" or prev.get("attempt_id")!=state["previous_attempt"]:
            raise IterationError("Another owner already holds this execution")
    elif prev.get("attempt_id")!=state["attempt_id"] or prev.get("status")!="running":
        raise IterationError("Stale execution owner")
    limits=plan["limits"]
    aid=account(plan)
    budget=_get(conn,_accounts(plan),aid) or dict(seconds=limits["budget_seconds"],
                                               implementations=limits["max_implementations"])
    for field,column,maximum in (("remaining_seconds","seconds","budget_seconds"),
                                 ("remaining_implementations","implementations","max_implementations")):
        before=(min(budget[column],limits[maximum]) if initial else
                _get(conn,"work",key)[field])
        if not 0 <= state[field] <= before+1e-5:
            raise IterationError("Budget cannot be increased during dispatch")
        budget[column]=max(0,budget[column]-max(0,before-state[field]))
    budget["owner"]=key if state["status"]=="running" else None
    state.update(account=aid,execution_key=key)
    _put(conn,_accounts(plan),aid,budget)
    _put(conn,"work",key,state)
    delta={k:state.get(k) for k in ("plan_id","status","dispatching","active","completed","reason",
                                    "remaining_implementations","remaining_seconds")}
    if initial:
        delta["forecast"]=state.get("forecast")
    if state["status"]!="running":
        delta.update(wall_seconds=state.get("elapsed_seconds"),results=state.get("results"))
    conn.execute("INSERT INTO events VALUES(?,?,?)",(state["attempt_id"],time.time_ns(),json.dumps(delta)))


def save(engine,plan,state,*,initial=False):
    with _connection(engine,True,plan) as conn:
        _store(conn,plan,state,initial=initial)


@contextmanager
def worker(engine,attempt,node):
    tok=_child.set((engine,attempt,node))
    try:
        yield
    finally:
        _child.reset(tok)


def started(pid,logs):
    current=_child.get()
    if current:
        engine,attempt,node=current
        with _connection(engine,True) as conn:
            conn.execute("INSERT OR REPLACE INTO children VALUES(?,?,?,?,?,?)",
                         (attempt,node,pid,token(pid),socket.gethostname(),str(logs or "")))


def _active(child):
    if child["host"]!=socket.gethostname() or os.name!="posix":
        return None
    current=token(child["pid"])
    if current and current==child["started"]:
        return True
    try:
        os.killpg(child["pid"],0)
        return True
    except ProcessLookupError:
        return False if current is None else None
    except OSError:
        return None


def reconcile(engine,plan,attempt,*,confirmed=False):
    """Explicit recovery permits only stopped work. Never refunds a reservation."""
    if (plan.get("mode")!="fast" or sha256_json({k:v for k,v in plan.items()
            if k not in ("plan_id","telemetry","timing")})[:24] != plan["plan_id"]):
        raise IterationError("Invalid reviewed plan")
    if confirmed is not True:
        raise IterationError("Confirm that all worker processes have stopped")
    with engine._mutation_guard("reconcile-"+plan["plan_id"]):
        state=read(engine,plan)
        if state.get("status")!="running" or state["attempt_id"]!=attempt:
            raise IterationError("Only the interrupted attempt can be reconciled")
        if state["host"]!=socket.gethostname() or any(_active(c) is not False for c in state["children"]):
            raise IterationError("Active or unverifiable child process")
        state.pop("children",None)
        state["remaining_seconds"]=max(0,state["remaining_seconds"]-max(0,time.time()-state["updated"]))
        state.update(status="incomplete",reason="operator confirmed stop",updated=time.time(),
                     active=[],dispatching=None,next_action="revalidate completed nodes and resume within budget")
        save(engine,plan,state)
        return dict(state,commands_launched=False,signoff=False)
