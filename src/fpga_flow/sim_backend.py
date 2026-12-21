"""Three-stage simulator adapters, private execution directories, checked immutable outputs."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import tempfile
import time
from uuid import uuid4

from .fingerprint import _safe_relative, sha256_file
from .proof import run_step

STAGES = ("compile", "elaborate", "run")


def commands(root, cfg, name, seed, stage):
    s = cfg["spec"]
    t = cfg["providers"][name]["tools"]
    top = s["top"]
    files = [str(_safe_relative(root, p, must_exist=True)) for p in s["sources"]]
    args = ([s["seed_port"]+"="+str(seed)] if s.get("seed_port") else [])
    args += [f"VECTOR{i}=vector{i}.dat" for i in range(len(cfg["vectors"]))]
    plus = ["+"+v for v in args]
    if name == "iverilog":
        phases = ([[t["iverilog"], "-g2012", "-s", top, "-o", "model.vvp", *files]],
                  [], [[t["vvp"], "model.vvp", *plus]])
    elif name == "verilator":
        phases = ([[t["verilator"], "--cc", "--exe", "--main", "--timing", "--assert", "-Wno-fatal",
                    "--top-module", top, "--prefix", "Vdut", *files]],
                  [[t["make"], "-C", "obj_dir", "-f", "Vdut.mk", "-j1", "Vdut"]],
                  [["./obj_dir/Vdut", *plus, f"+verilator+seed+{seed}"] if seed else ["./obj_dir/Vdut", *plus]])
    elif name == "ghdl":
        linker = []
        runtime = cfg["providers"][name].get("runtime")
        if runtime:
            linker = ["-Wl,"+runtime+"/libc.so.6", "-Wl,"+runtime+"/ld-linux-x86-64.so.2",
                      "-Wl,-Wl,--dynamic-linker="+runtime+"/ld-linux-x86-64.so.2", "-Wl,-Wl,-rpath="+runtime]
        phases = ([[t["ghdl"], "-a", "--std=08", *files]],
                  [[t["ghdl"], "-e", "--std=08", *linker, "-o", "model", top]],
                  [["./model", *["-g"+arg for arg in args], "--assert-level=error"]])
    elif name == "xsim":
        compile_steps = []
        for lang in cfg["languages"]:
            sources = [p for p in files if (Path(p).suffix.lower() in (".vhd",".vhdl")) == (lang=="vhdl")]
            compile_steps.append(([t["xvhdl"], "--2008"] if lang=="vhdl" else [t["xvlog"], "-sv"]) + sources)
        libs = ["-timescale", "1ns/1ps"] if "sv" in cfg["languages"] else []
        if cfg["vendor"]:
            glbl = Path(t["xvlog"]).resolve().parents[1]/"data/verilog/src/glbl.v" if "xvlog" in t else None
            libs += [arg for lib in cfg["providers"][name].get("libraries", ["xpm", "unisims_ver",
                    "unimacro_ver", "secureip"]) for arg in ("-L", lib)]
            if glbl:
                compile_steps.append([t["xvlog"], str(glbl)])
                libs.append("glbl")
        phases = (compile_steps, [[t["xelab"], "--mt", "off", top, *libs, "-s", "flow_model"]],
                  [[t["xsim"], "flow_model", "-runall", *[v for arg in args for v in ("-testplusarg",arg)]]])
    else:
        raise ValueError("Unknown simulator")
    return phases[STAGES.index(stage)]


def _hashes(work):
    result = {}
    for path in work.rglob("*"):
        if path.is_symlink():
            raise ValueError("Symlink in simulator payload")
        if path.is_file():
            result[path.relative_to(work).as_posix()] = sha256_file(path)
    if not result:
        raise ValueError("Empty simulator artifact")
    return result


def cached(base, stage, key):
    folder = _safe_relative(base, f"cache/{stage}/{key}")
    if not folder.exists():
        return None
    meta = json.loads(_safe_relative(folder, "receipt.json", must_exist=True).read_text())
    work = _safe_relative(folder, "payload", must_exist=True)
    if (not isinstance(meta, dict) or meta.get("stage") != stage or meta.get("key") != key
            or meta.get("files") != _hashes(work)):
        raise ValueError(f"Changed {stage} artifact: {key}")
    return work


def _publish(base, stage, key, payload):
    path = _safe_relative(base, f"cache/{stage}/{key}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        cached(base, stage, key)
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        src = Path(temp)/"new"
        shutil.copytree(payload, src/"payload", symlinks=True)
        meta = {"stage":stage, "key":key, "files":_hashes(src/"payload")}
        (src/"receipt.json").write_text(json.dumps(meta))
        src.rename(path)


def _verify_inputs(root, cfg, backend):
    for field in ("sources","vectors"):
        for p, digest in cfg[field].items():
            if sha256_file(_safe_relative(root,p,must_exist=True)) != digest:
                raise ValueError(f"Changed input {p}")
    tools = cfg["providers"][backend]
    if any(sha256_file(Path(path).resolve()) != tools["digests"][k] for k,path in tools["files"].items()):
        raise ValueError("Simulator tool changed during run")


def _products(work, out, name, stage):
    if stage == "run":
        paths = ["run0.log"]
    elif name == "xsim":
        paths = ["xsim.dir"]
    elif name == "ghdl":
        paths = ["model"] if stage == "elaborate" else ["work-obj08.cf", *[p.name for p in work.glob("*.o")]]
    elif name == "verilator":
        paths = ["obj_dir/Vdut"] if stage == "elaborate" else ["obj_dir"]
    else:
        paths = ["model.vvp"]
    for item in paths:
        f = _safe_relative(work, item, must_exist=True)
        dst = out/item
        dst.parent.mkdir(parents=True,exist_ok=True)
        if f.is_dir():
            shutil.copytree(f, dst, symlinks=True)
        else:
            shutil.copy2(f, dst)


def execute(root, base, cfg, backend, seed, keys, *, fresh=False, cold=False, engine=None,
            deadline=None, queued_at=None):
    start = time.monotonic()
    uid = uuid4().hex
    run = _safe_relative(base, "runs/"+uid)
    run.mkdir(parents=True)
    info = {"id":uid, "backend":backend, "suite":cfg["suite"], "manifest":cfg["manifest"],
            "contract":cfg["contract"], "keys":keys, "seed":seed, "stages":[],
            "status":"failed", "directory":run.relative_to(root).as_posix(), "commands_launched":False}
    info.update(design_id=cfg.get("design_id"), queue_seconds=round(start - (queued_at or start), 6))
    current = None
    failure_kind = "infrastructure"
    try:
        if engine is not None:
            from .sim_history import begin, eligibility
            state = eligibility(engine, keys["run"])
            if not (fresh or cold) and state["status"] in ("unknown", "conflict"):
                info["status"] = "conflict" if state["status"] == "conflict" else "incomplete"
                raise ValueError(f"Simulation cache frozen: {state}")
            fresh |= state["status"] != "eligible"
        _verify_inputs(root,cfg,backend)
        # A complete downstream hit needs no upstream work, even after partial eviction.
        resume = "compile"
        if not cold:
            if not fresh and cached(base, "run", keys["run"]):
                resume = "run"
            elif cached(base, "elaborate", keys["elaborate"]):
                resume = "elaborate"
        for stage, key in keys.items():
            work = run/stage
            step = {"name":stage,"cache_hit":False,"seconds":0,"commands":[]}
            info["stages"].append(step)
            if backend == "iverilog" and stage == "elaborate":
                step["combined_with"] = "compile"
                continue
            if STAGES.index(stage) < STAGES.index(resume):
                step["skipped"] = "downstream-hit"
                continue
            hit = None if cold or (stage=="run" and fresh) else cached(base,stage,key)
            if hit:
                step["cache_hit"] = True
                current = hit
                if stage=="run":
                    work.mkdir()
                    shutil.copy2(hit/"run0.log",work/"run0.log")
                    if cfg["spec"].get("trace"):
                        from .sim_compare import validate_trace
                        with (work/"run0.log").open(errors="replace") as stream:
                            info["trace"] = validate_trace(stream, cfg["spec"]["trace"])
                continue
            if current is None:
                work.mkdir()
            else:
                shutil.copytree(current,work)
            if stage=="run":
                for i, path in enumerate(cfg["vectors"]):
                    shutil.copyfile(root/path,work/f"vector{i}.dat")
            for n, argv in enumerate(commands(root,cfg,backend,seed,stage)):
                if not info["commands_launched"] and engine is not None:
                    begin(engine, keys["run"], uid)
                timeout = cfg["spec"].get("timeout", 120)
                if deadline is not None:
                    timeout = min(timeout, deadline - time.monotonic())
                    if timeout <= 0:
                        raise TimeoutError("Batch deadline exceeded before dispatch")
                info["commands_launched"] = True
                measured = run_step(work, stage+str(n), argv, timeout)
                step["commands"].append(dict(measured, argv=argv))
                step["seconds"] += measured["elapsed_seconds"]
                if measured["exit"] == "timeout" or (isinstance(measured["exit"], int)
                        and (measured["exit"] < 0 or measured["exit"] in (130, 137, 143))):
                    raise TimeoutError(f"{stage} interrupted ({measured['exit']})")
                path = work / measured["log"]
                marker = re.escape(cfg["spec"]["pass"]) + r"(?:\s|$)"
                good = re.compile(marker)
                note = re.compile(r"(?i)(?:note\)|note)\s*:\s*" + marker)
                fatal = re.compile(r"(?i)^\s*(?:fatal|error|critical warning)\s*:")
                passed, error, tail = False, False, ""
                with path.open(errors="replace") as stream:
                    for line in stream:
                        tail = (tail+line)[-580:]
                        if "license checkout failed" in line.lower():
                            raise OSError("License unavailable")
                        error |= bool(fatal.match(line))
                        if stage == "run" and not passed:
                            passed = bool(good.match(line.strip()) or (
                                backend in ("ghdl", "xsim") and note.search(line)))
                if measured["exit"] or error:
                    if stage == "run":
                        failure_kind = "test"
                    raise ValueError(f"{stage} failed ({measured['exit']}): {tail}")
            if stage == "run":
                failure_kind = "test"
                if not passed:
                    raise ValueError("Missing pass marker")
                if cfg["spec"].get("trace"):
                    from .sim_compare import validate_trace
                    with path.open(errors="replace") as stream:
                        info["trace"] = validate_trace(stream, cfg["spec"]["trace"])
                failure_kind = "infrastructure"
            _verify_inputs(root,cfg,backend)
            with tempfile.TemporaryDirectory(dir=run) as tmp:
                _products(work,Path(tmp),backend,stage)
                _publish(base,stage,key,Path(tmp))
            # Feed the newly measured product to the next step of a cold benchmark.
            current = work if cold else cached(base,stage,key)
        info["status"] = "passed"
    except (OSError, ValueError, KeyError) as exc:
        info["detail"] = str(exc)[:900]
        info["failure_kind"] = failure_kind
        if failure_kind == "infrastructure" and info["status"] == "failed":
            info["status"] = "incomplete"
    info["command_seconds"] = round(sum(s["seconds"] for s in info["stages"]), 6)
    info["elapsed_seconds"] = round(time.monotonic()-start,6)
    info["witnesses"] = [p.relative_to(run).as_posix() for p in run.rglob("*.vcd")][:8]
    info["witness_sha256"] = {p: sha256_file(_safe_relative(run, p, must_exist=True))
                                for p in info["witnesses"] if not (run/p).is_symlink()}
    if (run/"run/run0.log").is_file():
        info["log_sha256"] = sha256_file(run/"run/run0.log")
    (run/"result.json").write_text(json.dumps(info,indent=2))
    return info
