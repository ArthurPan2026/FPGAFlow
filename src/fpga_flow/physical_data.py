"""Normalize same-checkpoint observations. No tool execution or cache decisions."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import re

from .advisor import _auxiliary, _critical_paths, timing_summary


def rows(path, count):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            fields = line.rstrip("\r\n").split("\t")
            if len(fields) != count or not fields[0]:
                raise ValueError(f"Invalid {path.name} record")
            yield fields


def dump(directory, name, data):
    (directory / name).write_text(json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")),
                                  encoding="utf-8")


def common_parent(a, b):
    result = []
    for left, right in zip(a.split("/"), b.split("/")):
        if left != right:
            break
        result.append(left)
    return "/".join(result)


def _resource(ref):
    if re.fullmatch(r"(RAMB|FIFO)36E[12]", ref):
        return "ram36"
    if re.fullmatch(r"(RAMB|FIFO)18E[12]", ref):
        return "ram18"
    if ref.startswith("DSP48"):
        return "dsp"
    return None


def _timing(directory, cells):
    path = directory / "timing_summary.rpt"
    if not path.is_file():
        return None
    with path.open(encoding="utf-8", errors="replace") as stream:
        try:
            metrics = timing_summary(stream)
            worst = _critical_paths(stream)
        except ValueError as exc:
            return {"issue": str(exc)}
    for data in worst.values():
        for end in ("source", "destination"):
            inst = data[end].rpartition("/")[0]
            info = cells.get(inst)
            data[end + "_cell"] = (dict(type=info[0], site=info[1], bel=info[2]) if info else None)
    return {"summary": metrics, "worst_detailed": worst, "signoff": False}


def _nets(directory, physical):
    names = {}
    for name, pins, kind in rows(directory / "nets.tsv", 3):
        names[name] = (int(pins), kind)
    count, routed, pips = 0, 0, 0
    entries = []
    if physical:
        for name, fanout, switches, span, regions, source, sink, kind in rows(directory / "physical.tsv", 8):
            if kind in ("GND", "VCC"):
                continue
            count += 1
            n = int(switches)
            routed += int(n > 0)
            pips += n
            entries.append((int(fanout), name, n, int(span), regions, source, sink, kind))
        if not count:
            raise ValueError("No non-static physical nets")
    else:
        entries = [(pins, name, None, None, "", "", "", kind)
                   for name, (pins, kind) in names.items() if kind not in ("GROUND", "POWER", "GND", "VCC")]
    entries.sort(key=lambda v: (-v[0], v[1]))
    with (directory / "fanout.jsonl").open("w", encoding="utf-8") as stream:
        for fanout, name, n, span, regions, source, sink, kind in entries:
            entry = {"name": name, "type": kind, "flat_pin_count": names.get(name, (None,))[0]}
            if physical:
                entry.update(site_pin_fanout=fanout, pip_count=n, tile_hpwl=span if span >= 0 else None,
                             regions=regions.split(",") if regions else [], driver_site_pin=source or None,
                             sample_sink=sink or None)
            stream.write(json.dumps(entry, separators=(",", ":")) + "\n")
    return {"logical_segments_with_two_or_more_pins": len(names),
            "ranking": "site_pin_fanout" if physical else "flat_pin_count",
            "nonstatic_physical_nets": count if physical else None,
            "nets_with_pips": routed if physical else None, "pips": pips if physical else None}


def summarize(directory, identity, backend):
    meta = list(rows(directory / "metadata.tsv", 3))
    if len(meta) != 1 or meta[0][:2] != [identity["vivado"], identity["part"]]:
        raise ValueError("Vivado version or part mismatch")
    report = directory / "utilization.rpt"
    with report.open(encoding="utf-8", errors="replace") as stream:
        data = stream.read()
    def field(name):
        match = re.search(r"^\|\s*" + name + r"\s*:\s*(.+)$", data, re.M)
        return match[1].strip() if match else None
    if field("Design") != identity["top"] or field("Device") != identity["part"]:
        raise ValueError("Utilization report top or part differs from checkpoint")
    totals = _auxiliary(report.name, data.splitlines())
    sites = dict(rows(directory / "sites.tsv", 2)) if (directory / "sites.tsv").exists() else {}
    regions = defaultdict(Counter)
    for site, region in sites.items():
        if site.startswith("SLICE"):
            regions[region].update(lut_capacity=4, ff_capacity=8)
        elif site.startswith("RAMB36"):
            regions[region]["bram_capacity"] += 1
        elif site.startswith("DSP48"):
            regions[region]["dsp_capacity"] += 1
    mem_fields = ("read_a", "read_b", "write_a", "write_b", "mode", "reg_a", "reg_b", "width")
    config = {name: dict(zip(mem_fields, values)) for name, *values in rows(directory / "memory.tsv", 9)}
    counts, owners, cells, types = defaultdict(Counter), {}, {}, Counter()
    memory = []
    shared = set()
    for name, ref, loc, bel in rows(directory / "cells.tsv", 4):
        if name in cells:
            raise ValueError("Duplicate physical cell")
        cells[name] = (ref, loc, bel)
        types[ref] += 1
        parent = name.rpartition("/")[0]
        group = counts[parent]
        group["primitives"] += 1
        if re.fullmatch(r"LUT[1-6](_2)?", ref):
            group["lut_primitives"] += 1
        region = sites.get(loc, "unmapped")
        if match := re.fullmatch(r"SLICE[LM]\.([A-D])[56]LUT", bel):
            if not loc:
                continue
            key = loc, match[1]
            if key in owners:
                if owners[key] != parent:
                    shared.add(key)
                owners[key] = common_parent(owners[key], parent)
            else:
                owners[key] = parent
        elif loc and bel.startswith("SLICE") and bel.endswith("FF"):
            group["ff"] += 1
            regions[region]["ff"] += 1
        elif resource := _resource(ref):
            group[resource] += 1
            if loc:
                regions[region][resource] += 1
            if resource != "dsp":
                memory.append({"name": name, "type": ref, "site": loc or None,
                               "region": region if loc else None, "tile_equivalent": 1 if resource == "ram36" else .5,
                               "ports": config.get(name), "useful_bits": None})
    if not cells:
        raise ValueError("Empty cell index")
    for (loc, letter), parent in owners.items():
        counts[parent]["lut"] += 1
        regions[sites.get(loc, "unmapped")]["lut"] += 1
    aggregate = Counter()
    for values in counts.values():
        values["bram"] = values["ram36"] + .5 * values["ram18"]
        aggregate.update(values)
    for values in regions.values():
        values["bram"] = values["ram36"] + .5 * values["ram18"]
    check = {}
    for key, label in (("lut", "Slice LUTs"), ("ff", "Slice Registers"), ("bram", "Block RAM Tile"), ("dsp", "DSPs")):
        reported = totals.get(label, {}).get("used")
        measured = aggregate[key] if owners or key in ("bram", "dsp") else None
        check[key] = {"observed": measured, "reported": reported,
                      "match": measured == reported if None not in (measured, reported) else None}
    leaves = None
    if backend != "vivado":
        leaves = sum(1 for _ in rows(directory / "leaves.tsv", 2))
        if not leaves:
            raise ValueError("Empty RapidWright netlist")
    dump(directory, "groups.json", counts)
    dump(directory, "regions.json", regions)
    dump(directory, "memory.json", sorted(memory, key=lambda x: x["name"]))
    dump(directory, "paths.json", _timing(directory, cells))
    return {"design_state": field("Design State"), "placed_lut_sites": len(owners),
            "cross_parent_lut_slots": len(shared), "primitive_records": len(cells),
            "top_types": dict(types.most_common(16)), "edif_leaves": leaves,
            "resource_check": check, "utilization": totals,
            "nets": _nets(directory, backend == "rapidwright-physical")}
