"""Advisory OOC search. Portable predictions are never implementation evidence."""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
import json
import math
from pathlib import Path
import re
from statistics import median

from .fingerprint import _safe_relative, sha256_file, sha256_json

SCHEMA = Path(__file__).with_name("schema") / "transfer-v1.schema.json"
RESOURCE = ("lut", "ff", "bram", "dsp")


def _number(value):
    return type(value) in (int, float) and abs(value) <= 1e100 and math.isfinite(value)


def _policy(objectives, limits, priority, seconds, attempts):
    if not isinstance(objectives, dict) or not objectives or not all(
            isinstance(k, str) and k and v in ("minimize", "maximize") for k, v in objectives.items()):
        raise ValueError("Expected non-empty minimize/maximize objectives")
    if not isinstance(limits, dict):
        raise ValueError("Limits must be named metric bounds")
    for rule in limits.values():
        if (not isinstance(rule, dict) or not rule or set(rule) - {"min", "max"}
                or not all(_number(x) for x in rule.values())
                or rule.get("min", -math.inf) > rule.get("max", math.inf)):
            raise ValueError("Invalid hard metric limits")
    if seconds is not None and (not _number(seconds) or seconds < 0):
        raise ValueError("Invalid cost budget")
    if attempts is not None and (type(attempts) is not int or attempts < 0):
        raise ValueError("Invalid trial budget")
    ordered = list(priority) if priority is not None else []
    if len(set(ordered)) != len(ordered) or set(ordered) - objectives.keys():
        raise ValueError("Priority must list distinct declared objective names")
    return ordered + [k for k in objectives if k not in ordered]


def _reasons(metrics, objectives, limits):
    reasons = []
    for name in sorted(objectives.keys() | limits.keys()):
        rule = limits.get(name, {})
        if not _number(metrics.get(name)):
            reasons.append("missing-or-invalid:" + name)
        elif not rule.get("min", -math.inf) <= metrics[name] <= rule.get("max", math.inf):
            reasons.append("limit:" + name)
    return reasons


