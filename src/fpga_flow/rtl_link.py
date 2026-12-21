"""Conservative hierarchy witnesses and capacity estimates, never a substitute for elaboration."""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re

from .fingerprint import _safe_relative, sha256_file, sha256_json
from .hdl_impact import HDL, _SV, _VHDL, _VHDL_INSTANCE
from .impact import _baseline
from .physical import _file
from .physical_data import rows

ID = r"[a-zA-Z_][\w$]*"
# Require an entire labelled instance. Do not infer bindings from signal substrings.
PARAM = r"\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
SV_INST = re.compile(r"\b(" + ID + r")\s+(?:#\s*(" + PARAM + r")\s*)?(" + ID + r")\s*\(")
SV_DECL = re.compile(r"\bmodule\s+(?:automatic\s+)?(" + ID + r")")
VH_DECL = re.compile(r"\barchitecture\s+\w+\s+of\s+(" + ID + r")\s+is", re.I)
XPM = {"XPM_MEMORY_TDPRAM", "XPM_MEMORY_SDPRAM", "XPM_MEMORY_SPRAM", "XPM_MEMORY_SPROM",
       "XPM_MEMORY_DPROM", "XPM_MEMORY_DPDISTRAM"}


def integer(expr, values):
    """Small nonnegative integer subset, no eval, no implicit functions or HDL wrap."""
    if not isinstance(expr, str) or len(expr) > 240:
        return None
    expr = expr.strip()
    log = re.fullmatch(r"integer\s*\(\s*ceil\s*\(\s*log2\s*\(\s*real\s*\(\s*(\w+)\s*\)\s*\)\s*\)\s*\)", expr, re.I)
    if log:
        n = values.get(log[1])
        return (n-1).bit_length() if n and n > 0 else None
    if not re.fullmatch(r"[a-zA-Z_0-9 \t\r\n()+*/<\-]+", expr):
        return None

    def calc(node):
        if isinstance(node, ast.Constant) and type(node.value) is int:
            n = node.value
        elif isinstance(node, ast.Name):
            n = values[node.id]
        elif isinstance(node, ast.BinOp):
            a, b = calc(node.left), calc(node.right)
            match node.op:
                case ast.Add(): n = a + b
                case ast.Sub(): n = a - b
                case ast.Mult(): n = a * b
                case ast.Div() if b and a % b == 0: n = a // b
                case ast.Pow() if b <= 30: n = a ** b
                case ast.LShift() if b <= 30: n = a << b
                case _: raise ValueError
        else:
            raise ValueError
        if type(n) is not int or not 0 <= n < 2**31:
            raise ValueError
        return n
    try:
        return calc(ast.parse(expr, mode="eval").body)
    except (SyntaxError, KeyError, ValueError, RecursionError):
        return None


def _params(block, vh):
    result = {}
    if not block:
        return result
    # Ignore positional, duplicate or unbalanced argument lists.
    depth, start = 0, 0
    body = block[1:-1] + ","
    for i, c in enumerate(body):
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "," and not depth:
            item = body[start:i].strip()
            start = i+1
            m = re.fullmatch(r"(\w+)\s*=>\s*(.*)" if vh else r"\.(\w+)\s*\((.*)\)", item, re.S)
            if not m:
                return {}
            key = m[1].upper() if vh else m[1]
            if key in result:
                return {}
            result[key] = m[2].strip()
    return result if depth == 0 else {}


