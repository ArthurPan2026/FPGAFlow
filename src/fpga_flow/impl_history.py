"""Project-local, idempotent ledger of observed implementation modes and costs."""
from collections import defaultdict
from .ledger import connection
import json
import sqlite3

from .advisor import _log_details, _break_even, reports, summarize
from .attempt_cost import boundaries, comparison
from .fingerprint import sha256_json


def _row(engine, run):
    detail = _log_details(engine, run)
    timing = [r for r in reports(engine, run) if r["verified"]]
    return {**{k: run.get(k) for k in ("stage", "target", "run_id", "fingerprint", "status",
                                     "elapsed_seconds", "started_at_utc", "error_code")},
            **detail, "input_set": sha256_json(run.get("inputs", {})),
            "tools": run.get("tool_versions", run.get("tools", {})), "attempts": boundaries(engine, run),
            "format":2, "record_digest": sha256_json(run),
            "timing": [{k: v for k, v in t.items() if k != "critical_paths"} for t in timing]}


def summarize_ledger(entries, limit, max_attempts=1):
    modes = defaultdict(list)
    for row in entries:
        modes[row["mode"]].append(row)
    return {"status": "report-only", "records": len(entries), "entries": entries[:limit],
            "by_mode": {k: {"count": len(v), "stats": summarize(v)} for k, v in modes.items()},
            "hypothetical_retry": _break_even(modes), "automatic_retry": False,
            "scope": "stage-wall-time-across-revisions", "success_prediction": None,
            "attempt_cost":comparison(entries,max_attempts), "commands_launched": False}


def history(engine, stage, target=None, limit=100, *, refresh=False, max_attempts=1):
    if type(max_attempts) is not int or max_attempts not in (1, 2):
        raise ValueError('Expected max_attempts 1 or 2')
    if stage not in engine.profile.stages or type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("Expected a known stage and limit 1..500")
    target = engine._target(target, engine.profile.stages[stage])
    db = engine.store._safe_output_path("lab", "implementation.sqlite3")
    if not refresh and not db.exists():
        return dict(summarize_ledger([], limit, max_attempts), database_present=False)

    imported = 0
    try:
        with connection(db, refresh) as conn:
            if not refresh and not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='attempts'").fetchone():
                return dict(summarize_ledger([], limit, max_attempts), database_present=True, imported=0,
                            database=db.relative_to(engine.profile.root).as_posix(), stage=stage, target=target)
            if refresh:
                with conn:
                    conn.execute("CREATE TABLE IF NOT EXISTS attempts(run_id TEXT PRIMARY KEY,"
                                 "stage TEXT, target TEXT, digest TEXT, entry TEXT)")
                    for run in engine.store.list_runs(stage=stage, limit=limit):
                        if (run.get("cache_hit") or run.get("target") != target or
                                run.get("status") not in ("succeeded", "failed")):
                            continue
                        prior = conn.execute("SELECT digest,entry FROM attempts WHERE run_id=?", (run["run_id"],)).fetchone()
                        if prior:
                            if prior[0] != sha256_json(run):
                                raise ValueError("Attempt record changed since import")
                            if json.loads(prior[1]).get("format", 1) >= 2:
                                continue
                            row = _row(engine, run)
                            conn.execute("UPDATE attempts SET entry=? WHERE run_id=?",
                                         (json.dumps(row, allow_nan=False), run["run_id"]))
                            continue
                        row = _row(engine, run)
                        conn.execute("INSERT INTO attempts VALUES(?,?,?,?,?)",
                                     (run["run_id"], stage, target, row["record_digest"],
                                      json.dumps(row, allow_nan=False)))
                        imported += 1
            rows = []
            for uid,digest,raw in conn.execute(
                    "SELECT run_id,digest,entry FROM attempts WHERE stage=? AND target IS ? ORDER BY run_id DESC",
                    (stage,target)):
                row = json.loads(raw)
                if (not isinstance(row, dict) or row.get("stage") != stage or row.get("target") != target
                        or row.get("run_id") != uid or row.get("record_digest") != digest or "mode" not in row):
                    raise ValueError("Damaged implementation observation")
                rows.append(row)
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot read implementation history: {exc}") from exc
    return dict(summarize_ledger(rows, limit, max_attempts), database_present=True, imported=imported,
                database=db.relative_to(engine.profile.root).as_posix(), stage=stage, target=target)
