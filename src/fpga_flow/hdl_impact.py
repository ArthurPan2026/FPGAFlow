"""Conservative source-reference hints. No elaboration or cache decisions."""
from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
import re

from .fingerprint import _safe_relative


HDL = {".sv", ".svh", ".v", ".vh", ".vhd", ".vhdl"}
_ID = r"[a-zA-Z_][\w$]*"
_SV = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"[^\n"\\]*(?:\\.[^\n"\\]*)*"', re.S)
_VHDL = re.compile(r'--[^\n]*|"(?:[^"\n]|"")*"')
_SV_UNITS = re.compile(r"\b(?:module|interface|package|program)\s+(?:(?:automatic|static)\s+)?(" + _ID + ")")
_VHDL_UNITS = re.compile(r"\b(?:entity|package(?:\s+body)?)\s+(" + _ID + r")\s+is\b", re.I)
_EDGES = re.compile(r"\b(?:posedge|negedge)\s+(" + _ID + r")|\b(?:rising|falling)_edge\s*\(\s*(" + _ID + ")", re.I)
_SIGNALS = re.compile(r"\b" + _ID + r"\b")


_VHDL_INSTANCE = re.compile(
    r"\b(" + _ID + r")\s*:\s*(?:entity\s+(?:\w+\.)?)?(" + _ID + r")\s*(?:\(\w+\)\s*)?(?:generic|port)\s+map\b", re.I)
_SV_INSTANCE = re.compile(
    r"\b(" + _ID + r")\s+(?:#\s*\((?:[^()]|\([^()]*\))*\)\s*)?(" + _ID + r")\s*\(")


def _scan(text, vhdl):
    includes = []
    if vhdl:
        clean = _VHDL.sub(" ", text)
        units = _VHDL_UNITS.findall(clean)
    else:
        def remove(match):
            if match[0].startswith('"') and re.search(r"\x60include\s*$", text[max(0, match.start()-64):match.start()]):
                includes.append(match[0][1:-1])
            return " "
        clean = _SV.sub(remove, text)
        units = _SV_UNITS.findall(clean)
    identifiers = set(_SIGNALS.findall(clean))
    edges = {a or b for a, b in _EDGES.findall(clean)}
    resets = {word for word in identifiers if re.search(r"^(?:a?rst|a?reset)|_(?:rst|reset)", word, re.I)}
    instances = ([(unit, label) for label, unit in _VHDL_INSTANCE.findall(clean)] if vhdl
                 else _SV_INSTANCE.findall(clean))
    return units, identifiers, includes, edges, resets, instances


def trace_sources(root, files, focus):
    """Follow references backwards from provider to consumer, retaining a witness per file."""
    roots = {p for p in focus if Path(p).suffix.lower() in HDL}
    if not roots:
        return {"method": "no-hdl-focus", "files": [], "linked_files": [], "warnings": []}
    sources = sorted(p for p in files if Path(p).suffix.lower() in HDL and not p.startswith("@external/"))
    scans, names, headers = {}, defaultdict(set), defaultdict(set)
    warnings = set()
    remaining = 32 * 1024 * 1024
    for name in sources:
        path = _safe_relative(root, name, must_exist=True)
        size = path.stat().st_size
        if size > min(remaining, 2 * 1024 * 1024):
            warnings.add("source-size-limit")
            continue
        remaining -= size
        vhdl = path.suffix.lower() in {".vhd", ".vhdl"}
        scan = _scan(path.read_text(encoding="utf-8", errors="replace"), vhdl)
        scans[name] = scan
        headers[path.name].add(name)
        for unit in scan[0]:
            # Conservative for mixed-language bindings and ambiguous libraries.
            names[unit.casefold()].add(name)
    consumers = defaultdict(dict)
    labels = defaultdict(set)
    for name, (_, identifiers, includes, _, _, instances) in scans.items():
        for unit, label in instances:
            for provider in names.get(unit.casefold(), ()):
                if provider != name:
                    labels[provider].add(label)
        for word in sorted(identifiers):
            providers = names.get(word.casefold(), ())
            if len(providers) > 1:
                warnings.add("ambiguous-unit")
            for provider in providers:
                if provider != name:
                    consumers[provider][name] = word
        for include in includes:
            providers = headers.get(Path(include).name, ())
            if len(providers) != 1:
                warnings.add("ambiguous-or-missing-include")
            for provider in providers:
                consumers[provider][name] = include
    queue = deque(sorted(roots))
    reached = {name: {} for name in queue}
    while queue:
        name = queue.popleft()
        for consumer, symbol in sorted(consumers[name].items()):
            if consumer not in reached:
                reached[consumer] = {"via": name, "symbol": symbol}
                queue.append(consumer)
    rows = []
    for name, witness in reached.items():
        if name not in scans:
            warnings.add("focus-outside-current-index")
            continue
        units, _, _, edges, resets, _ = scans[name]
        rows.append({"path": name, "units": sorted(set(units)), "edge_signals": sorted(edges),
                     "reset_candidates": sorted(resets), "instance_labels": sorted(labels[name]), **witness})
    return {"method": "case-folded-source-references", "indexed": len(scans),
            "files": rows, "linked_files": sorted(reached), "warnings": sorted(warnings)}


def timing_links(engine, record, trace):
    """Exact hierarchy token overlap only. A name match is never physical proof."""
    from .advisor import reports
    names, focus = defaultdict(set), set()
    for row in trace["files"]:
        if "via" not in row:
            focus.add(row["path"])
        for unit in (*row["units"], *row["instance_labels"]):
            names[unit].add(row["path"])
    items = reports(engine, record, path_segments=set(names)) if record else []
    links = []
    for item in items:
        if not item.get("verified"):
            continue
        for path in item.get("related_paths", []):
            files = names[path["segment"]]
            links.append({"report": item["path"], "files": sorted(files),
                          "reference": "focus" if files & focus else "consumer", **path})
    links.sort(key=lambda row: (row["reference"] != "focus", row["slack_ns"]))
    trace["verified_reports"] = sum(r["verified"] for r in items)
    trace["historical_segment_matches"] = links[:20]
    trace["total_segment_matches"] = len(links)
    return bool(items) and all(r["verified"] for r in items)
