"""Pin paired IP releases and materialize immutable, relocatable installations."""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .locking import ProjectRunLock
from .workspace_dag import (_atomic_json, _extract_prefix, _safe_member, _sha_file,
                            tree_hash, verify_release)

CATALOG = Path(__file__).with_name("catalog")
CATALOG_FILES = (
    "EmbeddedAudioIP-0.2.0.toml",
    "EmbeddedAudioIP.toml",
    "EmbeddedVideoIP.toml",
)


def require(value, message):
    if not value:
        raise ValueError(message)


def read_spec(path):
    spec = tomllib.loads(path.read_text(encoding="utf-8"))
    for field in ("name", "version", "ip_asset", "ps_asset", "vivado"):
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", spec[field]), f"Invalid {field}")
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", spec["repository"]), "Invalid repository")
    require(re.fullmatch(r"[\w.-]+(:[\w.-]+){3}", spec["expected_vlnv"]), "Invalid VLNV")
    for field in ("ip_prefix", "ps_prefix", "component_xml_path"):
        _safe_member(spec[field])
    for field, choices in spec.get("parameters", {}).items():
        require(re.fullmatch(r"[A-Z][A-Z0-9_]*", field) and isinstance(choices, list)
                and choices and all(type(x) is int for x in choices), f"Invalid parameter {field}")
    return spec


def _catalog_specs():
    """Only reviewed entries are shared. Consumer manifests never enter this index."""
    seen = set()
    for filename in CATALOG_FILES:
        path = CATALOG / filename
        require(not path.is_symlink(), f"Linked catalog entry: {filename}")
        spec = pin(read_spec(path))
        name, version = spec["name"], spec["version"]
        key = name, version
        require(filename in (f"{name}.toml", f"{name}-{version}.toml"),
                f"Catalog identity mismatch: {filename}")
        require(key not in seen, f"Duplicate catalog release: {filename}")
        seen.add(key)
        yield filename == f"{name}.toml", spec


def releases():
    return {(s["name"], s["version"]): s for _, s in _catalog_specs()}


def catalog():
    return {s["name"]: s for current, s in _catalog_specs() if current}


def fetch(spec, directory, offline, local=None):
    directory.mkdir(parents=True, exist_ok=True)
    for key in ("ip", "ps"):
        expected = spec[key + "_hash"]
        require(re.fullmatch("[0-9a-f]{64}", expected), "Invalid archive digest")
        target = directory / spec[key + "_asset"]
        if target.exists():
            require(_sha_file(target) == expected, f"Corrupt cache entry {target}")
            continue
        if local:
            stream = (local / target.name).open("rb")
        else:
            require(not offline, f"Offline cache miss for {target.name}")
            url = f"https://github.com/{spec['repository']}/releases/download/v{spec['version']}/{target.name}"
            stream = urllib.request.urlopen(url, timeout=60)
        with stream, tempfile.TemporaryDirectory(dir=directory) as tmp:
            part = Path(tmp) / "download"
            with part.open("xb") as out:
                shutil.copyfileobj(stream, out)
            require(_sha_file(part) == expected, f"SHA-256 mismatch for {target.name}")
            part.replace(target)


def pin(spec, local=None):
    spec = dict(spec)
    if local:
        sums = {}
        for line in (local / "SHA256SUMS").read_text(encoding="ascii").splitlines():
            digest, filename = line.split()
            require(filename not in sums, "Duplicate asset")
            sums[filename] = digest
        for key in ("ip", "ps"):
            digest = sums[spec[key + "_asset"]]
            require(spec.get(key + "_hash", digest) == digest, "Catalog checksum mismatch")
            spec[key + "_hash"] = digest
    for key in ("ip_hash", "ps_hash"):
        require(re.fullmatch("[a-f0-9]{64}", spec.get(key, "")), "Provide local packages with SHA256SUMS")
    return spec