def scan(name, text):
    vh = name.lower().endswith((".vhd", ".vhdl"))
    text = (_VHDL if vh else _SV).sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
    declarations = list((VH_DECL if vh else SV_DECL).finditer(text))
    line = lambda p: text.count("\n", 0, p)+1
    for i, decl in enumerate(declarations):
        end = declarations[i+1].start() if i+1 < len(declarations) else len(text)
        part = text[decl.end():end]
        if not vh:
            part = part.partition("endmodule")[0]
        else:
            part = part.upper()
        unit = {"unit": decl[1], "file": name, "line": line(decl.start())}
        consts = {}
        pattern = (r"\bCONSTANT\s+(\w+)\s*:\s*\w+\s*:=\s*([^;]+);" if vh else
                   r"\blocalparam\s+(?:(?:int|integer|unsigned|signed)\s+)*(\w+)\s*=\s*([^;]+);")
        for c in re.finditer(pattern, part):
            consts[c[1]] = c[2] if c[1] not in consts else None
        edges = []
        for m in (_VHDL_INSTANCE if vh else SV_INST).finditer(part):
            if vh:
                label, target = m[1], m[2]
                block = re.match(r"\s*(" + PARAM + ")", part[m.end():]) if "GENERIC" in m[0] else None
                args = _params(block[1] if block else None, True)
            else:
                target, label, args = m[1], m[3], _params(m[2], False)
                if target in {"module", "if", "else", "for", "begin", "end", "function", "always",
                              "return", "assign", "wire", "reg", "input", "output", "generate"}:
                    continue
            edges.append({"label": label, "target": target, "line": line(decl.end()+m.start()), "args": args})
        yield unit, vh, consts, edges


def _sources(engine, cp, stage, run_id):
    item = engine.profile.stages.get(stage)
    if not item or item.kind not in ("build", "test"):
        raise ValueError("Choose a hardware-producing stage")
    root, store = engine.profile.root, engine.store
    record, snap = _baseline(store, store.load(), stage, engine._target(None, item), run_id)
    if not record:
        raise ValueError("No successful stage record")
    bound = False
    for name, digest in record.get("outputs", {}).items():
        if name.endswith(".dcp") and digest == cp["sha256"]:
            bound = True
        if cp.get("slot") and name.endswith("_resume.json"):
            path = _safe_relative(root, name, must_exist=True)
            if sha256_file(path) != digest:
                raise ValueError("Modified resume state")
            data = json.loads(path.read_text())
            slot = data.get("checkpoints", {}).get(cp["slot"], {})
            if (data.get("design_fingerprint") == cp["design_fingerprint"] and
                    data.get("vivado_version") == cp["vivado"] and slot.get("sha256") == cp["sha256"]
                    and slot.get("path") == cp["file"]):
                bound = True
    sources = {k: v for k, v in record["inputs"].items()
               if Path(k).suffix.lower() in HDL and not k.startswith("@external/")}
    if not sources:
        raise ValueError("No recorded project-local HDL inputs")
    units, problems, vhdl_sources = [], [], {}
    remaining = 32*1024*1024
    for name, digest in sorted(sources.items()):
        path = _safe_relative(root, name, must_exist=True)
        if path.stat().st_size > min(remaining, 2*1024*1024):
            problems.append(name)
            continue
        raw = path.read_bytes()
        remaining -= len(raw)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"RTL differs from recorded input: {name}")
        text = raw.decode("utf-8", "replace")
        units.extend(scan(name, text))
        if name.lower().endswith((".vhd", ".vhdl")):
            vhdl_sources[name] = text
    return units, vhdl_sources, {"stage": stage, "run_id": record["run_id"], "dcp_bound": bound,
                   "snapshot_verified": bool(snap), "source_set_sha256": sha256_json(sources),
                   "file_count": len(sources), "skipped": problems, "elaborated": False}


