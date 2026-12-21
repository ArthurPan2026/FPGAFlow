"""One proposal at a time. Observations are caller supplied, never release evidence."""
from __future__ import annotations

import hashlib
import itertools
import json
import math


def _number(value):
    if type(value) not in (float, int) or abs(value) > 1e100 or not math.isfinite(value):
        raise ValueError("Expected a finite numeric measurement")
    return value


def _key(params):
    return json.dumps(params, sort_keys=True, allow_nan=False, separators=(",", ":"))


def suggest(campaign, *, evidence_only=False):
    """Reconstruct a finite study without writing a second experiment database."""
    if not isinstance(campaign, dict) or set(campaign) - {
        "design", "space", "objectives", "limits", "budget", "trials", "seed"
    }:
        raise ValueError("Unexpected campaign fields")
    design, space = campaign.get("design"), campaign.get("space")
    objectives, limits = campaign.get("objectives"), campaign.get("limits", {})
    budget, seed = campaign.get("budget"), campaign.get("seed", 0)
    trials = campaign.get("trials", [])
    if not isinstance(design, str) or not design.strip():
        raise ValueError("Provide the baseline design identity")
    if type(seed) is not int or not 0 <= seed < 2**32:
        raise ValueError("Invalid seed")
    if type(budget) is not int or not 1 <= budget <= 10000:
        raise ValueError("Budget must be 1..10000 attempts")
    if not isinstance(space, dict) or not 1 <= len(space) <= 32:
        raise ValueError("Provide 1..32 discrete parameters")
    for values in space.values():
        if (not isinstance(values, list) or not 1 <= len(values) <= 1024
                or any(type(v) not in (str, int, bool, float) for v in values)
                or len({type(v) for v in values}) != 1 or len(set(values)) != len(values)):
            raise ValueError("Use distinct, same-type scalar choices")
        for v in values:
            if type(v) in (float, int):
                _number(v)
    if (not isinstance(objectives, dict) or not 1 <= len(objectives) <= 8
            or not all(v in ("minimize", "maximize") for v in objectives.values())):
        raise ValueError("Declare 1..8 minimize/maximize objectives")
    if not isinstance(limits, dict) or not isinstance(trials, list) or len(trials) > 10000:
        raise ValueError("Invalid limits or trial list")
    for rule in limits.values():
        if not isinstance(rule, dict) or not rule or set(rule) - {"min", "max"}:
            raise ValueError("Expected min/max limits")
        for bound in rule.values():
            _number(bound)
        if rule.get("min", -math.inf) > rule.get("max", math.inf):
            raise ValueError("Contradictory limits")

    # Evidence checks share the exact same input validation, without loading
    # a search engine to generate an unused next trial.
    seen, accepted = set(), []
    for trial in trials:
        if not isinstance(trial, dict) or trial.get("design") != design:
            raise ValueError("Trial design differs from campaign")
        params, status = trial.get("params"), trial.get("status")
        if (not isinstance(params, dict) or set(params) != set(space)
                or any(type(v) is not type(space[k][0]) or v not in space[k]
                       for k, v in params.items())):
            raise ValueError("Trial outside parameter space")
        seen.add(_key(params))
        if status in ("failed", "pending", "rejected"):
            continue
        metrics = trial.get("metrics")
        if status != "passed" or not isinstance(metrics, dict):
            raise ValueError("Provide passed metrics, failed, rejected or pending status")
        for name in set(limits) | set(objectives):
            _number(metrics.get(name))
        if any(not rule.get("min", -math.inf) <= metrics[k] <= rule.get("max", math.inf)
               for k, rule in limits.items()):
            continue
        accepted.append(trial)
    if evidence_only:
        return {"design":design,"commands_launched":False,"attempts":len(trials),
                "accepted":len(accepted),"status":"report-only"}
    try:
        import optuna
    except ImportError as exc:
        raise ValueError("Install the optional fpga-flow[optimization] extra") from exc
    sampler = optuna.samplers.TPESampler(seed=seed, n_startup_trials=5)
    study = optuna.create_study(directions=list(objectives.values()), sampler=sampler)
    distributions = {k: optuna.distributions.CategoricalDistribution(v)
                     for k, v in sorted(space.items())}
    for trial in accepted:
        study.add_trial(optuna.trial.create_trial(params=trial["params"], distributions=distributions,
                                                  values=[trial["metrics"][k] for k in objectives]))
    result = {"design": design, "commands_launched": False, "attempts": len(trials),
              "accepted": len(accepted), "provider": "optuna", "version": optuna.__version__,
              "pareto": [accepted[t.number]["params"] for t in study.best_trials]}
    if len(trials) >= budget:
        return dict(result, status="budget-exhausted")
    if len(seen) == math.prod(map(len, space.values())):
        return dict(result, status="space-exhausted")
    # Bounded retries prevent duplicates near exhaustion. The fallback visits
    # at most len(seen)+1 combinations and never materializes the full product.
    for _ in range(8):
        proposal = study.ask(fixed_distributions=distributions)
        params = proposal.params
        if _key(params) not in seen:
            break
        study.tell(proposal, state=optuna.trial.TrialState.PRUNED)
    else:
        for combination in itertools.product(*space.values()):
            params = dict(zip(space, combination))
            if _key(params) not in seen:
                break
    candidate = {"design": design, "params": params, "status": "pending"}
    return dict(result, status="proposed", trial=candidate,
                candidate_id=hashlib.sha256(_key(candidate).encode()).hexdigest())
