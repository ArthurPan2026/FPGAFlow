"""Documentation policy, source review and local publication for IP producers."""
from collections import Counter
from hashlib import sha256
from pathlib import Path, PureWindowsPath
import re
import tempfile
import tomllib
from urllib.parse import unquote, urlsplit


def _path(name):
    if (not isinstance(name, str) or not name or "\\" in name or PureWindowsPath(name).anchor
            or ".." in Path(name).parts or Path(name).as_posix() != name or name == "."):
        raise ValueError(f"Invalid documentation path {name!r}")
    return name


def _file(root, name):
    path = root / _path(name)
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Missing or linked documentation input {name}")
    return path


def policy(raw):
    allowed = {"profile", "languages", "primary_language", "pdf", "embed", "display_width", "rtl", "registers"}
    if not isinstance(raw, dict) or set(raw) - allowed:
        raise ValueError("Unknown documentation fields")
    level = raw.get("profile", "standard")
    if level not in ("minimal", "standard", "professional"):
        raise ValueError("Invalid documentation.profile")
    langs = raw.get("languages", ["en"] if level == "minimal" else ["en", "zh-CN"])
    if (not isinstance(langs, list) or not langs or any(x not in ("en", "zh-CN") for x in langs)
            or len(langs) != len(set(langs))):
        raise ValueError("Expected distinct en or zh-CN documentation.languages")
    primary = raw.get("primary_language", langs[0])
    width = raw.get("display_width", 910)
    pdf = raw.get("pdf", level == "professional")
    embed = raw.get("embed", level == "professional" and pdf)
    if (primary not in langs or type(width) is not int or not 320 <= width <= 4096
            or type(pdf) is not bool or type(embed) is not bool or (embed and not pdf)):
        raise ValueError("Invalid documentation language, display width or PDF policy")
    return dict(profile=level, languages=langs, primary_language=primary, display_width=width,
                pdf=pdf, embed=embed, **{k: _path(raw[k]) for k in ("rtl", "registers") if k in raw})


def _plan(root, data):
    raw = data.get("documentation")
    if raw is None:
        raw = {"profile": "minimal", "languages": ["en", "zh-CN"] if
               (root / "README.zh-CN.md").is_file() else ["en"]}
    spec = policy(raw)
    manuals = {}
    for lang in spec["languages"]:
        suffix = ".zh-CN" if lang == "zh-CN" else ""
        intro = "README" + suffix + ".md"
        guide = intro if spec["profile"] == "minimal" else "docs/product-guide" + suffix + ".md"
        manuals[lang] = dict(intro=intro, source=guide, stem="product-guide" + suffix)
    features = data.get("ip", {}).get("features", {})
    items = ["IP boundary and external dependencies", "clock and reset behavior",
             "first observable transaction", "verification scope and limitations"]
    if features.get("multiple_clocks"):
        items += ["clock relationships and CDC mechanisms", "reset of each domain and in-flight data"]
    if features.get("asynchronous_fifo"):
        items.append("backpressure, capacity and data ownership")
    if spec.get("registers") or features.get("runtime_configuration"):
        items.append("register access, concurrent updates and software sequence")
    return dict(status="pass", policy=spec, manuals=manuals, required_topics=items,
                title=data["project"]["name"], version=data["project"].get("version", ""))


def _ports(root, spec, top):
    if "rtl" not in spec:
        return {}
    text = _file(root, spec["rtl"]).read_text(encoding="utf-8")
    text = re.sub(r"//[^\n]*|/\*.*?\*/|\(\*.*?\*\)", "", text, flags=re.S)
    match = re.search(r"\bmodule\s+" + re.escape(top) + r"\s*\((.*?)\)\s*;", text, re.S)
    if not match:
        raise ValueError("Documentation RTL check requires a fixed-width ANSI top module")
    result = {}
    for port in match[1].split(","):
        m = re.fullmatch(r"\s*(input|output|inout)\s+(?:(?:wire|reg|logic|signed)\s+)*"
                         r"(?:\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*)?(\w+)\s*", port)
        if not m or m[4] in result:
            raise ValueError(f"Unsupported or duplicate port declaration {port.strip()}")
        result[m[4]] = ({"input": "IN", "output": "OUT", "inout": "INOUT"}[m[1]],
                        abs(int(m[2] or 0) - int(m[3] or 0)) + 1)
    return result


