"""Typed evidence contracts for IP producers. No commands are executed here."""
from __future__ import annotations

import json
import math
from pathlib import Path, PureWindowsPath
import tomllib

from .delivery_v1 import _project_file, _sha256
from .ip_review import review
from .workspace import logical_path


def configured(profile):
    ip = getattr(profile.project_descriptor, "ip", None)
    return ip is not None and ip.get("enabled", True) is not False


def metrics(profile):
    """A stage may only assert facts derived from one of its own named outputs."""
    if not configured(profile):
        return {}
    policy = profile.project_descriptor.ip.get("acceptance", {})
    if not isinstance(policy, dict) or set(policy) - {"metrics"}:
        raise ValueError("ip.acceptance supports only [[ip.acceptance.metrics]]")
    entries = policy.get("metrics", [])
    if not isinstance(entries, list):
        raise ValueError("ip.acceptance.metrics must be a list")
    result = {}
    seen = set()
    for item in entries:
        if not isinstance(item, dict) or set(item) - {"stage", "report", "key", "min", "max", "equals"}:
            raise ValueError("Invalid metric fields")
        if any(not isinstance(item.get(k), str) or not item[k] for k in ("stage", "report", "key")):
            raise ValueError("Metric needs stage, report and key")
        name, report, key = item["stage"], item["report"], item["key"]
        stage = profile.stages.get(name)
        if (stage is None or stage.kind == "deploy" or report not in stage.outputs
                or not report.endswith(".json") or PureWindowsPath(report).anchor
                or ".." in PureWindowsPath(report).parts or any(c in report for c in "*?[]:")):
            raise ValueError(f"Metric must use an explicit JSON output of {name}: {report}")
        bounds = {k: item[k] for k in ("min", "max", "equals") if k in item}
        if (not bounds or ("equals" in bounds and len(bounds) != 1)
                or not all(_numeric(v) for v in bounds.values())
                or bounds.get("min", -math.inf) > bounds.get("max", math.inf)):
            raise ValueError(f"Invalid metric limits: {key}")
        if (name, report, key) in seen:
            raise ValueError(f"Duplicate metric: {key}")
        seen.add((name, report, key))
        result.setdefault(name, []).append(item)
    return result


def _numeric(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate evidence key: {key}")
        result[key] = value
    return result


def evaluate(profile, name, record):
    rows = []
    reports = {}
    for item in metrics(profile).get(name, []):
        report = logical_path(record, item["report"])
        if report not in reports:
            path = _project_file(profile.root, report)
            if record["outputs"].get(report) != _sha256(path):
                raise ValueError(f"Evidence hash mismatch: {report}")
            reports[report] = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
        key = item["key"]
        data = reports[report]
        value = data.get(key) if isinstance(data, dict) else None
        if (not _numeric(value) or value < item.get("min", -math.inf)
                or value > item.get("max", math.inf) or value != item.get("equals", value)):
            raise ValueError(f"IP gate {name}.{key} rejected {value!r}, expected {item}")
        rows.append({**item, "value": value, "sha256": record["outputs"][report]})
    return rows


def preflight(profile):
    manifest = tomllib.loads(profile.config_path.read_text(encoding="utf-8"))
    if manifest.get("ip") != profile.project_descriptor.ip:
        raise ValueError("IP settings changed, reload the project")
    result = review(profile.root, manifest)
    if result["status"] != "pass":
        raise ValueError(f"IP design review blocked: {result['findings']}")
    metrics(profile)
    return result


def matrix(profile, checked, stages, records=None):
    """A declared requirement must run in the selected scope, even when optional suites exist."""
    selected = set(stages)
    needed = {stage for r in checked["requirements"] for stage in r["stages"]} | set(metrics(profile))
    missing = needed - selected
    if missing:
        raise ValueError(f"Required checks outside release scope: {sorted(missing)}")
    if not checked["requirements"]:
        raise ValueError("An IP release needs at least one mapped requirement")
    rows = []
    for requirement in checked["requirements"]:
        ids = []
        if records is not None:
            for stage in requirement["stages"]:
                rec = records.get(stage, {})
                if rec.get("status") != "succeeded" or not rec.get("run_id"):
                    raise ValueError(f"No successful run for {stage}")
                ids.append(rec["run_id"])
        rows.append({**requirement, "runs": ids, "verdict": "satisfied" if ids else "not_run"})
    return rows
