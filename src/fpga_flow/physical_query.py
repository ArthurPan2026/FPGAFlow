"""Tool-free reads of indexed evidence, with bounded results for agents."""
from __future__ import annotations

from collections import Counter, defaultdict
from html import escape
import json
import re

from .physical import VIEWS, _cache, _file, _load
from .physical_data import rows


def _under(name, prefix):
    return not prefix or name == prefix or name.startswith(prefix + "/")


def _groups(directory, info, prefix, depth):
    groups = defaultdict(Counter)
    data = json.loads(_file(directory, info, "groups.json").read_text())
    for name, counts in data.items():
        if _under(name, prefix):
            path = name.split("/") if name else []
            level = depth + (prefix.count("/") + 1 if prefix else 0)
            label = "/".join(path[:level])
            groups[label].update(counts)
    return groups


def _regions(directory, info):
    regions = json.loads(_file(directory, info, "regions.json").read_text())
    for region in regions.values():
        for resource in ("lut", "ff", "bram", "dsp"):
            capacity = region.get(resource + "_capacity", 0)
            region[resource + "_percent"] = round(100 * region.get(resource, 0) / capacity, 2) if capacity else None
    return regions


def _slice_occupancy(directory, info):
    report = _file(directory, info, "utilization.rpt").read_text(encoding="utf-8", errors="replace")
    match = re.search(r"(?m)^\|\s*Slice\s*\|\s*(\d+)\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*(\d+)\s*\|", report)
    if not match or not int(match[2]):
        return None
    used, capacity = map(int, match.groups())
    return {"used": used, "available": capacity, "percent": round(100 * used / capacity, 2)}


