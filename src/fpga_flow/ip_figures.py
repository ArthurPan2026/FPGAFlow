"""Read-only checks of figures linked by an IP's Markdown guides."""
from __future__ import annotations

import base64
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path, PureWindowsPath
import re
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET
import zlib


def _images(markdown: str):
    """Handle inline images and Markdown references, ignoring code examples."""
    prose = []
    fence = ""
    for line in markdown.splitlines():
        if fence:
            if line.strip().rstrip(fence[0]) == "" and len(line.strip()) >= len(fence):
                fence = ""
        elif match := re.match(r"^ {0,3}(\x60{3,}|~{3,})", line):
            fence = match[1]
        elif not line.startswith(("    ", "\t")):
            prose.append(re.sub(r"(\x60+).*?\1", "", line))
    doc = re.sub(r"<!--.*?-->", "", "\n".join(prose), flags=re.S)
    refs = {name.casefold(): url.strip("<>") for name, url in
            re.findall(r"^ *\[([^\]\n]+)\]:\s*(<[^>]+>|\S+)", doc, re.M)}
    for match in re.finditer(
        r'(?<!\\)!\[([^\]\n]*)\](?:\(\s*(<[^>]*>|(?:[^\s()<>]|\([^()\s]*\))*)'
        r'''(?:\s+["'][^\n]*?["'])?\s*\)|\[([^\]\n]*)\])?''', doc
    ):
        alt, dest, ref = match.groups()
        if dest is not None:
            yield alt, dest.strip("<>")
        elif (ref or alt).casefold() in refs:
            yield alt, refs[(ref or alt).casefold()]


def _inside(root: Path, path: Path) -> Path:
    path = path.resolve()
    if not path.is_relative_to(root):
        raise ValueError("path outside the project")
    return path


def _xml(raw: bytes) -> ET.Element:
    text = raw.decode("utf-8-sig")
    if "<!ENTITY" in text:
        raise ValueError("XML entities are not supported")
    return ET.fromstring(text)


def _px(s: str) -> float | None:
    match = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)(px|pt)?", s.strip())
    if match:
        size = float(match[1]) * (4 / 3 if match[2] == "pt" else 1)
        if size > 0 and math.isfinite(size):
            return size
    return None


def _svg(svg, width, warnings):
    if svg.tag.split("}")[-1] != "svg":
        raise ValueError("expected an SVG document")
    view = re.split(r"[,\s]+", svg.get("viewBox", "").strip())
    natural = _px(svg.get("width", ""))
    units = _px(view[2]) if len(view) == 4 else natural
    ratio = min(natural or width, width) / units if units else None
    groups = set()
    labels = defaultdict(list)
    sizes = []
    # WaveDrom declares its default text size and heading sizes in a stylesheet.
    css = {}
    for style in svg.findall(".//{*}style"):
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", style.text or ""):
            if match := re.search(r"(?:^|;)\s*font-size\s*:\s*([^;]+)", body):
                css[selector.strip()] = _px(match[1])
    stack = [(svg, "", None, ratio)]
    while stack:
        el, cell, size, scale = stack.pop()
        tag = el.tag.split("}")[-1]
        if tag in ("defs", "metadata"):
            continue
        if tag == "script" or any(k.lower().startswith("on") for k in el.attrib):
            raise ValueError("active SVG content")
        if tag == "foreignObject":
            warnings.append("HTML labels need a portable export and visual review")
        if tag == "image":
            warnings.append("review embedded image resolution and text readability")
        if cell := el.get("data-cell-id", cell):
            groups.add(cell)
        size = css.get(tag, size)
        for cls in el.get("class", "").split():
            size = css.get("." + cls, size)
        font = re.search(r"(?:^|;)\s*font-size\s*:\s*([^;]+)", el.get("style", ""))
        if font or "font-size" in el.attrib:
            size = _px(font[1] if font else el.get("font-size"))
        for action, args in re.findall(r"(\w+)\(([^)]+)\)", el.get("transform", "")):
            if scale is None or action in ("translate", "rotate"):
                continue
            values = [float(n) for n in re.split(r"[,\s]+", args.strip())]
            if action == "scale" and len(values) in (1, 2):
                scale *= abs(values[-1])
            elif action == "matrix" and len(values) == 6:
                scale *= math.hypot(values[2], values[3])
            else:
                scale = None
        if tag == "text":
            label = "".join(el.itertext()).strip()
            if label:
                labels[cell].append(label)
        if tag in ("text", "tspan"):
            if size and scale and math.isfinite(size * scale):
                sizes.append(size * scale)
            else:
                warnings.append("cannot estimate all font sizes, inspect final rendering")
        stack.extend((child, cell, size, scale) for child in reversed(el))
    if not labels:
        warnings.append("no native SVG text, check accessibility and labels")
    if sizes and min(sizes) < 12:
        warnings.append(f"estimated minimum font {min(sizes):.1f}px at {width}px, review below 12px")
    return groups, labels, round(min(sizes), 2) if sizes else None, bool(svg.findall(".//{*}foreignObject"))