def install(spec, state, offline, local=None):
    ident = spec["ip_hash"] + "-" + spec["ps_hash"]
    cache = state / "cache" / ident
    final = state / "packages" / ident
    fetch(spec, cache, offline, local)
    with tempfile.TemporaryDirectory(dir=state) as temp:
        root = Path(temp)
        sums = root / "SHA256SUMS"
        sums.write_text("".join(spec[k+"_hash"] + "  " + spec[k+"_asset"] + "\n"
                                for k in ("ip", "ps")), encoding="ascii")
        pair = verify_release(spec, spec["version"], cache / spec["ip_asset"],
                              cache / spec["ps_asset"], sums)
        metadata = pair["ip"]["metadata"]
        require(metadata["vivado_version"] == spec["vivado"], "Vivado version mismatch")
        require(pair["ps"]["metadata"].get("vlnv", pair["vlnv"]) == pair["vlnv"], "PS VLNV mismatch")
        dest = root / "pair"
        for key in ("ip", "ps"):
            _extract_prefix(pair[key]["path"], pair[key]["prefix"], dest / key)
        for include in spec.get("includes", []):
            path = (dest / "ps" / include).resolve()
            require(path.is_relative_to((dest / "ps").resolve()) and path.is_dir(), "Invalid driver include")
        digest = tree_hash(dest)
        if final.exists():
            require(tree_hash(final) == digest, f"Local edits in {final}")
        else:
            final.parent.mkdir(exist_ok=True)
            dest.rename(final)
        return dict(spec=spec, tree=digest, source=metadata["source_commit"],
                    canonical_source_sha256=metadata["canonical_source_sha256"])


def options(spec, settings):
    choices = spec.get("parameters", {})
    require(not settings.keys() - choices.keys(), "Unknown parameter")
    values = {k: settings.get(k, v[0]) for k, v in choices.items()}
    for k, v in values.items():
        require(re.fullmatch("[A-Z][A-Z0-9_]*", k), "Invalid parameter name")
        require(type(v) is int and v in choices[k], f"Unsupported {k}={v}")
    return values


def validate_set(entries):
    names = set()
    for name, entry in entries.items():
        spec = entry["spec"]
        require(name == spec["name"] and name.casefold() not in names, "Duplicate IP name")
        names.add(name.casefold())
        require(options(spec, entry["settings"]) == entry["settings"], "Missing locked setting")
    from . import pcm_adapter
    pcm_adapter.validate(entries)
    require(len({x["spec"]["vivado"] for x in entries.values()}) <= 1, "Mixed Vivado versions")
    require(len({x["spec"]["expected_vlnv"] for x in entries.values()}) == len(entries),
            "Duplicate VLNV")


