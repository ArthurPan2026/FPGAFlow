"""Per-project evidence ledger. A cached run is never a latency sample."""
from collections import defaultdict
from contextlib import contextmanager
import json
import sqlite3
from statistics import median
from math import ceil
import time
from uuid import uuid4

from .fingerprint import sha256_json
from .ledger import connection


@contextmanager
def database(engine, write=False):
    path = engine.store._safe_output_path("lab", "implementation.sqlite3")
    if not write and not path.exists():
        yield None
        return
    try:
        with connection(path, write) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "experiments" in tables:
                columns = {r[1] for r in conn.execute("PRAGMA table_info(experiments)")}
                if not {"id","kind","suite","backend","status","identity","created_ns","digest","payload"} <= columns:
                    raise ValueError("Damaged experiments table")
            if write:
                conn.execute("""CREATE TABLE IF NOT EXISTS experiments(
                    id TEXT PRIMARY KEY, kind TEXT, suite TEXT, backend TEXT, status TEXT,
                    identity TEXT, created_ns INTEGER, digest TEXT, payload TEXT)""")
                conn.execute("CREATE INDEX IF NOT EXISTS costs ON experiments(kind,identity,backend,created_ns)")
                conn.execute("CREATE TABLE IF NOT EXISTS sim_state (run_key TEXT PRIMARY KEY,"
                             "state TEXT NOT NULL, digest TEXT NOT NULL)")
                conn.execute("CREATE TABLE IF NOT EXISTS sim_samples (stage TEXT, cost_key TEXT,"
                             "created_ns INTEGER, id TEXT, PRIMARY KEY(stage,id))")
                conn.execute("CREATE INDEX IF NOT EXISTS sim_costs ON sim_samples(stage,cost_key,created_ns)")
            elif "experiments" not in tables:
                if tables & {"sim_state", "sim_samples"}:
                    raise ValueError("Missing parent experiments table")
                yield None
                return
            with conn:
                yield conn
    except sqlite3.Error as exc:
        raise ValueError(f"Simulation ledger: {exc}") from exc



def record(engine, kind, suite, backend, identity, data, uid=None):
    uid = uid or uuid4().hex
    digest = sha256_json(data)
    with database(engine, True) as conn:
        conn.execute("INSERT OR IGNORE INTO experiments VALUES(?,?,?,?,?,?,?,?,?)",
                     (uid,kind,suite,backend,data["status"],identity,time.time_ns(),digest,
                      json.dumps(data,allow_nan=False)))
        if conn.execute("SELECT digest FROM experiments WHERE id=?", (uid,)).fetchone()[0] != digest:
            raise ValueError("Conflicting evidence identity")
        if kind == "simulation" and data.get("keys") and data["commands_launched"]:
            _finish(conn, data, uid)
            if data["status"] == "passed":
                for step in data["stages"]:
                    if step["commands"]:
                        key = identity if step["name"] == "run" else data["keys"][step["name"]]
                        conn.execute("INSERT OR IGNORE INTO sim_samples VALUES(?,?,?,?)",
                                     (step["name"], key, time.time_ns(), uid))
    return uid


def _state(db, key):
    if db is not None and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sim_state'").fetchone():
        row = db.execute("SELECT state,digest FROM sim_state WHERE run_key=?", (key,)).fetchone()
        if row:
            state = json.loads(row[0])
            if not isinstance(state, dict) or sha256_json([key, state]) != row[1]:
                raise ValueError("Damaged simulation eligibility")
            return state
    return {"status": "missing"}


def _save(db, key, state):
    db.execute("INSERT OR REPLACE INTO sim_state VALUES(?,?,?)",
               (key, json.dumps(state), sha256_json([key, state])))


def eligibility(engine, run_key):
    with database(engine) as db:
        state = _state(db, run_key)
        for uid in (state.get("last"), state.get("pass_id"), state.get("failed_id")):
            if uid:
                row = db.execute("SELECT digest,payload FROM experiments WHERE id=?", (uid,)).fetchone()
                if not row or sha256_json(json.loads(row[1])) != row[0]:
                    raise ValueError("Missing or damaged simulation evidence")
        return state


