"""Read-only producer impact and explicit state-restore accounting for device tests."""
from fnmatch import fnmatchcase
import tomllib

from .fingerprint import sha256_json


def _matches(pattern, root):
    prefix = pattern.replace("\\","/").split("*",1)[0].rstrip("/")
    return (fnmatchcase(root,pattern) or fnmatchcase(root+"/probe",pattern)
            or prefix==root or prefix.startswith(root+"/") or root.startswith(prefix+"/"))


def impact(dag, producer, change):
    """Relate a proposed import to consumer inputs. No permission to run any node."""
    cfg = dag.config
    if producer not in cfg.projects or change not in ("interface","hardware","driver","packaging"):
        raise ValueError("Choose a known producer and interface, hardware, driver or packaging")
    imports = [n for n in cfg.nodes.values() if n.kind=="artifact_import"
               and n.raw.get("source_project")==producer]
    if not imports:
        raise ValueError("No downstream imports for this project")
    roots, direct, conditional, inputs = {}, set(), set(), {}
    for item in imports:
        spec = item.raw
        project = spec["target_project"]
        direct.update([item.name, spec["source_node"]])
        selected = {"driver":["ps_target"], "hardware":["ip_target"],
                    "interface":["ps_target","ip_target"], "packaging":[]}[change]
        targets, locks = roots.setdefault(project,(set(),set()))
        targets.update(spec[k] for k in selected)
        locks.add(spec["dependency_lock_file"])
    for project,(targets,locks) in roots.items():
        doc=tomllib.loads(cfg.projects[project].manifest.read_text(encoding="utf-8"))
        workflow=doc.get("workflow",{})
        stages=workflow.get("stages",{})
        suites=workflow.get("suites",{})
        for node in cfg.nodes.values():
            raw=node.raw
            if node.kind!="flow" or raw.get("project")!=project:
                continue
            names=[raw["stage"]] if raw.get("stage") else suites.get(raw.get("suite"),[])
            if not names or any(n not in stages for n in names):
                conditional.add(node.name)
                inputs[node.name]={"reason":"unresolved-contract"}
                continue
            patterns={p for n in names for p in stages[n].get("inputs",[])}
            matches=sorted(p for p in patterns if any(_matches(p,t) for t in targets))
            pins=sorted(p for p in patterns if any(_matches(p,t) for t in locks))
            if matches:
                direct.add(node.name)
            elif pins:
                conditional.add(node.name)
            if matches or pins:
                inputs[node.name]={"direct_inputs":matches,"shared_lock_inputs":pins}
    rows, affected, guard = [], set(), {}
    for name in cfg.order:
        node=cfg.nodes[name]
        raw=node.raw
        dependencies=sorted(affected.intersection(node.needs))
        if name in direct:
            why="direct"
        elif name in conditional:
            why="review-lock-or-contract"
        elif dependencies:
            why="downstream-check"
        else:
            why="outside-change"
        if why!="outside-change":
            affected.add(name)
        permission=("import" if node.kind=="artifact_import" else
                    "deployment" if raw.get("action")=="deploy" else
                    "device" if raw.get("side_effects") or raw.get("destructive")
                    or set(node.resources)&{"board","uart","jtag"} else "project-review")
        guard[name]=permission
        rows.append(dict(node=name, reason=why, via=dependencies, requires=permission,
                         optional=bool(raw.get("optional")), **{"evidence":inputs.get(name,{})}))
    return dict(status="report-only", producer=producer, change=change, workspace=cfg.workspace_id,
                commands_launched=False, execution_authorized=False, reuse_authorized=False,
                contract_digest=sha256_json(dag._fingerprints()),nodes=rows,
                import_or_device_review=[n for n in cfg.order if n in affected and guard[n]!="project-review"],
                direct=[n for n in cfg.order if n in direct],
                outside=[n for n in cfg.order if n not in affected],
                notice="Inspect actual lock and output differences before reducing any required validation.")


def state_review(before, proposed, allowed, restored=None):
    """Compare inventory digests, never access a real board or write a save slot."""
    if (not isinstance(before,dict) or not before or not isinstance(proposed,dict)
            or not isinstance(allowed,list) or not all(isinstance(s,str) and s for s in allowed)
            or not set(allowed)<=before.keys() or any(not isinstance(k,str) or not k or v is None
                                                       for k,v in before.items())
            or (restored is not None and not isinstance(restored,dict))):
        raise ValueError("Invalid device state inventory or unavailable baseline")
    denied = sorted(proposed.keys()-set(allowed))
    mismatch = sorted(k for k in before.keys()|set(restored or {}) if restored is None or
                      k not in restored or k not in before or sha256_json(restored[k])!=sha256_json(before[k]))
    return dict(status="blocked" if denied else "incomplete" if mismatch else "passed",
                scope="provided-state-only",denied=denied,unverified_or_changed=mismatch,
                baseline_sha256=sha256_json(before),device_access=False,commands_launched=False,signoff=False)