def bram_occupancy(part, cells, limit=12):
    """Normalize 7-series half-site coordinates. Never extrapolate unplaced cells."""
    if not isinstance(part,str) or not part.lower().startswith("xc7"):
        return {"status":"unsupported-family","occupied_tiles":None}
    slots={}
    halves=0
    for row in cells:
        site=re.fullmatch(r"RAMB(18|36)_X(\d+)Y(\d+)",row.get("site") or "")
        kind=re.fullmatch(r"(?:RAMB|FIFO)(18|36)E1",row.get("type") or "")
        if not site or not kind or kind[1]!=site[1]:
            return {"status":"missing-or-incompatible-site","occupied_tiles":None}
        x,y=int(site[2]),int(site[3])
        half=site[1]=="18"
        key=(x,y//2 if half else y)
        mask=(1<<(y%2)) if half else 3
        if slots.get(key,0)&mask:
            return {"status":"overlapping-sites","occupied_tiles":None}
        slots[key]=slots.get(key,0)|mask
        halves+=1 if half else 2
    partial=[f"X{x}Y{y}" for (x,y),mask in sorted(slots.items()) if mask!=3]
    return dict(status="report-only",tile_equivalents=halves/2,occupied_tiles=len(slots),
                half_occupied=len(partial),partial_sites=partial[:limit],capacity_guaranteed=False)


def packing(report):
    """Read occupied sites as reported. An occupied SLICEM may still have free LUTs."""
    names = {"Slice":"slices","SLICEM":"slicem","SLICEL":"slicel",
             "LUT as Distributed RAM":"lutram","LUT as Shift Register":"srl",
             "LUT as Logic":"logic_luts","Unique Control Sets":"control_sets",
             "Register driven from within the Slice":"local_registers",
             "Register driven from outside the Slice":"external_registers"}
    values = {v:None for v in names.values()}
    for line in report.splitlines():
        parts = [s.strip() for s in line.split("|")]
        if len(parts)<4 or parts[1] not in names or not parts[2].isdigit():
            continue
        key = names[parts[1]]
        value = int(parts[2])
        if values[key] not in (None,value):
            raise ValueError("Inconsistent utilization rows: "+key)
        values[key] = value
    counts = [values[k] for k in ("slices","slicem","slicel")]
    values["slice_counts_match"] = None if None in counts else counts[0]==sum(counts[1:])
    return values


def _compare(info, other):
    a, b = info["key"]["checkpoint"], other["key"]["checkpoint"]
    if any(a[k] != b[k] for k in ("part", "top", "vivado")):
        raise ValueError("Compare only identical device, top and Vivado version")
    av, bv = info["summary"]["utilization"], other["summary"]["utilization"]
    return {"delta_other_minus_current": {k: bv[k]["used"] - av[k]["used"] for k in sorted(av.keys() & bv.keys())},
            "same_declared_design": (a["design_fingerprint"] == b["design_fingerprint"]
                                     if a.get("design_fingerprint") and b.get("design_fingerprint") else None),
            "other_checkpoint": b, "other_state": other["summary"]["design_state"],
            "incremental_success_prediction": None, "automatic_retry": False}


def _path_nets(directory, info, timing):
    """Join only exact net names between a specific path's launch and capture pins."""
    if not timing or not timing.get("worst_detailed"):
        return
    report = _file(directory, info, "timing_summary.rpt").read_text(encoding="utf-8", errors="replace")
    selected = defaultdict(list)
    blocks = re.split(r"(?m)^Slack \((?:MET|VIOLATED)\)\s*:\s*", report)[1:]
    for kind, path in timing["worst_detailed"].items():
        for block in blocks:
            if not re.match(r"[-+.\d]+ns", block):
                continue
            if float(block.partition("ns")[0]) != path["slack_ns"]:
                continue
            if not re.search(r"(?m)^\s*Path Type:\s+" + kind + r"\b", block, re.I):
                continue
            start = re.search(r"(?m)^\s*Source:\s+" + re.escape(path["source"]) + r"\s*$", block)
            end = re.search(r"(?m)^\s*Destination:\s+" + re.escape(path["destination"]) + r"\s*$", block)
            if not start or not end:
                continue
            body = block.partition(path["source"])[2].partition(path["source"])[2]
            data, sep, _ = body.partition(path["destination"])
            if not sep:
                continue
            segments = []
            for match in re.finditer(r"(?m)^\s*net \(fo=(\d+), routed\)\s+([-+.\d]+)\s+[-+.\d]+\s+(\S+)", data):
                row = {"name": match[3], "reported_fanout": int(match[1]), "delay_ns": float(match[2])}
                segments.append(row)
                selected[match[3]].append(row)
            path["data_nets"] = segments[:64]
            path["reported_routed_segments"] = len(segments)
            break
    if selected and info["backend"] == "rapidwright-physical":
        with _file(directory, info, "fanout.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                item = json.loads(line)
                for segment in selected.get(item["name"], ()):
                    segment["physical"] = {k: item[k] for k in ("driver_site_pin", "site_pin_fanout",
                                                               "pip_count", "tile_hpwl", "regions")}


def _risk(directory, info):
    # Review triggers, not learned probabilities. No fixed global margin thresholds.
    regions = _regions(directory, info)
    timing = json.loads(_file(directory, info, "paths.json").read_text()) or {}
    reasons = []
    if not regions or not timing.get("summary"):
        reasons.append("incomplete-physical-evidence")
    observed = info["summary"]["resource_check"]
    if any(r["match"] is not True for r in observed.values()):
        reasons.append("unconfirmed-resource-counts")
    if info["warning_count"]:
        reasons.append("inspect-tool-warnings")
    for k in ("setup", "hold", "pulse"):
        if timing.get("summary", {}).get(k + "_failing"):
            reasons.append(k + "-violations")
    exhausted = {resource: sorted(n for n, r in regions.items()
                                  if r.get(resource + "_capacity") and
                                  r.get(resource, 0) >= r[resource + "_capacity"])
                 for resource in ("lut", "ff", "bram", "dsp")}
    if any(exhausted.values()):
        reasons.append("region-at-capacity")
    nets = info["summary"]["nets"]
    if nets["ranking"] != "site_pin_fanout" or not nets.get("nets_with_pips"):
        reasons.append("missing-routed-net-evidence")
    actions = []
    if "incomplete-physical-evidence" in reasons or "missing-routed-net-evidence" in reasons:
        actions.append("inspect-routed-checkpoint")
    if "unconfirmed-resource-counts" in reasons:
        actions.append("reconcile-utilization")
    if info["warning_count"] or any(r.endswith("-violations") for r in reasons):
        actions.append("review-baseline-constraints-and-violations")
    if any(exhausted.values()):
        actions.append("check-changed-instances-in-full-regions")
    actions.append("verify-input-diff-and-incremental-cost-history")
    return {"review_reasons": reasons, "full_regions": exhausted, "next_checks": actions,
            "automatic_retry": False, "incremental_success_prediction": None,
            "scope": "baseline-only", "reuse_authorized": False}


def path_families(lines,limit=12):
    """Summarize reported paths only. A path count is not an endpoint count."""
    from .advisor import _critical_paths
    groups={}
    def parent(pin):
        return pin.rsplit("/",2)[0] if pin.count("/")>=2 else "(top)"
    def observe(kind,path):
        key=(kind,path.get("path_group"),parent(path["source"]),parent(path["destination"]))
        row=groups.setdefault(key,dict(kind=kind,clock_group=key[1],launch=key[2],capture=key[3],
            records=0,violations=0,destinations=set(),route_dominated=0,classified=0,worst=None))
        row["records"]+=1
        row["violations"]+=int(path["slack_ns"]<0)
        row["destinations"].add(path["destination"])
        if row["worst"] is None or row["worst"]["slack_ns"]>path["slack_ns"]:
            row["worst"]=path
        if "route_ns" in path and "logic_ns" in path and path["route_ns"]+path["logic_ns"]>0:
            row["classified"]+=1
            row["route_dominated"]+=int(path["route_ns"]>path["logic_ns"])
    _critical_paths(lines,observe=observe)
    for row in groups.values():
        row["distinct_capture_pins"]=len(row.pop("destinations"))
        row["review"]=("min-delay-and-skew" if row["kind"]=="hold" else
                       "inspect-delay-breakdown" if not row["classified"] else
                       "placement-and-load" if 2*row["route_dominated"]>row["classified"] else
                       "logic-and-pipeline")
    ranked=sorted(groups.values(),key=lambda r:(-r["violations"],r["worst"]["slack_ns"],-r["records"]))
    by_kind={}
    for row in ranked:
        by_kind.setdefault(row["kind"],[]).append(row)
    totals={k:dict(groups=len(items),worst_slack_ns=min(r["worst"]["slack_ns"] for r in items),
                   **{field:sum(r[field] for r in items)
                      for field in ("records","classified","route_dominated","violations")})
            for k,items in by_kind.items()}
    # Keep both setup and hold visible even when all short paths are hold.
    heads=[items[0] for items in by_kind.values()]
    selected=(heads+[row for row in ranked if row not in heads])[:limit]
    return dict(scope="reported-setup-hold-paths",groups=len(groups),by_kind=totals,
                records=sum(r["records"] for r in ranked),entries=selected)


def _closure(directory, info, limit=12):
    timing = json.loads(_file(directory, info, "paths.json").read_text()) or {}
    _path_nets(directory, info, timing)
    risk = _risk(directory, info)
    summary = timing.get("summary", {})
    paths, actions = [], []
    if not summary:
        actions.append("obtain-routed-timing")
    if summary.get("pulse_failing"):
        actions.append("review-primitive-clock-period-and-supported-modes")
    for kind, path in timing.get("worst_detailed", {}).items():
        route, logic = path.get("route_ns"), path.get("logic_ns")
        ratio = route/(route+logic) if None not in (route, logic) and route+logic > 0 else None
        segments = path.get("data_nets", [])
        worst = sorted(segments, key=lambda s: -s["delay_ns"])[:3]
        violated = path["slack_ns"] < 0
        if kind == "hold":
            advice = "check-min-delay-clock-skew-and-setup-tradeoff"
        elif ratio is None:
            advice = "inspect-unclassified-path"
        elif ratio >= .5:
            advice = "inspect-placement-and-driver-loads"
        else:
            advice = "review-logic-depth-and-latency-contract"
        paths.append({**{k: v for k, v in path.items() if k != "data_nets"},
                      "kind": kind, "route_fraction": round(ratio, 4) if ratio is not None else None,
                      "review": advice, "priority": "violation" if violated else "monitor",
                      "segments_with_physical_match": sum("physical" in s for s in segments),
                      "largest_segments": worst})
        if violated:
            actions.append(advice)
    with _file(directory,info,"timing_summary.rpt").open(encoding="utf8",errors="replace") as stream:
        families=path_families(stream,limit)
    return dict(risk, timing=summary, paths=paths, path_families=families, recommendations=actions + risk["next_checks"],
                occupied_slices=_slice_occupancy(directory, info), constraints_changed=False)


def query(engine, index_id=None, view="summary", *, prefix="", depth=2, limit=12, other_id=None, sort="bram",
          stage="hardware", run_id=None, rtl_source=None, line=None):
    if view not in (*VIEWS, "list", "risk", "leaves", "capacity", "trace", "closure") or not 1 <= limit <= 100 or not 1 <= depth <= 64:
        raise ValueError("Invalid physical view, depth (1..64) or limit (1..100)")
    if sort not in ("lut", "ff", "bram", "dsp", "primitives", "lut_primitives"):
        raise ValueError("Unsupported hierarchy sort")
    if prefix and view not in ("hierarchy", "memory", "cells", "fanout", "leaves", "capacity", "trace"):
        raise ValueError("This view has no instance prefix filter")
    if view == "list":
        entries = []
        for directory in sorted(_cache(engine).glob("*")):
            if not re.fullmatch("[0-9a-f]{64}", directory.name):
                continue
            try:
                _, info = _load(engine, directory.name)
                entries.append({"index_id": directory.name, "provider": info["backend"],
                                "checkpoint": info["key"]["checkpoint"]})
            except (ValueError, OSError, KeyError):
                entries.append({"index_id": directory.name, "issue": "stale-or-invalid"})
            if len(entries) >= limit:
                break
        return {"status": "report-only", "commands_launched": False, "entries": entries, "signoff": False}
    directory, info = _load(engine, index_id)
    source, summary = info["key"]["checkpoint"], info["summary"]
    result = {"status": "report-only", "view": view, "index_id": index_id, "checkpoint": source,
              "provider": info["backend"], "state": summary["design_state"], "commands_launched": False,
              "signoff": False, "warning_count": info["warning_count"]}
    prefix = prefix.rstrip("/")
    def occupancy(folder,index):
        cells=json.loads(_file(folder,index,"memory.json").read_text())
        return bram_occupancy(index["key"]["checkpoint"]["part"],cells,limit)
    if view in ("summary","risk","closure","compare","memory"):
        result["bram_occupancy"]=occupancy(directory,info)
    if view in ("summary", "risk"):
        result["occupied_slices"] = _slice_occupancy(directory, info)
    if view in ("summary","risk","closure","compare"):
        result["packing"] = packing(_file(directory,info,"utilization.rpt").read_text(
            encoding="utf8",errors="replace"))
    if view == "summary":
        result.update(summary=summary, warnings=info["warnings"])
    elif view in ("trace", "capacity"):
        from .rtl_link import analyze
        result.update(analyze(engine, directory, info, view, stage, run_id, rtl_source, line, prefix, limit))
    elif view == "closure":
        result.update(_closure(directory, info, limit))
    elif view == "risk":
        result.update(_risk(directory, info))
    elif view == "compare":
        other_dir, other = _load(engine, other_id)
        result.update(_compare(info, other))
        result["other_bram_occupancy"]=occupancy(other_dir,other)
        left,right=(result[k]["occupied_tiles"] for k in ("bram_occupancy","other_bram_occupancy"))
        result["occupied_tile_delta"]=right-left if None not in (left,right) else None
        after = packing(_file(other_dir,other,"utilization.rpt").read_text(encoding="utf8",errors="replace"))
        result["packing_delta"] = {k:after[k]-v for k,v in result["packing"].items()
                                   if type(v) is int and type(after[k]) is int}
        def paths(folder, index):
            return (json.loads(_file(folder,index,"paths.json").read_text()) or {}).get("worst_detailed",{})
        a,b = paths(directory,info),paths(other_dir,other)
        result["worst_path_changes"] = {
            k:{"before":[a[k].get(f) for f in ("source","destination","slack_ns")],
               "after":[b[k].get(f) for f in ("source","destination","slack_ns")]}
            for k in sorted(a.keys() & b.keys())}
    elif view == "hierarchy":
        groups = _groups(directory, info, prefix, depth)
        order = sorted(groups, key=lambda n: (-groups[n][sort], n))
        result.update(groups=len(groups), entries=[{"path": n, **groups[n]} for n in order[:limit]],
                      shared_lut_policy="common-parent", physical_lut_ff_available=bool(summary["placed_lut_sites"]))
    elif view == "memory":
        entries = json.loads(_file(directory, info, "memory.json").read_text())
        entries = [m for m in entries if _under(m["name"], prefix)]
        result.update(instances=len(entries), bram_tiles=sum(m["tile_equivalent"] for m in entries),
                      entries=entries[:limit], capacity_inference="unknown-without-logical-depth")
        parents = Counter()
        for item in entries:
            parents[item["name"].rpartition("/")[0]] += item["tile_equivalent"]
        result["largest_direct_owners"] = [{"path": k, "bram_tiles": v} for k, v in parents.most_common(limit)]
    elif view == "leaves":
        if "leaves.tsv" not in info["files"]:
            raise ValueError("EDIF leaf queries require a RapidWright index")
        entries = []
        for name, ref in rows(_file(directory, info, "leaves.tsv"), 2):
            if _under(name, prefix):
                entries.append({"name": name, "type": ref})
                if len(entries) >= limit:
                    break
        result.update(entries=entries, source="edif")
    elif view == "cells":
        entries = []
        for name, ref, site, bel in rows(_file(directory, info, "cells.tsv"), 4):
            if _under(name, prefix):
                entries.append({"name": name, "type": ref, "site": site or None, "bel": bel or None})
                if len(entries) >= limit:
                    break
        result.update(entries=entries)
    elif view == "fanout":
        entries = []
        with _file(directory, info, "fanout.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                entry = json.loads(line)
                if _under(entry["name"], prefix):
                    entries.append(entry)
                    if len(entries) >= limit:
                        break
        result.update(entries=entries, ranking=summary["nets"]["ranking"])
    elif view == "paths":
        result["timing"] = json.loads(_file(directory, info, "paths.json").read_text())
        _path_nets(directory, info, result["timing"])
    elif view in ("regions", "map"):
        result["regions"] = _regions(directory, info)
        if view == "regions":
            owners = defaultdict(Counter)
            for item in json.loads(_file(directory, info, "memory.json").read_text()):
                if item["region"] in result["regions"]:
                    owners[item["region"]][item["name"].rpartition("/")[0]] += item["tile_equivalent"]
            result["bram_owners_by_region"] = {
                region: [{"path": path, "bram_tiles": count} for path, count in values.most_common(limit)]
                for region, values in owners.items()
            }
    return result


def render_map(result):
    """A self-contained HTML report. Only validated region names and numeric data enter the grid."""
    regions = result["regions"]
    if not regions or not all(re.fullmatch(r"X\d+Y\d+", k) for k in regions):
        raise ValueError("Complete clock region coordinates required")
    columns = len({k.split("Y")[0] for k in regions})
    def position(label):
        x, y = label[1:].split("Y")
        return -int(y), int(x)
    cards = []
    for key, label in (("bram", "BRAM"), ("lut", "LUT"), ("ff", "FF"), ("dsp", "DSP")):
        tiles = []
        for name in sorted(regions, key=position):
            values = regions[name]
            percent = values[key + "_percent"]
            color = "#dfe8ef" if percent is None else f"hsl({185 - 181*(percent/100)**3:.1f} 60% 32%)"
            value = "N/A" if percent is None else f"{percent:.1f}%"
            used, capacity = values.get(key, 0), values.get(key + "_capacity", 0)
            tiles.append(f'<article style="background:{color};color:{"#14293b" if percent is None else "white"}"><span>{name}</span><strong>{value}</strong>'
                         f'<small>{used:g} / {capacity:g}</small></article>')
        cards.append(f'<section><h2>{label}</h2><div class="grid">{"".join(tiles)}</div></section>')
    source = result["checkpoint"]
    html = """<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FPGAFlow · 时钟区域资源分布</title>
<style>
*{box-sizing:border-box}body{background:#f1f5f8;color:#14293b;max-width:1240px;margin:0 auto;padding:4vw;font:16px system-ui}
header{letter-spacing:.18em;color:#176563;font-weight:bold}h1{font-size:clamp(24px,4vw,39px);margin-bottom:.3em}
p{line-height:1.6}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:18px}
section{background:white;border:1px solid #dae1e8;padding:18px;border-radius:16px}h2{font-size:17px;margin:0 0 12px}
.grid{display:grid;gap:4px;grid-template-columns:repeat(COLS,1fr)}
article{display:grid;grid-template-columns:1fr auto;gap:6px;padding:12px;color:white;border-radius:6px;font-variant-numeric:tabular-nums}
strong{font-size:clamp(18px,2.3vw,26px);grid-row:2}small{grid-row:2;align-self:end;text-align:right}
span,small{opacity:.9}footer{margin-top:22px;color:#42576b;font-size:13px;overflow-wrap:anywhere}
@media(max-width:650px){small{grid-row:3;text-align:left}}@media print{*{print-color-adjust:exact}body{padding:0}section{break-inside:avoid}}
</style><header>FPGAFLOW / PHYSICAL</header><h1>时钟区域资源分布</h1>"""
    return (html.replace("COLS", str(columns)) + "<p>" + escape(source["top"]) + " · " + escape(source["part"])
            + " · " + escape(result["state"] or "unknown") + "</p><main>" + "".join(cards) + "</main>"
            + "<footer>每格显示占用率及已用 / 可用数量。BRAM 按 36 Kib 等效块计算。区域等尺寸示意，不代表实际面积或布线拥塞。"
            + "<br>DCP SHA-256 · " + escape(source["sha256"]) + "</footer></html>")