def _link(units, names):
    """Match direct labels with parent instance context. Keep ambiguous names unresolved."""
    labels, definitions = defaultdict(list), defaultdict(list)
    for unit, vh, consts, edges in units:
        definitions[unit["unit"].casefold()].append(unit)
        for edge in edges:
            labels[edge["label"].casefold()].append((unit, vh, consts, edge))
    links, ambiguous = {}, set()
    parents = defaultdict(set)
    for path in names:
        parent, _, local = path.rpartition("/")
        parents[local.rsplit(".", 1)[-1].casefold()].add(parent)
    for path in sorted(names, key=lambda n: (n.count("/"), n)):
        parent, _, local = path.rpartition("/")
        label = local.rsplit(".", 1)[-1]
        ancestor = links.get(parent)
        # Generated wrappers may have no recorded declaration. A unique label in
        # this source set is not enough when many physical parents use it.
        if parent and not ancestor and (len(parents[label.casefold()]) > 1 or
                                        re.fullmatch(r"(?:inst|u|dut|core|i)_?\d*", label, re.I)):
            ambiguous.add(path)
            continue
        matches = [(u, vh, cs, e) for u, vh, cs, e in labels.get(label.casefold(), ())
                   if (vh or label == e["label"]) and
                   (not ancestor or ancestor["target"].casefold() == u["unit"].casefold())]
        if len(matches) > 1:
            ambiguous.add(path)
        if len(matches) != 1:
            continue
        unit, vh, consts, edge = matches[0]
        env = dict(ancestor["params"]) if ancestor else {}
        if vh:
            env = {k.upper(): v for k, v in env.items()}
        for k, expr in consts.items():
            env[k] = integer(expr, env)
        params = {k: integer(v, env) for k, v in edge["args"].items()}
        defs = definitions[edge["target"].casefold()]
        links[path] = {"instance": path, "target": edge["target"], "parent_unit": unit["unit"],
                       "file": unit["file"], "line": edge["line"], "params": params,
                       "definition": defs[0] if len(defs) == 1 else None,
                       "match": "parent-and-label" if ancestor else "unique-label"}
    return links, ambiguous


def _ancestors(name):
    while name:
        yield name
        name = name.rpartition("/")[0]


def _arrays(vhdl_sources):
    """Recognize literal, zero-based VHDL block arrays, keeping generated banks separate."""
    result = defaultdict(list)
    for name, text in vhdl_sources.items():
        text = _VHDL.sub(lambda m: m[0] if m[0].startswith('"') else " ", text)
        blocks = list(VH_DECL.finditer(text))
        for i, m in enumerate(blocks):
            end = blocks[i+1].start() if i+1 < len(blocks) else len(text)
            body = text[m.end():end].lower()
            types = defaultdict(list)
            for t in re.finditer(r"\btype\s+(\w+)\s+is\s+array\s*\(\s*natural\s+range\s+<>\s*\)"
                                 r"\s+of\s+std_logic_vector\s*\(\s*(\d{1,6})\s+downto\s+0\s*\)", body):
                types[t[1]].append(int(t[2])+1)
            for s in re.finditer(r"\bsignal\s+(\w+)\s*:\s*(\w+)\s*\(\s*0\s+to\s+(\d{1,8})\s*\)", body):
                if len(types[s[2]]) != 1 or not re.search(
                        r'\battribute\s+ram_style\s+of\s+' + s[1] + r'\s*:\s*signal\s+is\s+"block"', body):
                    continue
                result[m[1].casefold(), s[1]].append({
                    "file": name, "line": text.count("\n", 0, m.end()+s.start())+1,
                    "width": types[s[2]][0], "depth": int(s[3])+1})
    return result


