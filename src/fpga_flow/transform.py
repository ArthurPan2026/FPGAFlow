"""Inspect or execute a bounded, project-local RTL kernel experiment."""
from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

from . import proof, transform_kernels as kernels
from .fingerprint import _safe_relative, sha256_file, sha256_json

SCHEMA = Path(__file__).parent / "schema" / "transforms-v1.schema.json"


def _read(engine, manifest, name):
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        raise ValueError("Install fpga-flow[simulation] for transformation contracts") from exc
    path = _safe_relative(engine.profile.root, manifest, must_exist=True)
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("Expected a small transformation manifest")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if error := next(Draft202012Validator(json.loads(SCHEMA.read_text())).iter_errors(doc), None):
        raise ValueError(f"Transform contract {error.json_path}: {error.message[:180]}")
    cases = doc["kernels"]
    if name is not None:
        if name not in cases:
            raise ValueError("Unknown kernel")
        cases = {name: cases[name]}
    for key, case in cases.items():
        if not re.fullmatch("[a-z][a-z0-9_]{0,39}", key):
            raise ValueError("Invalid kernel name")
        if case["kind"] == "pipeline" and case["allowed_latency_edges"] != 2:
            raise ValueError("Additional latency requires an explicit two-edge contract")
        kernels.describe(case)
    return doc, cases


def _toolchain():
    tools = proof.tools(("iverilog", "vvp", "yosys"))
    # The wrapper scripts use env/bash and invoke helpers from PATH. Retain
    # their resolved identities, but do not hash an unrelated Python venv.
    helpers = ("yosys-abc", "berkeley-abc", "abc", "ivl", "ivlpp", "bash",
               "sh", "dirname", "readlink", "awk", "sed", "tclsh")
    for name in helpers:
        if shutil.which(name):
            tools.update(proof.tools((name,)))
    if os.name == "posix":
        env = Path("/usr/bin/env")
        selected = {Path(t["path"]).parent for t in tools.values()}
        path = dict.fromkeys(str(p) for entry in os.get_exec_path()
                             if (p := Path(entry).absolute()) in selected)
        tools["launcher"] = {"path": str(env), "sha256":sha256_file(env.resolve()),
                             "search_path": os.pathsep.join(path)}
    else:
        # Without an isolated child PATH keep the original conservative key.
        tools["search_path"] = os.getenv("PATH")

    assets = set()
    for name in ("iverilog", "vvp", "yosys", "yosys-abc"):
        if name not in tools:
            continue
        exe = Path(tools[name]["path"]).resolve()
        tools[name]["resolved"] = str(exe)
        home = exe.parent.parent
        if (home/"libexec"/name).is_file():
            assets.add(home/"libexec"/name)
            assets.update((home/"lib").glob("*.so*"))
        if name == "yosys":
            assets.add(home/"libexec/yosys-abc")
            assets.add(home/"bin/yosys-abc")
            assets.update((home/"share/yosys").rglob("*"))
            if directory := os.getenv("YOSYS_DATDIR"):
                assets.update(Path(directory).rglob("*"))
        elif name == "iverilog":
            assets.update((home/"libexec"/k) for k in ("ivl","ivlpp"))
            assets.update((home/"lib/ivl").rglob("*"))
            for directory in (home/"lib").glob("*-linux-*/ivl"):
                assets.update(directory.rglob("*"))
    digests, files = {}, {}
    for asset in sorted(assets):
        if asset.is_file():
            real = asset.resolve()
            if real not in digests:
                digests[real] = sha256_file(real)
            files[str(asset)] = [str(real), digests[real]]
    tools["runtime_sha256"] = sha256_json(files)
    return tools


def _plan(engine, manifest, name, seconds):
    if type(seconds) is not int or not 1 <= seconds <= 300:
        raise ValueError("Expected 1..300 seconds")
    doc, cases = _read(engine, manifest, name)
    tools = _toolchain()
    subject = {"manifest": manifest, "version": doc["version"],
               "project": engine.profile.project_id, "root": str(engine.profile.root),
               "family": doc["family"], "tools":tools,
               "environment": {k:os.getenv(k) for k in ("YOSYS_DATDIR","IVERILOG_ICONFIG","LD_LIBRARY_PATH","LD_PRELOAD")},
               "adapters":[sha256_file(Path(p)) for p in (__file__, kernels.__file__, proof.__file__, SCHEMA)]}
    # Budget and resource thresholds govern use, not the generated HDL or netlist.
    keys = {k:sha256_json([subject,k,{field:value for field,value in v.items() if field != "limits"}])
            for k,v in cases.items()}
    return sha256_json([keys, cases, seconds]), tools, cases, keys