def begin(engine, key, uid):
    """A killed worker must never leave a former green result eligible."""
    with database(engine, True) as db:
        db.execute("BEGIN IMMEDIATE")
        state = _state(db, key)
        if state["status"] != "conflict":
            state.update(status="unknown", reason="unfinished", pending=uid)
        _save(db, key, state)


def _finish(db, data, uid):
    key = data["keys"]["run"]
    state = _state(db, key)
    state.pop("pending", None)
    state["last"] = uid
    if state["status"] != "conflict":
        if data.get("failure_kind") == "infrastructure":
            state.update(status="unknown", reason="infrastructure")
        elif data["status"] == "passed":
            digest = data.get("trace", {}).get("trace_sha256")
            if state.get("failed_id") or state.get("trace") not in (None, digest):
                state.update(status="conflict", reason="inconsistent-observations")
            else:
                state.update(status="eligible", trace=digest, pass_id=uid)
                state.pop("reason", None)
        else:
            state.update(status="conflict" if state.get("pass_id") else "failed",
                         failed_id=uid, reason="functional-failure")
    _save(db, key, state)


def fetch(engine, uid):
    with database(engine) as db:
        row = db.execute("SELECT digest,payload FROM experiments WHERE id=?",(uid,)).fetchone() if db else None
        if not row or sha256_json(json.loads(row[1])) != row[0]:
            raise ValueError("Missing or damaged experiment")
        return json.loads(row[1])


def history(engine, suite=None, limit=20):
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be 1..200")
    with database(engine) as db:
        entries = []
        if db:
            for uid,kind,name,backend,status,ts,digest,payload in db.execute(
                    "SELECT id,kind,suite,backend,status,created_ns,digest,payload FROM experiments "
                    "WHERE (? IS NULL OR suite=?) ORDER BY created_ns DESC LIMIT ?", (suite,suite,limit)):
                data = json.loads(payload)
                if sha256_json(data) != digest:
                    raise ValueError("Damaged experiment")
                entries.append(dict(id=uid,kind=kind,suite=name,backend=backend,status=status,created_ns=ts,
                    **{k:data[k] for k in ("elapsed_seconds","seed","directory","replay_of","detail",
                       "commands_launched","witnesses","witness_sha256","params","metrics","first_divergence",
                       "first_cycle","reason","failure_kind","trace","command_seconds","queue_seconds",
                       "run_ids","cycles","raw_mismatch_cycles","functional_mismatch_cycles") if k in data}))
    return {"status":"report-only","commands_launched":False,"entries":entries}


def _stats(v):
    return {"samples": len(v), "median_seconds": median(v), "p50_seconds": median(v),
            "p90_seconds": sorted(v)[ceil(.9*len(v))-1]}


def timings(engine, backend, identity, keys=None):
    """Bound the number of genuine executions, independently for each phase."""
    values = defaultdict(list)
    with database(engine) as db:
        if not db:
            return {}
        if keys and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sim_samples'").fetchone():
            for stage, key in keys.items():
                for digest, payload in db.execute(
                        "SELECT e.digest,e.payload FROM sim_samples s LEFT JOIN experiments e ON s.id=e.id "
                        "WHERE s.stage=? AND s.cost_key=? ORDER BY s.created_ns DESC LIMIT 100",
                        (stage, identity if stage == "run" else key)):
                    if not payload or sha256_json(data := json.loads(payload)) != digest:
                        raise ValueError("Damaged performance sample")
                    step = next((s for s in data["stages"] if s["name"] == stage and s["commands"]), None)
                    if not step or data["backend"] != backend or (
                            stage != "run" and data["keys"][stage] != key):
                        raise ValueError("Mismatched performance sample")
                    values[stage].append(step["seconds"])
                    if stage == "run":
                        values["task"].append(data["elapsed_seconds"])
                        values["overhead"].append(max(0, data["elapsed_seconds"] - data["command_seconds"]))
        else:
            for digest, payload in db.execute(
                    "SELECT digest,payload FROM experiments WHERE kind='simulation' AND backend=? "
                    "AND identity=? AND status='passed' ORDER BY created_ns DESC", (backend,identity)):
                data = json.loads(payload)
                if sha256_json(data) != digest:
                    raise ValueError("Damaged performance sample")
                for step in data["stages"]:
                    if step["commands"] and len(values[step["name"]]) < 100:
                        values[step["name"]].append(step["seconds"])
    return {k: _stats(v) for k, v in values.items()}
