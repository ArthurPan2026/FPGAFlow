"""Supervise a bounded Vivado OOC session; never let Tcl choose another action."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time

from .fingerprint import _safe_relative, sha256_file, sha256_json

SCRIPT = Path(__file__).with_suffix(".tcl")
ORDER = ("synth", "opt", "place", "route", "report")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def _initializers(paths):
    """Hash direct sources, literal includes and nproc; reject unknown dynamic dependencies."""
    stack, seen = list(paths), {}
    while stack:
        path = stack.pop()
        if str(path) in seen:
            continue
        require(path.is_file() and path.stat().st_size <= 1048576 and len(seen)<64, "Unresolved init dependency")
        seen[str(path)] = sha256_file(path)
        text = path.read_text()
        for line in text.splitlines():
            cmd = line.strip()
            if not cmd or cmd.startswith("#"):
                continue
            if re.search(r"(?:^|[\s;\[])(?:source|load|exec|package|auto_load)\b", cmd):
                if cmd == "set __vivado_threads [string trim [exec nproc]]":
                    proc = shutil.which("nproc")
                    require(proc, "Missing nproc")
                    seen[proc] = sha256_file(Path(proc).resolve())
                    continue
                include = re.fullmatch(r"source (/[A-Za-z0-9._/+:-]+)",cmd)
                require(include, "Unknown dynamic Vivado init dependency")
                stack.append(Path(include[1]))
    return seen


def environment(tool):
    """Read the local Linux installation, then check observed init scripts and version at Tcl-ready."""
    install = Path(tool["path"]).resolve().parents[1]
    files = ("data/version.sh", "data/version.dat","bin/rdiArgs.sh","bin/setupEnv.sh","bin/loader",
             "bin/unwrapped/lnx64.o/vivado","lib/lnx64.o/libxv_commonversion.so",
             "lib/lnx64.o/libxv_vivadotasks.so")
    deps = {k:sha256_file(install/k) for k in files}
    release = re.search(r"(?m)^XILINX_VERSION_DEFAULT=(\d+\.\d+(?:\.\d+)?)$", (install/files[0]).read_text())
    require(release, "Unknown Vivado release")
    version = release[1]
    short = ".".join(version.split(".")[:2])
    user = Path.home()/".Xilinx/Vivado"
    system = install/"scripts/Vivado_init.tcl"
    scripts = [p for p in dict.fromkeys([system, user/"Vivado_init.tcl",
               user/short/"Vivado_init.tcl",user/version/"Vivado_init.tcl"]) if p.is_file()]
    settings = {k:os.environ.get(k) for k in ("XILINX_VIVADO","XILINX_LOCAL_USER_DATA","TCL_LIBRARY",
                "TCLLIBPATH","LD_LIBRARY_PATH","OMP_NUM_THREADS","XILINX_VIVADO_USER_DIR")}
    return {"version":version,"system":deps,"init_paths":[str(p) for p in scripts],
            "init_inputs":_initializers(scripts),"settings":sha256_json(settings),
            "host":socket.gethostname(),"cpus":getattr(os,"process_cpu_count",os.cpu_count)(),"threads":4}


def _observed(log, expected):
    paths = re.findall(r"(?m)^Sourcing tcl script '([^']+)'$", log)
    require(paths == expected["init_paths"],"Vivado loaded unexpected initialization scripts")
    env = re.findall(r"(?m)^STAGED_ENV ([\d.]+) (\d+) (\d+)$",log)
    require(len(env)==1,"No unique Vivado environment marker")
    version, build, threads = env[0]
    require(version == expected["version"] and int(threads)==expected["threads"] and
            "SW Build "+build+" " in log and "Vivado v"+version+" " in log, "Vivado version/parameter mismatch")
    return {"version":version,"sw_build":build,"threads":int(threads)}


def groups(stages, cuts):
    result = []
    for stage in stages:
        if not result or result[-1][-1] in cuts:
            result.append([])
        result[-1].append(stage)
    return result


def _wait(process, logfile, marker, deadline):
    # Local spool polling never launches another EDA command or a retry.
    while True:
        if time.monotonic() >= deadline:
            raise ValueError("Session time budget exhausted")
        text = logfile.read_text(errors="replace")
        if marker in text.splitlines():
            return text
        if process.poll() is not None:
            raise ValueError("Session stopped before "+marker+": "+text[-500:])
        time.sleep(.08)


def _annotate(text, phase):
    match = re.findall(r"(?m)^STAGED_TIME "+phase+r" (\d+) (\d+) (\d+)$",text)
    require(len(match)==1,"Missing phase timing")
    opened, action, writing = [int(v)/1000 for v in match[0]]
    return {"open_or_create_seconds":opened,"action_seconds":action,"write_seconds":writing,
            "peak_mb":max([float(v) for v in re.findall(r"Memory \(MB\): peak = ([\d.]+)",text)] or [0]),
            "warnings":sorted(re.findall(r"(?m)^WARNING:\s+\[([^\]]+)\]",text))}


def _spawn(command, work, log):
    env = dict(os.environ,TMPDIR=str(work),TMP=str(work),TEMP=str(work))
    return subprocess.Popen(command, cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL,start_new_session=True)


def _supervise(work, command, phases, expected, deadline, session, result, publish, validate):
    logfile = work/"session.log"
    ack = work/"ack"
    ack.mkdir()
    start = time.monotonic()
    with logfile.open("wb") as stream:
        process = _spawn(command,work,stream)
        result["commands_launched"] = True
        result["vivado_invocations"] += 1
        session["pid"] = process.pid
        try:
            text = _wait(process,logfile,"STAGED_WAIT env",deadline)
            observed = _observed(text,expected)
            session.update(observed=observed,startup_seconds=round(time.monotonic()-start,6))
            validate()
            require(time.monotonic() < deadline,"Session deadline reached before admission")
            (ack/"env").touch(exist_ok=False)
            offset, last = 0, start
            for phase in phases:
                result["launched_stages"].append(phase)
                result["implementations"] = int(result["implementations"] or phase!="report")
                full = _wait(process,logfile,"STAGED_WAIT "+phase,deadline)
                text = full[offset:]
                offset = len(full)
                observed_phase = _annotate(text,phase)
                if phase==phases[-1]:
                    # Do not adopt a final artifact from a failed process.
                    (ack/phase).touch(exist_ok=False)
                    status = process.wait(timeout=max(.01,deadline-time.monotonic()))
                    require(status==0, f"Session exit {status}")
                    full = logfile.read_text(errors="replace")
                    require("STAGED_COMPLETE" in full.splitlines() and
                            not re.search(r"^(ERROR|CRITICAL WARNING):",full,re.M),"Failed session trailer")
                stamp = time.monotonic()
                observed_phase.update(elapsed_seconds=round(stamp-last,6),observed=observed,
                                      first=phases[0],session_phases=list(phases),phase=phase)
                validate()
                publish(phase,text,observed_phase)
                session["published"].append(phase)
                last = time.monotonic()
                observed_phase["publish_seconds"] = round(last-stamp,6)
                session["measurements"].append(observed_phase)
                if phase!=phases[-1]:
                    validate()
                    require(time.monotonic() < deadline,"Session exhausted before next phase")
                    (ack/phase).touch(exist_ok=False)
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            session["exit"] = process.returncode
            session["wall_seconds"] = round(time.monotonic()-start,6)
    return session


def _run_group(engine, snap, phases, chain, deadline, result, revalidate):
    from .staged import _identity, _payload, _scan, _check_log, _coverage, _xdc, _describe, metrics, identify
    root = engine.profile.root
    parent = engine.store._safe_output_path("lab","staged","sessions")
    parent.mkdir(parents=True,exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=parent,prefix="session-"))
    filename = work/"attempt.json"
    session = {"path":work.relative_to(root).as_posix(),"phases":phases,"published":[],"measurements":[]}
    result["sessions"].append(session)
    source = snap["context"]
    previous = chain[-1] if chain else None
    if previous:
        parent_file = _safe_relative(root,previous["path"]+"/stage.dcp",must_exist=True)
        shutil.copyfile(parent_file,work/"parent.dcp")
    else:
        for key,dst in (("source","gate.sv"),("constraints","input.xdc")):
            shutil.copyfile(_safe_relative(root,snap[key],must_exist=True),work/dst)
        _xdc(work/"input.xdc")
    shutil.copyfile(SCRIPT,work/SCRIPT.name)
    command = [source["tool"]["path"],"-mode","batch","-nojournal","-nolog","-notrace",
               "-source",SCRIPT.name,"-tclargs",source["part"],source["top"],phases[0],
               *[item for phase in phases for item in (phase,snap["options"][phase])]]
    session["command"] = command
    filename.write_text(json.dumps(session))

    def validate():
        revalidate()
        require(sha256_file(work/SCRIPT.name)==source["script"],"Changed staged Tcl")
        if previous:
            require(sha256_file(work/"parent.dcp")==previous["dcp_sha256"],"Changed parent checkpoint")
        else:
            require(sha256_file(work/"gate.sv")==snap["rtl_sha256"] and
                    sha256_file(work/"input.xdc")==source["xdc"],"Changed staged input")
        require(_scan(engine,snap,result["stop"])==chain,"Checkpoint chain changed")

    def publish(phase, log, observation):
        upstream = ({k:chain[-1][k] for k in ("key","receipt_sha256","dcp_sha256")} if chain else None)
        identity = _identity(snap,phase,upstream)
        folder = engine.store._safe_output_path("lab","staged",phase,sha256_json(identity))
        require(not folder.exists(),"Concurrent stage publication")
        folder.parent.mkdir(parents=True,exist_ok=True)
        data = _safe_relative(work,phase,must_exist=True)
        with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
            out = Path(tmp)/"evidence"
            out.mkdir()
            for name in _payload(phase)-{"vivado.log"}:
                src = work if name in ("gate.sv","input.xdc") else data
                shutil.copyfile(_safe_relative(src,name,must_exist=True),out/name)
            (out/"vivado.log").write_text(log)
            version = _check_log(out/"vivado.log",phase)
            require(version==source["environment"]["version"],"Unexpected version")
            if phase=="report":
                metrics(out)
                _coverage(out)
            else:
                _,info = identify(root,(out/"stage.dcp").relative_to(root).as_posix(),
                                  sha256=sha256_file(out/"stage.dcp"),part=source["part"],top=source["top"])
                require(info["vivado"]==version,"Checkpoint version mismatch")
            (out/"phase.json").write_text(json.dumps(observation,indent=2))
            hashes = {f:sha256_file(out/f) for f in sorted(_payload(phase)|{"phase.json"})}
            rec = {"status":"passed","identity":identity,"vivado":version,"command":command,
                   "execution":{"elapsed_seconds":observation["elapsed_seconds"],"phase_completed":True,
                                "sha256":hashes["vivado.log"],"log":"vivado.log"},
                   "evidence":hashes,"proof_id":snap["proof_id"]}
            rec["digest"] = sha256_json(rec)
            (out/"receipt.json").write_text(json.dumps(rec,indent=2))
            validate()
            out.rename(folder)
        rebuilt = _scan(engine,snap,result["stop"])
        require(rebuilt[:-1]==chain and rebuilt[-1]["stage"]==phase,"Unexpected published prefix")
        chain[:] = rebuilt
        _describe(result,snap,chain)
    validate()
    require(deadline-time.monotonic() >= 1, "Session time exhausted")
    try:
        _supervise(work, command, phases, source["environment"], deadline, session, result, publish, validate)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Session deadline exceeded") from exc
    finally:
        if (work/"session.log").exists():
            session["log_sha256"] = sha256_file(work/"session.log")
        filename.write_text(json.dumps(session,indent=2))


def execute(engine, snap, missing, chain, deadline, result, revalidate):
    plan = groups(missing, snap["cuts"])
    for group in plan:
        _run_group(engine,snap,group,chain,deadline,result,revalidate)