def _resources(mapped, top):
    cells = mapped["modules"][top]["cells"].values()
    names = Counter(cell["type"] for cell in cells)
    if not cells or any(kind.startswith("$") for kind in names):
        raise ValueError("Incomplete XC7 mapping")
    def count(pattern):
        return sum(number for kind, number in names.items() if re.fullmatch(pattern,kind))
    return {"lut": count(r"LUT[1-6](?:_2)?"), "ff": count("FD.*"),
            "bram": count("RAMB18.*")/2 + count("RAMB36.*"), "dsp":count("DSP48.*"),
            "ram_cells":count("RAM[0-9].*"), "primitives":dict(sorted(names.items()))}


def _balance(before, after, case):
    limits = case["limits"]
    violations = [k for k in limits if after[k] > limits[k]]
    if case["kind"] == "storage" and not (before["bram"] > 0 and after["ram_cells"] > 0):
        violations.append("requested-memory-mapping-not-observed")
    delta = {k:after[k]-before[k] for k in limits}
    if violations:
        status = "rejected"
    elif all(d == 0 for d in delta.values()):
        status = "no-observed-gain"
    elif any(d > 0 for d in delta.values()):
        status = "tradeoff" if any(d < 0 for d in delta.values()) else "retain-baseline"
    else:
        status = "local-improvement"
    return {"outcome":status,"baseline":before,"candidate":after,"delta":delta,
            "limits":limits,"violations":violations,"timing":None,"slicem_pressure":None,
            "scope":"yosys-xc7-primitives-only","adopt":False}


def _execute(path, case, files, count, tools, deadline, result):
    for f, data in files.items():
        (path/f).write_text(data, encoding="utf-8")
    def step(label, tool, *args, negative=False, marker=None):
        left = deadline-time.monotonic()
        if left <= 0:
            raise ValueError("Transform budget exhausted")
        command = [tools[tool]["path"],*args]
        if launcher := tools.get("launcher"):
            command = [launcher["path"], "PATH="+launcher["search_path"], *command]
        row = proof.run_step(path, label, command, left)
        result["steps"].append({**row, "argv":command})
        output = (path/row["log"]).read_text(errors="replace")
        if negative:
            match = re.search(r"ORACLE_MISMATCH vector=(\d+)", output)
            if not match or row["exit"] != 1 or int(match[1]) >= count:
                raise ValueError("Negative control escaped or failed for an unrelated reason")
            result["negative_vector_zero_based"] = int(match[1])
        elif row["exit"] or (marker and marker not in output):
            raise ValueError(f"Check {label} failed ({row['exit']}): {output[-280:]}")
    # Verify the checker before trusting the positive controls or paying mapping costs.
    for name in ("mutant","base","gate"):
        step(name+"_compile","iverilog","-g2012","-s","tb","-o",name+".vvp",name+".sv","tb_"+name+".sv")
        step(name+"_run","vvp",name+".vvp",negative=name=="mutant",marker=f"TRANSFORM_PASS vectors={count}")
    if "miter.sv" in files:
        step("bounded_miter","yosys","-p",
             "read_verilog -sv base.sv gate.sv miter.sv; prep -top miter -flatten; "
             "sat -seq 5 -set-at 1 rst_n 0 -prove ok 1 -prove-skip 1 -verify",
             marker="SAT proof finished - no model found: SUCCESS")
        result["bounded_cycles"] = 5
    else:
        result["bounded_cycles"] = None
    measures = []
    for name in ("base","gate"):
        step(name+"_map","yosys","-p",f"read_verilog -sv {name}.sv; "
             f"synth_xilinx -family xc7 -top {name} -noiopad -noclkbuf; write_json {name}.json")
        measures.append(_resources(json.loads((path/(name+".json")).read_text()),name))
    result["resources"] = _balance(*measures, case)
    if any((path/f).read_text(encoding="utf-8") != content for f,content in files.items()):
        raise ValueError("Generated input changed during verification")
    result["status"] = "passed"