def _registers(root, spec):
    if "registers" not in spec:
        return {}
    entries = tomllib.loads(_file(root, spec["registers"]).read_text(encoding="utf-8")).get("register")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Expected [[register]] entries")
    result = {}
    for row in entries:
        name, offset, access, reset = (row[k] for k in ("name", "offset", "access", "reset"))
        if (not re.fullmatch(r"\w+", name) or name in result or type(offset) is not int or offset < 0
                or type(reset) is not int or reset < 0 or not re.fullmatch(r"[A-Z0-9]+", access)
                or offset in {v[0] for v in result.values()}):
            raise ValueError(f"Invalid register declaration {name}")
        result[name] = (offset, access, reset)
    return result


def _tables(text, ports, registers):
    actual, rows = {}, {}
    for line in text.splitlines():
        fields = [x.strip().strip("`") for x in line.strip().strip("|").split("|")]
        if len(fields) >= 3 and fields[1] in {"IN", "OUT", "INOUT"}:
            if fields[0] in actual:
                raise ValueError(f"Duplicate port {fields[0]}")
            actual[fields[0]] = (fields[1], int(fields[2]))
        if len(fields) >= 4 and fields[0].startswith("0x") and registers:
            if fields[1] in rows:
                raise ValueError(f"Duplicate register {fields[1]}")
            rows[fields[1]] = (int(fields[0], 0), fields[2], int(fields[3], 0))
    for kind, expected, found in (("port", ports, actual), ("register", registers, rows)):
        if expected and expected != found:
            names = sorted(k for k in set(expected) | set(found) if expected.get(k) != found.get(k))
            raise ValueError(f"Documented {kind} mismatch: {', '.join(names)}")


def _inspect(root, path, plan, errors, warnings):
    name = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8-sig")
    prose = re.sub(r"```.*?```", "", text, flags=re.S)
    if len(re.findall(r"^# \S", prose, re.M)) != 1:
        errors.append(f"{name}: expected one document title")
    if re.search(r"\b(?:TODO|TBD|FIXME|Lorem ipsum)\b|待补充|待填写|此处插入|@NAME@", prose, re.I):
        errors.append(f"{name}: unfinished publication text")
    for i, line in enumerate(prose.splitlines(), 1):
        if re.search(r"大家好|咱们|搞定|随便|非常简单|完美支持|适当延时|开箱即用|"
                     r"\b(?:obviously|super easy|just works|blazing fast)\b|\d(?:MHz|kHz|GHz|ns|ms)\b", line, re.I):
            warnings.append(f"{name}:{i}: review informal phrasing, qualification or SI spacing")
    for link in re.findall(r"(?<!!)\]\(([^\s)]+)", prose):
        u = urlsplit(link)
        if u.scheme in {"http", "https", "mailto"}:
            continue
        relative = unquote(u.path)
        dest = path.parent / relative if relative else path
        if (u.netloc or u.scheme or PureWindowsPath(relative).anchor or "\\" in relative
                or not dest.resolve().is_relative_to(root) or not dest.is_file()):
            errors.append(f"{name}: unresolved or external local link {link}")
        elif u.fragment and dest.suffix == ".md":
            titles = re.findall(r"^#+ (.+)$", dest.read_text(encoding="utf-8"), re.M)
            if unquote(u.fragment) not in {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in titles}:
                errors.append(f"{name}: missing anchor {link}")
    return text


def _check(root, data, plan):
    from .ip_figures import check_figures
    spec = plan["policy"]
    errors, warnings, texts = [], [], {}
    ports = _ports(root, spec, data.get("ip", {}).get("top", ""))
    registers = _registers(root, spec)
    for lang, manual in plan["manuals"].items():
        for key in ("intro", "source"):
            path = _file(root, manual[key])
            if path not in texts:
                texts[path] = _inspect(root, path, plan, errors, warnings)
            if key == "source":
                text = texts[path]
                if spec["profile"] != "minimal":
                    if (not plan["version"] or not re.search(r"(?<![\w.])" + re.escape(plan["version"]) +
                            r"(?!\w|\.\d)", text) or plan["title"] not in text):
                        errors.append(f"{path.name}: product name or version missing")
                    if not re.search(r"[\u4e00-\u9fff]" if lang == "zh-CN" else r"[a-zA-Z]{3}", text):
                        errors.append(f"{path.name}: check document language")
                try:
                    _tables(text, ports, registers)
                except ValueError as exc:
                    errors.append(f"{path.name}: {exc}")
    if len(plan["manuals"]) == 2:
        for key in ("intro", "source"):
            en, zh = (texts[root / plan["manuals"][lang][key]] for lang in ("en", "zh-CN"))
            for pattern in (r"```.*?```", r"0x[0-9a-fA-F]+", r"\d+(?:\.\d+)?\s*(?:MHz|kHz|GHz|ns|ms)(?![A-Za-z])"):
                if Counter(re.findall(pattern, en, re.S)) != Counter(re.findall(pattern, zh, re.S)):
                    errors.append(f"{key}: bilingual mismatch for code, addresses or engineering values")
    result = check_figures(root, list(texts), display_width=spec["display_width"])
    errors.extend(result["errors"])
    warnings.extend(result["warnings"])
    inputs = set(texts)
    for item in result["figures"]:
        inputs.update(root / item[k] for k in ("path", "source") if item.get(k))
    inputs.update(root / spec[k] for k in ("rtl", "registers") if k in spec)
    plan.update(status="blocked" if errors else "pass", errors=sorted(set(errors)),
                warnings=sorted(set(warnings)), figures=result["figures"], ports_checked=len(ports),
                registers_checked=len(registers), inputs={p.relative_to(root).as_posix():
                sha256(p.read_bytes()).hexdigest() for p in sorted(inputs)})