def _capacity(memory, links, arrays=None):
    grouped, declarations = defaultdict(list), {}
    for m in memory:
        owner = m["name"].rpartition("/")[0]
        key = next((p for p in _ancestors(owner) if p in links and links[p]["target"].upper() in XPM), owner)
        if arrays and key == owner and owner in links and links[owner]["definition"]:
            leaf = m["name"].rpartition("/")[2]
            match = re.fullmatch(r"((?:\w+\[\d+\]\.)?)(\w+)_reg(?:_\d+)*", leaf)
            if match:
                options = arrays.get((links[owner]["target"].casefold(), match[2].lower()), ())
                if len(options) == 1:
                    key = owner + "/" + match[1] + match[2]
                    declarations[key] = options[0]
        grouped[key].append(m)
    out = []
    for path, cells in grouped.items():
        link = links.get(path)
        params = link["params"] if link and link["target"].upper() in XPM else {}
        bits = params.get("MEMORY_SIZE")
        if path in declarations:
            link = declarations[path]
            bits = link["width"] * link["depth"]
        regions = Counter()
        for cell in cells:
            regions[cell["region"] or "unplaced"] += cell["tile_equivalent"]
        raw = int(sum(regions.values()) * 36864)
        widths = {k: v for k, v in params.items() if k.startswith(("READ_DATA_WIDTH", "WRITE_DATA_WIDTH",
                  "BYTE_WRITE_WIDTH", "ADDR_WIDTH", "READ_LATENCY"))}
        ok = bool(bits and 0 < bits <= raw)
        out.append({"instance": path, "bram_tiles": sum(regions.values()), "regions": dict(regions),
                    "array": declarations.get(path),
                    "raw_bits": raw, "declared_bits": bits, "ports": widths,
                    "port_modes": sorted({c["ports"]["mode"] for c in cells if c["ports"]}),
                    "fill_percent": round(100*bits/raw, 2) if ok else None,
                    "raw_gap_bits": raw-bits if ok else None,
                    "capacity_floor_half_tiles": (bits+18431)//18432 if ok else None,
                    "source": {"file": link["file"], "line": link["line"]} if link and (params or path in declarations) else None,
                    "status": "estimate" if ok else "inconsistent" if bits else "unknown",
                    "recoverable_tiles": None})
    return sorted(out, key=lambda row: (-row["bram_tiles"], row["instance"]))


def analyze(engine, directory, info, view, stage, run_id, source, line, prefix, limit):
    if line is not None and (not source or type(line) is not int or line < 1):
        raise ValueError("A positive line requires --source")
    if not source and not prefix and view == "trace":
        raise ValueError("Supply a source path or a physical instance prefix")
    units, vhdl_sources, provenance = _sources(engine, info["key"]["checkpoint"], stage, run_id)
    groups = json.loads(_file(directory, info, "groups.json").read_text())
    names = {p for g in groups for p in _ancestors(g)}
    links, ambiguous = _link(units, names)
    result = {"provenance": provenance, "ambiguous_instances": len(ambiguous),
              "scope": "hierarchy-candidates", "reuse_authorized": False}
    def matches(link):
        return not source or any(r and r["file"] == source and (line is None or line == r["line"])
                                 for r in (link, link["definition"]))
    def under(name):
        return not prefix or name == prefix or name.startswith(prefix + "/")
    if view == "capacity":
        memory = json.loads(_file(directory, info, "memory.json").read_text())
        arrays = _arrays(vhdl_sources)
        entries = [r for r in _capacity(memory, links, arrays) if under(r["instance"]) and
                   (not source or (r["array"] and matches(r["array"])) or
                    any(matches(links[p]) for p in _ancestors(r["instance"]) if p in links))]
        return dict(result, instances=len(entries), entries=entries[:limit],
                    total_tiles=sum(r["bram_tiles"] for r in entries),
                    resolved_tiles=sum(r["bram_tiles"] for r in entries if r["status"] == "estimate"),
                    checks=["port-concurrency", "byte-enables", "collision-mode", "latency", "control-sets"])
    if prefix and prefix not in names:
        found = next((row for row in rows(_file(directory, info, "cells.tsv"), 4) if row[0] == prefix), None)
        if not found:
            raise ValueError("Unknown hierarchy or physical cell")
        result["cell"] = dict(zip(("name", "type", "site", "bel"), found))
    if prefix:
        result["ancestors"] = [links[p] for p in _ancestors(prefix) if p in links and matches(links[p])][:limit]
    selected = sorted(p for p, link in links.items() if matches(link) and under(p))
    entries = []
    for p in selected[:limit]:
        counts = Counter()
        for group, values in groups.items():
            if group == p or group.startswith(p+"/"):
                counts.update(values)
        entries.append(dict(links[p], inclusive_resources=dict(counts)))
    return dict(result, instances=len(selected), entries=entries)