def _compact(text: str) -> str:
    return "".join(text.split())


def _drawio(raw, groups, rendered, warnings, rich_text):
    diagram = _xml(raw)
    pages = list(diagram.iter("diagram"))
    if len(pages) > 1:
        warnings.append("multi-page Draw.io source requires manual page selection")
        return None
    if pages and not len(pages[0]) and pages[0].text:
        # diagrams.net stores a deflated URL-encoded graph in compressed files.
        stream = zlib.decompressobj(-15)
        payload = stream.decompress(base64.b64decode(pages[0].text), 16 * 1024 * 1024)
        if not stream.eof:
            raise ValueError("truncated or oversized Draw.io graph")
        diagram = _xml(unquote(payload).encode())
    cells = {}
    for parent in diagram.iter():
        for cell in parent.findall("mxCell"):
            key = cell.get("id") or parent.get("id")
            if not key or key in cells:
                raise ValueError(f"missing or duplicate Draw.io ID {key!r}")
            cells[key] = cell, cell.get("value", parent.get("label", ""))
    if not cells:
        raise ValueError("no Draw.io cells")
    edges, tokens, labels = {}, {}, {}
    for key, (cell, value) in cells.items():
        src, dst = cell.get("source"), cell.get("target")
        for ref in (src, dst, cell.get("parent")):
            if ref is not None and ref not in cells:
                raise ValueError(f"dangling Draw.io reference {key} -> {ref}")
        if cell.get("visible") == "0":
            continue
        if cell.get("edge") == "1":
            if src and dst:
                style = dict(re.findall(r"(\w+)=([^;]+)", cell.get("style", "")))
                edges[key] = (src, dst, style.get("startArrow", "none") != "none",
                              style.get("endArrow", "classic") != "none")
            elif src or dst:
                warnings.append(f"check partially anchored connector {key}")
            # Free-standing decorations have no graph endpoints.
        if value.strip():
            if re.search(r"<(?:div|span|font|b|i|br|p)\b", value, re.I):
                warnings.append("rich text labels need manual comparison")
                rich_text = True
                continue
            labels[key] = value
            tokens[key] = sorted(re.findall(r"[A-Za-z]\w*_[A-Za-z0-9]\w*", value, re.ASCII))
    if groups and not rich_text:
        for key, label in labels.items():
            if _compact(label) != _compact("".join(rendered.get(key, []))):
                raise ValueError(f"stale SVG label at Draw.io cell {key}")
        for key in rendered:
            if key and key not in cells:
                raise ValueError(f"obsolete SVG label at Draw.io cell {key}")
        missing = edges.keys() - groups
        if missing:
            raise ValueError(f"missing SVG connector {sorted(missing)[0]}")
    else:
        warnings.append("no reliable SVG cell IDs, review label placement and connectors")
        expected = Counter(_compact(line) for text in labels.values() for line in text.splitlines() if line.strip())
        actual = Counter(_compact(line) for lines in rendered.values() for line in lines)
        if not rich_text and expected and actual != expected:
            raise ValueError("stale SVG labels")
    if len(edges) >= 8 and not re.search(r"legend|图例|实线|虚线|dashed|solid", " ".join(labels.values()), re.I):
        warnings.append("check whether this diagram needs a legend or a separate view")
    return edges, {k: v for k, v in tokens.items() if v}