def verify_embedded(paths, report):
    """Verify the local primary PDF and alternate editions in the actual ZIP."""
    from xml.etree import ElementTree
    import zipfile
    candidates = []
    for path in paths:
        if path.suffix.lower() != ".zip":
            continue
        with zipfile.ZipFile(path) as archive:
            members = archive.namelist()
            if "ip_repo/component.xml" not in members:
                continue
            if len(members) != len(set(members)):
                raise ValueError("Ambiguous duplicate IP archive entries")
            core = ElementTree.fromstring(archive.read("ip_repo/component.xml"))
            refs = {n.text for view in core.findall(".//{*}view")
                    if view.findtext("{*}envIdentifier", "").endswith("docs.productguide")
                    for n in view.findall("{*}fileSetRef/{*}localName")}
            names = {n.text for group in core.findall(".//{*}fileSet")
                     if group.findtext("{*}name") in refs for n in group.findall("{*}file/{*}name")}
            digests = {}
            for lang, spec in report["manuals"].items():
                filename = spec["stem"] + ".pdf"
                primary = lang == report["policy"]["primary_language"]
                if primary and "doc/" + filename not in names:
                    raise ValueError("No local Product Guide reference in IP-XACT")
                member = ("ip_repo/doc/" if primary else "docs/") + filename
                if member not in members:
                    raise ValueError(f"Missing guide {member}")
                data = archive.read(member)
                if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
                    raise ValueError(f"Invalid PDF structure {member}")
                digests[member] = sha256(data).hexdigest()
            from .ip_verify import RIGHTS
            if any(name in report["inputs"] and name not in members for name in RIGHTS):
                raise ValueError("Missing template license or notices")
            for name, digest in report["inputs"].items():
                if (name in RIGHTS or name.startswith(("docs/", "README"))) and (
                        name not in members or sha256(archive.read(name)).hexdigest() != digest):
                    raise ValueError(f"Missing or stale packaged documentation {name}")
            candidates.append(digests)
    if len(candidates) != 1:
        raise ValueError("Expected one IP ZIP with an embedded Product Guide")
    return candidates[0]


def run_docs(config, action, *, stage_dir=None):
    if action not in ("plan", "check", "review", "render", "build"):
        raise ValueError("Use ip docs plan, check, review, render or build")
    config = Path(config).resolve(strict=True)
    root = config.parent
    data = tomllib.loads(config.read_text(encoding="utf-8"))
    result = _plan(root, data)
    if action == "plan":
        return result
    _check(root, data, result)
    from .ip_verify import RIGHTS
    for name in RIGHTS:
        if (root / name).exists():
            result["inputs"][name] = sha256(_file(root, name).read_bytes()).hexdigest()
    if action == "review":
        result["manual_review"] = result["required_topics"] + [
            "Compare diagrams with RTL and sampled waveforms",
            "Review captions, terminology, evidence boundaries and rendered pages",
            "Open the primary guide from the final IP repository"]
        result["engineering_signoff"] = "pending"
    if result["errors"] or action in ("check", "review"):
        return result
    from .ip_docs_render import render_guide
    parent = Path(stage_dir) if stage_dir else root / "build/fpga-flow/docs"
    if parent.resolve() != parent or not parent.is_relative_to(root):
        raise ValueError("Documentation output must stay within the project")
    parent.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=action + "-", dir=parent))
    pdf = action == "build" and result["policy"]["pdf"]
    result["outputs"] = {}
    for lang, item in result["manuals"].items():
        path = out / (item["stem"] + (".pdf" if pdf else ".html"))
        render_guide(root / item["source"], root, path, title=result["title"],
                     version=result["version"], language=lang, pdf=pdf)
        result["outputs"][lang] = str(path)
    return result