def rank_candidates(rows, objectives, limits=None, *, priority=None, max_seconds=None, max_attempts=None):
    """Pareto-filter feasible rows, then lexicographically rank using caller priority."""
    limits = {} if limits is None else limits
    order = _policy(objectives, limits, priority, max_seconds, max_attempts)
    if not isinstance(rows, list) or len(rows) > 2048:
        raise ValueError("Provide at most 2048 candidate rows")
    scores, costs, rejected = {}, {}, {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid candidate record")
        uid = row.get("id")
        if not isinstance(uid, str) or not uid.strip() or uid in scores or uid in rejected:
            raise ValueError("A unique candidate ID is required")
        metrics = row.get("metrics", {})
        if not isinstance(metrics, dict):
            metrics = {}
        reasons = _reasons(metrics, objectives, limits)
        if row.get("status") != "passed":
            reasons.append("not-passed")
        cost = row.get("cost_seconds", 0 if max_seconds is None else None)
        if not _number(cost) or cost < 0:
            reasons.append("missing-or-invalid:cost_seconds")
        elif max_seconds is not None and cost > max_seconds:
            reasons.append("cost-budget")
        if reasons:
            rejected[uid] = reasons
            continue
        scores[uid] = tuple(metrics[k] if objectives[k] == "minimize" else -metrics[k] for k in order)
        costs[uid] = cost

    def dominates(a, b):
        return a != b and all(x <= y for x, y in zip(a, b))

    ranked = sorted(scores, key=lambda uid: (scores[uid], costs[uid], uid))
    pareto = [uid for uid in ranked if not any(dominates(v, scores[uid]) for v in scores.values())]
    selected, deferred = [], {}
    reserved = Decimal(0)
    for uid in pareto:
        next_cost = reserved + Decimal(str(costs[uid]))
        if max_attempts is not None and len(selected) >= max_attempts:
            deferred[uid] = "attempt-budget"
        elif max_seconds is not None and next_cost > Decimal(str(max_seconds)):
            deferred[uid] = "remaining-cost-budget"
        else:
            selected.append(uid)
            reserved = next_cost
    return {"pareto": pareto, "ranked": ranked, "selected": selected, "rejected": rejected,
            "deferred": deferred, "reserved_seconds": float(reserved), "priority": order}


def _similarity(left, right):
    # Reject tool/device and scope mismatches. Clocks, baseline capacities and
    # structure still allow near neighbours with an explicit distance penalty.
    if any(left[k] != right[k] for k in ("part", "tool", "scope")):
        return 0.0

    def ratio(a, b):
        return min(a, b) / max(a, b) if a or b else 1.0

    resources = sum(ratio(left["baseline"][k], right["baseline"][k]) for k in RESOURCE) / len(RESOURCE)
    clock = ratio(left["clock_ns"], right["clock_ns"])
    return .35 * clock + .35 * resources + .30 * (left["structure"] == right["structure"])


def _bounds(values):
    return {"median": median(values), "low": min(values), "high": max(values)}


def _scale(row, metric):
    if metric in RESOURCE:
        return max(1, row["baseline"][metric])
    return row["clock_ns"] if metric.endswith("_ns") else max(1, abs(row["baseline"][metric]))


def _predict(target, rows, strategy, metrics, minimum):
    """One equally weighted median per distinct baseline RTL family, strictly before the cutoff."""
    groups = defaultdict(list)
    excluded = Counter()
    for row in rows:
        f = row["features"]
        if row["strategy"] != strategy:
            continue
        if row["observed_at"] >= target["as_of"]:
            excluded["not-earlier"] += 1
        elif f["design"] == target["features"]["design"]:
            excluded["same-design"] += 1
        elif (score := _similarity(f, target["features"])) < .75:
            excluded["incompatible"] += 1
        elif not metrics <= f["baseline"].keys() or not metrics <= row["metrics"].keys():
            excluded["missing-metrics"] += 1
        else:
            groups[f["design"]].append((score, row))
    support = len(groups)
    result = {"strategy": strategy, "support_designs": support,
              "observations": sum(map(len, groups.values())), "excluded": dict(excluded),
              "similarity": _bounds([median(s for s, _ in g) for g in groups.values()]) if groups else None,
              "predicted_metrics": None, "predicted_cost_seconds": None, "confidence": None}
    if support < minimum:
        return dict(result, status="unknown", reason="insufficient-independent-designs")
    if any(r["status"] != "passed" for g in groups.values() for _, r in g):
        return dict(result, status="unknown", reason="unresolved-rejected-neighbour")
    costs = [median(row["cost_seconds"] for _, row in g) for g in groups.values()]
    predictions = {}
    for metric in sorted(metrics):
        def delta(row):
            base = row["features"]
            return (row["metrics"][metric] - base["baseline"][metric]) / _scale(base, metric)
        f = target["features"]
        sample = [median(delta(r) for _, r in g) for g in groups.values()]
        estimates = [f["baseline"][metric] + d * _scale(f, metric) for d in sample]
        predictions[metric] = _bounds([max(0,x) if metric in RESOURCE else x for x in estimates])
    # With independent identically distributed design medians, the min/max
    # interval covers their population median with at least 1 - 2^(1-n).
    # No guarantee for the next observation, shifted designs or multiple metrics.
    return dict(result, status="prediction", predicted_metrics=predictions,
                predicted_cost_seconds=_bounds(costs), confidence={
                    "method":"range-of-design-medians", "conditional_median_coverage":min(
                        math.nextafter(1.0, 0.0), 1 - 2.0**(1-support)),
                    "assumption":"independent-identically-distributed-design-medians-per-metric",
                    "prediction_guarantee":False})


def _validation_window(config, strategy, metrics, estimate):
    """Recent out-of-design errors, with no future or target observations."""
    target = config["target"]
    cohort = [r for r in config["observations"]
              if r["strategy"] == strategy and r["observed_at"] < target["as_of"]
              and r["features"]["design"] != target["features"]["design"]
              and _similarity(r["features"], target["features"]) >= .75]
    checked = set()
    residuals = []
    errors = defaultdict(list)
    for row in sorted(cohort, key=lambda r: (-r["observed_at"], r["id"])):
        f = row["features"]
        stamp = row.get("decision_at")
        if f["design"] in checked or stamp is None or stamp >= row["observed_at"]:
            continue
        if row["status"] != "passed" or not metrics <= f["baseline"].keys() & row["metrics"].keys():
            continue
        checked.add(f["design"])
        old = _predict({"features":f,"as_of":stamp}, cohort, strategy, metrics, config["minimum_designs"])
        if old["status"] != "prediction":
            continue
        # Count the worst recent under-estimate against remaining budget.
        residuals.append(max(0, row["cost_seconds"] - old["predicted_cost_seconds"]["high"]))
        for metric in metrics:
            actual = row["metrics"][metric]
            scale = _scale(f, metric)
            errors[metric].append((abs(old["predicted_metrics"][metric]["median"] - actual)/scale,
                                   abs(f["baseline"][metric] - actual)/scale))
        if len(residuals) == 8:
            break
    scores = {name: {"model_mae":math.fsum(a for a,_ in group)/len(group),
                     "unchanged_mae":math.fsum(b for _,b in group)/len(group)}
              for name,group in sorted(errors.items())}
    margin = max(residuals, default=0)
    worse = [name for name,v in scores.items() if v["model_mae"] > v["unchanged_mae"] + 1e-12]
    return {"holdouts":len(residuals), "normalized_errors":scores, "worse_than_unchanged":worse,
            "underestimate_guard_seconds":margin, "reservation_seconds":estimate["high"]+margin,
            "guaranteed_upper_bound":False}


def recommend(config):
    """Conservative estimates can veto spending. No estimate satisfies release gates."""
    objectives, limits = config["objectives"], config["limits"]
    target = config["target"]
    baseline = target["features"]["baseline"]
    metrics = set(objectives) | set(limits)
    if not metrics <= baseline.keys():
        raise ValueError("Missing baseline metrics")
    predictions, rows = {}, []
    for candidate in config["candidates"]:
        uid = candidate["id"]
        if uid in predictions:
            raise ValueError("Duplicate transfer candidate")
        strategy = candidate["strategy"]
        result = _predict(target, config["observations"], strategy, metrics, config["minimum_designs"])
        predictions[uid] = result
        if result["status"] != "prediction" or candidate["verification"] != "passed":
            result["blocked"] = ("verification-" + candidate["verification"]
                                 if candidate["verification"] != "passed" else result["reason"])
            continue
        bounds = result["predicted_metrics"]
        # Limits hold at both ends of each estimated envelope, even for
        # non-objectives. A cheap but inadmissible strategy cannot advance.
        violations = set()
        for side in ("low", "high"):
            violations.update(_reasons({m:v[side] for m,v in bounds.items()}, objectives, limits))
        result["gain"] = {k: (bounds[k]["median"] - baseline[k]) *
                          (1 if direction == "maximize" else -1) for k,direction in objectives.items()}
        if violations:
            result["blocked"] = sorted(violations)
            continue
        if max(result["gain"].values()) <= 0:
            result["blocked"] = "no-predicted-improvement"
            continue
        window = result["validation"] = _validation_window(config, strategy, metrics,
                                                            result["predicted_cost_seconds"])
        if window["holdouts"] < 3:
            result["blocked"] = "insufficient-earlier-holdouts"
            continue
        if window["worse_than_unchanged"]:
            result["blocked"] = "recent-transfer-regression"
            continue
        rows.append({"id":uid, "status":"passed",
                     "metrics":{k:v["median"] for k,v in bounds.items()},
                     "cost_seconds":window["reservation_seconds"]})
    policy = rank_candidates(rows, objectives, limits, priority=config.get("priority"),
                             max_attempts=config["budget"]["attempts"], max_seconds=config["budget"]["seconds"])
    return {"predictions":predictions, "ranking":policy,
            "decision":"review-predictions" if policy["selected"] else "no-recommendation",
            "reserved_cost_basis":"upper-design-median-plus-recent-underestimate", "actual_savings_seconds":None}


def _backtest(config):
    """Leave out the entire held design and later observations. Group errors by design."""
    rows = config["observations"]
    metrics = set(config["objectives"]) | set(config["limits"])
    errors = defaultdict(lambda: defaultdict(list))
    rejected = Counter()
    for row in rows:
        decision = row.get("decision_at")
        if decision is None:
            rejected["unverified-decision-time"] += 1
            continue
        if row["status"] != "passed" or not metrics <= row["features"]["baseline"].keys() & row["metrics"].keys():
            rejected["unscorable"] += 1
            continue
        target = {"as_of":decision, "features":row["features"]}
        result = _predict(target, rows, row["strategy"], metrics, config["minimum_designs"])
        if result["status"] != "prediction":
            rejected[result["reason"]] += 1
            continue
        # Matched-design median with no structural scaling, and a fixed
        # earliest-recipe reference. Both are built at the same decision cutoff.
        peers = sorted((r for r in rows if r["observed_at"]<decision and r["status"]=="passed"
                and r["features"]["design"]!=target["features"]["design"]
                and r["strategy"]==row["strategy"] and _similarity(r["features"],target["features"])>=.75
                and metrics<=r["metrics"].keys() & r["features"]["baseline"].keys()),
                key=lambda r:(r["observed_at"],r["id"]))
        group = errors[target["features"]["design"]]
        for name, bounds in result["predicted_metrics"].items():
            observed = row["metrics"][name]
            cold = target["features"]["baseline"][name]
            changes=defaultdict(list)
            for peer in peers:
                changes[peer["features"]["design"]].append(
                    peer["metrics"][name]-peer["features"]["baseline"][name])
            delta=observed-cold
            group[name].append((abs(observed-bounds["median"]), abs(delta),
                                int(bounds["low"] <= observed <= bounds["high"]),
                                abs(delta-median(median(v) for v in changes.values())),
                                abs(delta-(peers[0]["metrics"][name]-peers[0]["features"]["baseline"][name]))))
        costs = result["predicted_cost_seconds"]
        group["cost_seconds"].append((abs(row["cost_seconds"] - costs["median"]), 0,
                                      int(costs["low"] <= row["cost_seconds"] <= costs["high"])))

    summary = {}
    if errors:
        for name in sorted(metrics | {"cost_seconds"}):
            def average(column):
                return math.fsum(math.fsum(x[column] for x in group[name])/len(group[name])
                                 for group in errors.values()) / len(errors)
            summary[name] = {"mae":average(0), "no_change_mae":average(1) if name != "cost_seconds" else None,
                             "observed_range_coverage":average(2)}
            if name!="cost_seconds":
                summary[name].update(matched_delta_median_mae=average(3),fixed_first_delta_mae=average(4))
    return {"method":"earlier-only-held-out-design", "designs_scored":len(errors),
            "rows_scored":len(rows)-sum(rejected.values()), "abstained":dict(rejected),
            "metrics":summary, "outcome":"evaluated" if errors else "insufficient-data"}


def _campaign(engine, path, data):
    """Read verified Optuna experiments without executing a trial or disclosing RTL paths."""
    from .study_review import study
    root = engine.profile.root
    review = study(engine, path, mode="show")
    if not review.get("trials"):
        raise ValueError("No exact local study observations")
    directory = _safe_relative(root,review["directory"],must_exist=True)
    identity = json.loads((directory/"identity.json").read_text())
    if sha256_json(identity) != review["design"] or identity["config"] != data:
        raise ValueError("Study changed during transfer")
    xdc = _safe_relative(root,data["constraints"],must_exist=True)
    clocks = re.findall(r"(?m)^\s*create_clock\b[^\n]*?-period\s+(\d+(?:\.\d+)?)\s",xdc.read_text())
    if sha256_file(xdc) != identity["constraints"] or len(clocks) != 1 or float(clocks[0]) <= 0:
        raise ValueError("Expected one explicitly constrained OOC clock")
    variants = identity["sources"]
    signatures = review["similarity"]["signatures"]
    references, candidates, pairs = {}, [], []
    paired = set()
    for i, trial in enumerate(review["trials"], 1):
        if trial["status"] not in ("passed","rejected"):
            continue
        params = trial["params"]
        variant = params["variant"]
        source = variants[variant]
        directives = (params["place"], params["route"])
        record = _safe_relative(directory,f"attempt-{i:04}.json",must_exist=True)
        available = trial.get("observed_at", record.stat().st_mtime_ns)
        if source["gold.sv"] == source["gate.sv"]:
            if trial["status"] == "passed":
                references[directives] = (trial, available)
        else:
            candidates.append((directives, trial, available))
    for directives, trial, available in candidates:
        if directives not in references:
            continue
        base, base_at = references[directives]
        strategy = trial["params"]["variant"]
        histogram = next(s["primitive_histogram"] for s in signatures if s["params"] == base["params"])
        if not histogram:
            continue
        paired.update((base["work"],trial["work"]))
        features = {"design":variants[strategy]["gold.sv"],"part":data["part"],"scope":"ooc",
                    "tool":identity["tools"]["vivado"]["sha256"], "clock_ns":float(clocks[0]),
                    "structure":sha256_json(sorted(histogram)), "baseline":base["metrics"]}
        # No reconstructed timestamps. The baseline has to be known *before* the
        # decision, and a verified contiguous prefix must match the stored decision.
        decision=trial.get("decision_at")
        index=trial.get("known_trials")
        if (type(decision) is not int or type(index) is not int or index<0
                or "observed_at" not in base or "observed_at" not in trial
                or not base_at < decision < available or index>=len(review["trials"])
                or review["trials"][index] is not trial or
                trial.get("decision_inputs") != sha256_json([review["design"],[
                    (r["params"],r["status"],r.get("metrics")) for r in review["trials"][:index]]])):
            decision=None
        pairs.append({"id":sha256_json([review["design"], trial["params"], base["params"]]),
                      "strategy":strategy, "features":features, "observed_at":max(available,base_at),
                      "decision_at":decision, "status":trial["status"], "metrics":trial["metrics"],
                      "cost_seconds":trial["metrics"]["seconds"]})
    config = {"version":1, "source":"measured", "observations":pairs,
              "objectives":data["objectives"], "limits":data["limits"], "minimum_designs":3}
    if pairs:
        config.update(target={"features":pairs[0]["features"], "as_of":max(p["observed_at"] for p in pairs)+1},
                      budget={"seconds":0,"attempts":0}, candidates=[
                          {"id":v, "strategy":v, "verification":"unknown"}
                          for v in sorted({p["strategy"] for p in pairs})])
    return config, {"provider":review["provider"], "study_identity":review["design"],
                    "attempts":review["attempts"], "matched_pairs":len(pairs),
                    "unpaired_attempts":review["attempts"]-len(paired),
                    "time_basis":("recorded-prefix-only" if any(p["decision_at"] for p in pairs)
                                  else "no-eligible-recorded-decision-time"),
                    "policy":review["status"]}


def _read(root, path, digest=None):
    p = _safe_relative(root, path, must_exist=True)
    if not p.is_file() or p.stat().st_size > 4*1024*1024:
        raise ValueError("Expected a bounded transfer document")
    raw = p.read_bytes()
    if digest:
        from hashlib import sha256
        if sha256(raw).hexdigest() != digest:
            raise ValueError("Portable library digest changed")
    data = json.loads(raw)
    if not isinstance(data,dict):
        raise ValueError("Expected a JSON object")
    return data


def transfer(engine, path="transfer.json", *, mode="recommend"):
    """Read-only report. Neither imported data nor predicted results can authorize actions."""
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        raise ValueError("Install fpga-flow[simulation] for transfer validation") from exc
    if mode not in {"recommend","backtest","export"}:
        raise ValueError("Unknown transfer operation")
    root = engine.profile.root
    validator = Draft202012Validator(json.loads(SCHEMA.read_text()))

    def check(document):
        error = next(validator.iter_errors(document), None)
        if error:
            raise ValueError(f"Invalid transfer contract {error.json_path}: {error.message[:200]}")
        _policy(document["objectives"],document["limits"],document.get("priority"),None,None)
        if "cost_seconds" in document["objectives"] or "cost_seconds" in document["limits"]:
            raise ValueError("Use the budget for cost_seconds")

    data = _read(root,path)
    local = None
    if "variants" in data and "constraints" in data:
        data, local = _campaign(engine,path,data)
    check(data)
    rows = list(data["observations"])
    for spec in data.get("libraries",()):
        library = _read(root,spec["path"],spec["sha256"])
        check(library)
        if library["source"] != data["source"] or library.get("libraries"):
            raise ValueError("Do not mix measured, synthetic or nested datasets")
        rows.extend(library["observations"])
        if len(rows) > 2048:
            raise ValueError("Too many portable observations")
    seen = {}
    for row in rows:
        if row["decision_at"] is not None and row["observed_at"] <= row["decision_at"]:
            raise ValueError("Observation must follow its decision")
        uid = row["id"]
        if uid in seen and row != seen[uid]:
            raise ValueError("Conflicting observation IDs")
        seen[uid] = row
    data["observations"] = list(seen.values())
    data.pop("libraries",None)
    result = {"status":"report-only", "mode":mode, "commands_launched":False, "signoff":False,
              "source":data["source"], "verified_local_study":local,
              "records":len(seen), "designs":len({r["features"]["design"] for r in seen.values()}),
              "data_sha256":sha256_json(data), "advisory_only":True,
              "authority":"audited-local-study" if local else "caller-supplied"}
    if mode == "export":
        library = {k:data[k] for k in ("version","source","minimum_designs","objectives","limits","observations")}
        return dict(result, library=library)
    if mode == "backtest":
        return dict(result, backtest=_backtest(data))
    if not all(k in data for k in ("target","candidates","budget")) or not data["candidates"]:
        if local:
            return dict(result,decision="no-matched-baseline")
        raise ValueError("Supply target, candidates and budget to recommend")
    return dict(result, **recommend(data))