def load_lock(root):
    path = root / "fpga-flow.lock"
    if not path.exists():
        return {"schema": 1, "packages": {}, "previous": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    require(data["schema"] == 1, "Unsupported lock schema")
    catalog_entries = releases()
    for group in ("packages", "previous"):
        for name, entry in data[group].items():
            if entry is None and group == "previous":
                continue
            spec = pin(entry["spec"])
            known = catalog_entries.get((name, spec["version"]))
            if known:
                require(spec == known, "Pinned release differs from catalog")
            require(name == spec["name"] and re.fullmatch(r"[A-Za-z0-9_.-]+", name), "Invalid lock name")
            for key in ("ip_asset", "ps_asset"):
                require(re.fullmatch(r"[\w][\w.+-]*", spec[key]), "Invalid asset")
            require(re.fullmatch(r"[\w.-]+/[\w.-]+", spec["repository"]) and
                    re.fullmatch(r"[\w][\w.+-]*", spec["version"]), "Invalid origin")
    return data


def package_dir(root, spec):
    return root / ".fpga-flow-ip/packages" / (spec["ip_hash"] + "-" + spec["ps_hash"])


def validate(root, entries):
    validate_set(entries)
    for entry in entries.values():
        path = package_dir(root, entry["spec"])
        require(tree_hash(path) == entry["tree"], f"Modified installation {path}")
    return {"status": "passed", "packages": sorted(entries)}


def apply(root, action, requests=(), *, offline=False, custom=None, local=None, settings=None):
    root = Path(root).resolve(strict=True)
    state = root / ".fpga-flow-ip"
    require(not state.is_symlink(), "Invalid state path")
    with ProjectRunLock(state / "install.lock", action=action):
        data = load_lock(root)
        active = data["packages"]
        if action == "validate":
            require(active, "No locked packages")
            return validate(root, active)
        if action != "sync" and active:
            validate(root, active)
        manifest = root / "fpga-ip.toml"
        if action == "sync" and manifest.is_file():
            declared = tomllib.loads(manifest.read_text(encoding="utf-8"))
            require(set(declared) == {"dependencies"} and declared["dependencies"],
                    "Expected [dependencies.NAME] in fpga-ip.toml")
            registry = catalog()
            for name, item in declared["dependencies"].items():
                require(isinstance(item, dict) and set(item) <= {"version", "parameters"}
                        and isinstance(item.get("parameters", {}), dict), f"Invalid declaration for {name}")
                spec = active[name]["spec"] if name in active else releases()[name, item["version"]]
                require(item.get("version") == spec["version"], f"Review version for {name} before sync")
                selected = options(spec, item.get("parameters", {}))
                if name in active:
                    require(active[name]["settings"] == selected, f"Review settings for {name} before sync")
                    continue
                entry = install(spec, state, offline)
                entry["settings"] = selected
                active[name] = entry
                data["previous"][name] = None
            require(set(active) == set(declared["dependencies"]), "Review undeclared packages in lock")
        if action == "sync":
            require(active, "No locked packages")
            for entry in active.values():
                require(install(entry["spec"], state, offline) == {k: v for k, v in entry.items()
                        if k != "settings"}, "Lock differs from installed content")
            result = validate(root, active)
            if manifest.is_file():
                _atomic_json(root / "fpga-flow.lock", data)
            return result
        registry = catalog()
        if custom:
            spec = read_spec(custom)
            known = releases().get((spec["name"], spec["version"]))
            if known:
                require(pin(spec, local) == known, "Pinned release differs from catalog")
            registry = {spec["name"]: spec}
        require(requests, "Select an IP")
        for request in requests:
            name, _, version = request.partition("@")
            old = active.get(name)
            if action == "rollback":
                require(name in data["previous"], "No previous state")
                prior = data["previous"].pop(name)
                if prior:
                    active[name] = prior
                    data["previous"][name] = None
                else:
                    active.pop(name)
                continue
            require(name in registry, f"Unknown IP {name}")
            selected = releases()[name, version] if version and not custom else registry[name]
            spec = pin(selected, local)
            require(not version or spec["version"] == version, "Version absent from selected catalog")
            if old and old["spec"] != spec:
                require(action == "update", f"Use update to replace {name}")
                require(old["spec"]["expected_vlnv"] == spec["expected_vlnv"],
                        "VLNV changed. Review wiring and migrate in a new project.")
            params = dict(old["settings"] if old else {})
            params.update((settings or {}).get(name, {}))
            new = install(spec, state, offline, local)
            new["settings"] = options(spec, params)
            if old != new:
                data["previous"][name] = old
                active[name] = new
        result = validate(root, active)
        _atomic_json(root / "fpga-flow.lock", data)
        return result

def integration(root, entries):
    from . import pcm_adapter
    validate(root, entries)
    require(entries, "No locked packages")
    lines = ["set base [file dirname [file normalize [info script]]]",
             "set repos [get_property ip_repo_paths [current_project]]"]
    cells, drivers, ports = [], {}, {}
    for index, (name, item) in enumerate(sorted(entries.items())):
        spec = item["spec"]
        ident = package_dir(root, spec).name
        vlnv = spec["expected_vlnv"]
        require(re.fullmatch(r"[\w.-]+(:[\w.-]+){3}", vlnv), "Invalid VLNV")
        folder = package_dir(root, spec)
        component = folder / "ip" / Path(spec["component_xml_path"]).relative_to(spec["ip_prefix"])
        xml = ET.parse(component)
        params = {p.findtext("{*}name") for p in xml.findall("{*}parameters/{*}parameter")}
        values = item["settings"]
        require(values.keys() <= params, f"Unavailable parameters on {name}")
        lines.append(f"lappend repos [file join $base packages {ident} ip ip_repo]")
        cell = "flow_ip_" + str(index)
        cells.append(f"create_bd_cell -type ip -vlnv {vlnv} {cell}")
        if values:
            props = " ".join(f"CONFIG.{key} {{{value}}}" for key, value in sorted(values.items())
                             if not ("receiver" in spec and key == "DVI_ONLY" and value))
            cells.append(f"set_property -dict [list {props}] [get_bd_cells {cell}]")
            if "receiver" in spec and values["DVI_ONLY"]:
                # Set the audio flag before DVI disables that XGUI control.
                cells.append(f"set_property CONFIG.DVI_ONLY 1 [get_bd_cells {cell}]")
        endpoint = pcm_adapter.endpoint(spec, values)
        role = endpoint.get("role")
        if role in ("pcm_monitor", "pcm_sink", "pcm_source"):
            require(role not in ports, "Ambiguous PCM connection")
            port = endpoint["pcm_port"]
            require(re.fullmatch(r"\w+", port), "Invalid PCM port")
            clock = endpoint["pcm_clock"]
            require(re.fullmatch(r"\w+", clock), "Invalid PCM clock")
            ports[role] = (cell, port, clock)
        drivers[name] = {"cell": cell, "vlnv": vlnv,
                         "includes": [(folder / "ps" / p).relative_to(root).as_posix()
                                      for p in spec.get("includes", [])],
                         "sources": sorted(p.relative_to(root).as_posix() for p in (folder / "ps").rglob("*.c"))}
        if "receiver" in spec:
            enabled = bool(values["ENABLE_HDMI_AUDIO"] and not values["DVI_ONLY"])
            drivers[name]["interfaces"] = {
                "direction": "rx" if values["DIRECTION"] else "tx",
                "video": {k: endpoint[k] for k in ("video_port", "video_role", "video_clock", "ref_clock_hz")},
                "pcm": dict(role=role, port=port, clock=clock,
                            rate_hz=None if values["DIRECTION"] else values["AUDIO_SAMPLE_RATE_HZ"]) if enabled else None,
            }
    lines.extend(["set_property ip_repo_paths [lsort -unique $repos] [current_project]",
                  "update_ip_catalog", *cells])
    pcm_adapter.connect(ports, lines)
    lines.append("save_bd_design")
    return "\n".join(lines) + "\n", drivers


def parse_args(sub):
    parser = sub.add_parser("ip", help="Develop and verify IP cores or install pinned packages")
    parser.add_argument("operation", choices=("list", "info", "add", "update", "rollback",
                                               "validate", "sync", "outdated", "generate",
                                               "init", "inspect", "review", "analyze", "acceptance", "delivery", "docs"))
    parser.add_argument("--template", choices=("axis-async-bridge", "axi4-lite-peripheral"))
    parser.add_argument("--apply", action="store_true", help="Create the IP in its own Git repository on main")
    parser.add_argument("names", nargs="*")
    parser.add_argument("--root", type=Path, help="IP directory. init defaults to a sibling of the current checkout")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--local", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--set", action="append", default=[], metavar="IP.PARAM=VALUE")
    parser.add_argument("--json", action="store_true", dest="json_output")