def _waves(doc, rendered, warnings, bound):
    if not isinstance(doc, dict) or not isinstance(doc.get("signal"), list):
        raise ValueError("expected WaveDrom JSON with a signal array")
    rows = []
    names = set()
    pending = list(reversed(doc["signal"]))
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(reversed(item[1:] if item and isinstance(item[0], str) else item))
        elif isinstance(item, dict):
            if isinstance(item.get("name"), str) and item["name"].strip():
                names.add(_compact(item["name"]))
            rows.append(tuple(item.get(k) for k in ("wave", "node", "phase", "period")))
        else:
            raise ValueError("invalid WaveDrom signal")
    actual = {_compact(line) for lines in rendered.values() for line in lines}
    if actual and names - actual:
        raise ValueError(f"missing WaveDrom SVG signal {sorted(names - actual)[0]}")
    if not bound:
        warnings.append("unbound WaveDrom export, verify timing and data against the source")
    return rows, sorted(names)


def _inspect(root, path, display_width, warnings):
    info = {"path": path.relative_to(root).as_posix(), "source": None, "min_font_px": None}
    if path.suffix.lower() != ".svg":
        return info, None
    svg = _xml(path.read_bytes())
    groups, labels, info["min_font_px"], rich_text = _svg(svg, display_width, warnings)
    candidates = [path.with_suffix(s) for s in (".drawio", ".wave.json", ".wavedrom.json", ".json")]
    sources = [_inside(root, p) for p in candidates if p.is_file()]
    if not sources:
        warnings.append("no adjacent editable source, confirm generation method")
        return info, None
    if len(sources) > 1:
        warnings.append("multiple adjacent sources, review selected source")
    source = sources[0]
    info["source"] = source.relative_to(root).as_posix()
    raw = source.read_bytes()
    digest = svg.get("data-source-sha256")
    if digest is not None and digest != hashlib.sha256(raw).hexdigest():
        raise ValueError("stale SVG source SHA-256")
    if source.suffix == ".drawio":
        return info, _drawio(raw, groups, labels, warnings, rich_text)
    doc = json.loads(raw)
    if source == path.with_suffix(".json") and (not isinstance(doc, dict) or "signal" not in doc):
        warnings.append("no recognized editable source, check adjacent JSON manually")
        info["source"] = None
        return info, None
    return info, _waves(doc, labels, warnings, digest is not None)


def check_figures(root: Path, sources: list[Path], *, display_width: int = 910) -> dict:
    """Return deterministic diagnostics. A rendering estimate is not a visual review."""
    root = root.resolve()
    errors, warnings, figures = [], [], []
    paths = set()
    for source in sources:
        try:
            md = _inside(root, source).read_text(encoding="utf-8-sig")
        except (OSError, ValueError) as exc:
            errors.append(f"{source.name}: {exc}")
            continue
        for alt, url in _images(md):
            if not alt.strip():
                warnings.append(f"{source.name}: missing image description for {url}")
            try:
                parsed = urlsplit(url)
                name = unquote(parsed.path)
                if parsed.scheme in ("http", "https") or parsed.netloc:
                    warnings.append(f"{source.name}: remote image unavailable offline")
                    continue
                if parsed.scheme or Path(name).is_absolute() or PureWindowsPath(name).anchor:
                    raise ValueError("expected a relative image path")
                path = _inside(root, source.parent / name)
                if not path.is_file():
                    raise ValueError("missing image")
                paths.add(path)
            except (ValueError, OSError) as exc:
                errors.append(f"{source.name}: {url}: {exc}")
    graphs = {}
    for path in sorted(paths):
        local = []
        name = path.relative_to(root).as_posix()
        try:
            info, graph = _inspect(root, path, display_width, local)
            figures.append(info)
            if graph is not None:
                key = re.sub(r"\.(?:zh-CN|en)\.svg$", ".svg", name)
                if key in graphs:
                    other = graphs[key]
                    if graph[0] != other[0]:
                        errors.append(f"{name}: bilingual topology or waveform mismatch")
                    if (isinstance(graph[1], dict) and isinstance(other[1], dict)
                            and graph[1] != other[1] and sorted(graph[1].values()) == sorted(other[1].values())):
                        errors.append(f"{name}: bilingual signal identifiers moved between objects")
                    elif graph[1] != other[1]:
                        warnings.append(f"{name}: compare bilingual signal identifiers per object")
                graphs[key] = graph
        except (ET.ParseError, OSError, ValueError, zlib.error, RecursionError) as exc:
            errors.append(f"{name}: {exc}")
        warnings.extend(f"{name}: {message}" for message in dict.fromkeys(local))
    return {"errors": errors, "warnings": warnings, "figures": figures}