def _receipt(path, key, files):
    if not path.exists():
        return None
    receipt = json.loads(_safe_relative(path,"receipt.json",must_exist=True).read_text())
    record = receipt["record"]
    if (not isinstance(record,dict) or record.get("key") != key or record.get("status") != "passed"
            or sha256_json(record) != receipt["digest"]):
        raise ValueError("Changed transformation receipt")
    required = set(files) | {"base.json","gate.json"} | {row["log"] for row in record["steps"]}
    if not required <= set(record["artifacts"]) or not proof.files_ok(path,record["artifacts"]):
        raise ValueError("Changed transformation artifacts")
    if any((path/f).read_text(encoding="utf-8") != data for f,data in files.items()):
        raise ValueError("Transformation input drift")
    return record


def transform(engine, mode="plan", *, manifest="transforms.json", name=None, plan_id=None, seconds=60):
    """Generate only closed templates, run checked local experiments or audit immutable outputs."""
    if mode not in ("plan","run","show"):
        raise ValueError("Use plan, run or show")
    deadline = time.monotonic()+seconds if type(seconds) is int else 0
    if mode == "run":
        from .authority import check_action
        check_action(engine,"transform-run")
    expected, tools, cases, keys = _plan(engine,manifest,name,seconds)
    if (mode == "run" or plan_id is not None) and expected != plan_id:
        raise ValueError("Expected a matching transformation plan ID")
    rows, launched = [], False
    with engine._mutation_guard("transform") if mode=="run" else nullcontext():
        for title, case in cases.items():
            key = keys[title]
            path = engine.store._safe_output_path("lab","transforms",key)
            files, count = kernels.generate(case)
            summary = {"name":title, "key":key, "contract":kernels.describe(case),
                       "vectors":count, "files_sha256":sha256_json(files), "limits":case["limits"],
                       "path":path.relative_to(engine.profile.root).as_posix()}
            try:
                hit = _receipt(path,key,files)
            except (KeyError, TypeError, OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"Invalid transformation receipt for {title}") from exc
            if hit:
                metrics = [_resources(json.loads((path/(v+".json")).read_text()), v) for v in ("base","gate")]
                rows.append({**hit, **summary, "resources":_balance(*metrics,case), "reused":True})
                continue
            row = {**summary, "status":"missing", "reused":False, "steps":[]}
            rows.append(row)
            if mode != "run":
                continue
            if expected != _plan(engine,manifest,name,seconds)[0]:
                raise ValueError("Transform plan changed before dispatch")
            if time.monotonic() >= deadline:
                row.update(status="failed", detail="Transform budget exhausted")
                break
            path.parent.mkdir(parents=True,exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix="attempt-",dir=path.parent))
            try:
                _execute(work,case,files,count,tools,deadline,row)
                if expected != _plan(engine,manifest,name,seconds)[0]:
                    raise ValueError("Transform plan changed during execution")
                artifacts = {p.name:sha256_file(p) for p in work.iterdir() if p.is_file() and not p.is_symlink()}
                row["artifacts"] = artifacts
                (work/"receipt.json").write_text(json.dumps({"record":row,"digest":sha256_json(row)},indent=2))
                work.rename(path)
            except (ValueError,OSError,KeyError) as exc:
                row.update(status="failed",detail=str(exc),path=work.relative_to(engine.profile.root).as_posix())
                break
            finally:
                launched |= bool(row["steps"])
    complete = all(r["status"] == "passed" for r in rows)
    status = ("planned" if mode=="plan" else "passed" if complete else "incomplete" if mode=="show" else "failed")
    if complete and mode != "plan" and any(r["resources"]["violations"] for r in rows):
        status = "failed"
    return {"status":status, "plan_id":expected, "commands_launched":launched, "seconds":seconds,
            "mode":mode,"kernels":rows,"signoff":False,"production_changed":False,
            "scope":"standalone-generated-kernels","tools":tools}
