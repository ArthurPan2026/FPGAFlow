"""Explicit DCP indexing and cached, bounded physical queries for agents."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile

from .fingerprint import _safe_relative, sha256_file, sha256_json
from .physical_data import dump, rows, summarize

HERE = Path(__file__).parent
VIEWS = ("summary", "hierarchy", "cells", "memory", "regions", "fanout", "paths", "compare", "map")
DATA = ("cells.tsv", "memory.json", "groups.json", "regions.json", "paths.json", "fanout.jsonl",
        "utilization.rpt", "timing_summary.rpt", "extract.log", "java.log", "leaves.tsv")


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("Expected a lowercase SHA-256 identifier")
    return value


def _object(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid {path.name}")
    return data


def identify(root, checkpoint, *, state=None, sha256=None, part=None, top=None):
    """Bind to an exact snapshot. A state declaration is not a fresh source audit."""
    source = {}
    if state:
        record = _object(_safe_relative(root, state, must_exist=True))
        entries = record.get("checkpoints")
        entry = entries.get(checkpoint) if isinstance(entries, dict) else None
        if (record.get("schema_version") != 1 or not isinstance(entry, dict)
                or not isinstance(entry.get("path"), str) or not isinstance(entry.get("size"), int)):
            raise ValueError("Missing or invalid checkpoint state entry")
        if sha256 and sha256 != entry.get("sha256"):
            raise ValueError("State conflicts with requested digest")
        sha256 = entry.get("sha256")
        source = {"slot": checkpoint, "design_fingerprint": _digest(record.get("design_fingerprint"))}
        checkpoint = entry["path"]
    path = _safe_relative(root, checkpoint, must_exist=True)
    if (path.suffix.lower() != ".dcp" or not path.is_file() or
            (state and path.stat().st_size != entry["size"]) or sha256_file(path) != _digest(sha256)):
        raise ValueError("Checkpoint file, size or SHA-256 mismatch")
    try:
        with zipfile.ZipFile(path) as archive:
            meta = [f for f in archive.infolist() if f.filename == "dcp.xml"]
            if len(meta) != 1 or meta[0].file_size > 4_000_000:
                raise ValueError("Missing, duplicate or oversized dcp.xml")
            xml = ET.fromstring(archive.read(meta[0]))
    except (zipfile.BadZipFile, ET.ParseError, RuntimeError) as exc:
        raise ValueError("Unreadable checkpoint metadata") from exc
    def field(tag):
        nodes = xml.findall(tag)
        if len(nodes) != 1 or not nodes[0].get("Name"):
            raise ValueError(f"Invalid checkpoint {tag}")
        return nodes[0].get("Name")
    version = re.search(r"Vivado v(\d+\.\d+(?:\.\d+)?)\b", field("PRODUCT"))
    if xml.tag != "Checkpoint" or not version or (state and record.get("vivado_version") != version[1]):
        raise ValueError("Checkpoint version mismatch")
    if (part and part != field("Part")) or (top and top != field("Top")):
        raise ValueError("Unexpected device or top")
    if not field("Part").lower().startswith(("xc7", "xa7", "xq7")):
        raise ValueError("Physical slot accounting currently supports 7-series devices only")
    return path, {**source, "file": path.relative_to(root).as_posix(), "sha256": sha256,
                  "part": field("Part"), "top": field("Top"), "vivado": version[1]}


def _tools(provider):
    def resolve(key, fallback):
        path = shutil.which(os.environ.get(key) or fallback)
        if not path:
            raise ValueError(f"Configure {key} to an installed executable")
        return str(Path(path).absolute())
    tools = {"vivado": resolve("FPGA_FLOW_VIVADO", "vivado")}
    if provider == "rapidwright":
        jar = Path(os.environ.get("FPGA_FLOW_RW_JAR", "")).resolve()
        db = Path(os.environ.get("RAPIDWRIGHT_PATH", "")).resolve()
        if not jar.is_file() or not os.environ.get("RAPIDWRIGHT_PATH") or not (db / "data/parts.db").is_file():
            raise ValueError("Configure FPGA_FLOW_RW_JAR and RAPIDWRIGHT_PATH with local device data")
        tools.update(java=resolve("FPGA_FLOW_JAVA", "java"), jar=str(jar), db=str(db))
    elif provider != "vivado":
        raise ValueError("Unknown provider")
    return tools


def _key(identity, tools):
    hashes = {name: sha256_file(HERE / name) for name in
              ("physical.py", "physical_data.py", "advisor.py", "physical.tcl", "Physical.java")}
    for name, path in tools.items():
        if name == "db":
            data = Path(path) / "data"
            # Pin installed device databases, excluding generated wire caches.
            for f in [data / "parts.db", data / "unisim_data.dat", *data.glob("devices/*/*_db.dat")]:
                if f.is_file():
                    hashes[f.relative_to(data).as_posix()] = sha256_file(f)
        else:
            hashes[name] = sha256_file(Path(path))
    return {"schema": 1, "checkpoint": identity, "implementation": hashes, "tool_paths": sha256_json(tools)}


def _run(directory, args, log, marker):
    env = {**os.environ, "TMPDIR": str(directory), "TMP": str(directory), "TEMP": str(directory),
           "RW_AUTO_GENERATE_READABLE_EDIF": "0"}
    with (directory / log).open("wb") as stream:
        with subprocess.Popen(args, cwd=directory, env=env, stdout=stream, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, start_new_session=True) as process:
            try:
                process.wait(timeout=240)
            except subprocess.TimeoutExpired as exc:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                raise ValueError(f"{log} exceeded 240 seconds") from exc
    output = (directory / log).read_text(encoding="utf-8", errors="replace")
    if process.returncode or marker not in output.splitlines():
        raise ValueError(f"{log} failed: {output[-1400:]}")


def _extract(directory, tools, identity):
    mode = "rapidwright" if "jar" in tools else "vivado"
    _run(directory, [tools["vivado"], "-mode", "batch", "-nojournal", "-nolog", "-notrace",
                     "-source", str(HERE / "physical.tcl"), "-tclargs", mode], "extract.log", "FPGA_FLOW_PHYSICAL_DONE")
    backend = mode
    if mode == "rapidwright":
        placed = any(loc.startswith("SLICE") and bel for _, _, loc, bel in rows(directory / "cells.tsv", 4))
        variant = "physical" if placed else "edif"
        _run(directory, [tools["java"], "-Xmx4g", "-XX:ActiveProcessorCount=4", "-cp", tools["jar"],
                         str(HERE / "Physical.java"), variant, identity["top"], identity["part"]],
             "java.log", "FPGA_FLOW_RW_DONE")
        backend += "-" + variant
    summary = summarize(directory, identity, backend)
    warnings = [line[:175] for line in (directory / "extract.log").read_text(errors="replace").splitlines()
                if line.startswith(("WARNING:", "CRITICAL WARNING:", "ERROR:"))]
    return {"backend": backend, "summary": summary, "warnings": warnings[:12], "warning_count": len(warnings)}


def _cache(engine):
    return engine.store._safe_output_path("cache", "physical-v1")


def _load(engine, index_id):
    directory = _cache(engine) / _digest(index_id)
    if directory.is_symlink() or (directory / "index.json").is_symlink():
        raise ValueError("Unsafe physical index")
    info = _object(directory / "index.json")
    if sha256_json(info) != index_id:
        raise ValueError("Physical index digest mismatch")
    base = info["key"]["checkpoint"]
    path = _safe_relative(engine.profile.root, base["file"], must_exist=True)
    if sha256_file(path) != base["sha256"]:
        raise ValueError("Source DCP changed since indexing")
    return directory, info


def _file(directory, info, name):
    f = directory / name
    if name not in DATA or f.is_symlink() or not f.is_file() or sha256_file(f) != info["files"].get(name):
        raise ValueError(f"Missing or modified physical data: {name}")
    return f


def index_checkpoint(engine, checkpoint, *, provider="vivado", **options):
    start = time.monotonic()
    path, identity = identify(engine.profile.root, checkpoint, **options)
    tools = _tools(provider)
    key = _key(identity, tools)
    cache = _cache(engine)
    cache.mkdir(parents=True, exist_ok=True)
    pointer = cache / (sha256_json(key) + ".json")
    if pointer.is_symlink():
        raise ValueError("Unsafe index pointer")
    if pointer.exists():
        index_id = _object(pointer).get("index_id")
        folder, info = _load(engine, index_id)
        if info["key"] != key:
            raise ValueError("Index identity mismatch")
        for name in info["files"]:
            _file(folder, info, name)
        hit = True
    else:
        with tempfile.TemporaryDirectory(prefix="extract-", dir=cache) as workspace:
            work = Path(workspace)
            shutil.copyfile(path, work / "input.dcp")
            if sha256_file(work / "input.dcp") != identity["sha256"]:
                raise ValueError("DCP changed before analysis")
            details = _extract(work, tools, identity)
            if identify(engine.profile.root, checkpoint, **options)[1] != identity or _key(identity, tools) != key:
                raise ValueError("Checkpoint or analyzer changed during indexing")
            result = work / "result"
            result.mkdir()
            files = {}
            for name in DATA:
                f = work / name
                if f.is_file() and not f.is_symlink():
                    files[name] = sha256_file(f)
                    f.rename(result / name)
            info = {"key": key, "files": files, **details}
            index_id = sha256_json(info)
            dump(result, "index.json", info)
            result.rename(cache / index_id)
            dump(work, "lookup.json", {"index_id": index_id})
            (work / "lookup.json").replace(pointer)
        hit = False
    return {"status": "indexed", "provider": info["backend"], "index_id": index_id,
            "cache_hit": hit, "commands_launched": not hit, "elapsed_seconds": round(time.monotonic()-start, 3),
            "source": identity, "summary": info["summary"], "warnings": info["warnings"], "signoff": False}