def execute(args):
    root = (args.root or (Path(args.project).parent if args.project else Path.cwd())).resolve(strict=True)
    op, names = args.operation, args.names
    if op == "list":
        return catalog()
    if op == "info":
        require(len(names) == 1, "Select one IP")
        return catalog()[names[0]]
    if op in ("outdated", "generate"):
        entries = load_lock(root)["packages"]
        if op == "outdated":
            registry = catalog()
            return {k: {"locked": v["spec"]["version"], "catalog": registry[k]["version"]}
                    for k, v in entries.items() if k in registry and
                    v["spec"]["version"] != registry[k]["version"]}
        tcl, drivers = integration(root, entries)
        state = root / ".fpga-flow-ip"
        with ProjectRunLock(state / "install.lock", action=op):
            require(entries == load_lock(root)["packages"], "Lock changed. Retry generation.")
            _atomic_json(state / "drivers.json", drivers)
            with tempfile.TemporaryDirectory(dir=state) as tmp:
                path = Path(tmp) / "integrate.tcl"
                path.write_text(tcl, encoding="utf-8")
                path.replace(state / path.name)
        return {"tcl": str(state / "integrate.tcl"), "drivers": drivers}
    settings = {}
    for override in args.set:
        key, value = override.split("=")
        name, key = key.rsplit(".", 1)
        require(name in [n.partition("@")[0] for n in names], "Parameter for unselected IP")
        settings.setdefault(name, {})[key] = int(value)
    return apply(root, op, names, offline=args.offline, local=args.local, custom=args.manifest,
                 settings=settings)
