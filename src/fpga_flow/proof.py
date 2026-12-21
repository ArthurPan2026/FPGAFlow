"""Fixed single-clock proof recipe. Inputs must be trusted standalone RTL files."""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time

from .fingerprint import _safe_relative, sha256_file, sha256_json


def tools(names):
    result = {}
    for name in names:
        exe = shutil.which(os.environ.get("FPGA_FLOW_VIVADO", "vivado") if name == "vivado" else name)
        if not exe:
            raise ValueError(f"Missing executable: {name}")
        path = Path(exe).absolute()
        result[name] = {"path": str(path), "sha256": sha256_file(path.resolve())}
    return result


def run_step(work, label, args, timeout):
    start = time.monotonic()
    log = work / (label + ".log")
    with log.open("wb") as stream:
        env = {**os.environ, "TMPDIR": str(work), "TEMP": str(work), "TMP": str(work)}
        with subprocess.Popen(args, cwd=work, stdout=stream, stderr=subprocess.STDOUT, env=env,
                              stdin=subprocess.DEVNULL, start_new_session=True) as process:
            try:
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                code = "timeout"
    return {"step": label, "exit": code, "elapsed_seconds": round(time.monotonic()-start, 3),
            "log": log.name, "sha256": sha256_file(log)}


def inputs(root, config, variant):
    top = config["top"]
    if not re.fullmatch(r"[A-Za-z_]\w*", top, re.ASCII) or variant not in config["variants"]:
        raise ValueError("Invalid top or variant")
    files = {}
    for name, relative in (("gold.sv", config["reference"]), ("gate.sv", config["variants"][variant]),
                           ("contract.sv", config["properties"])):
        path = _safe_relative(root, relative, must_exist=True)
        if not path.is_file() or path.stat().st_size > 4*1024*1024:
            raise ValueError("Expected small standalone sources")
        if re.search(rb"`include|\$readmem[hb]", path.read_bytes()):
            raise ValueError("External HDL dependencies are not tracked by this recipe")
        files[name] = path
    return files


def files_ok(folder, hashes):
    return bool(hashes) and all(sha256_file(_safe_relative(folder, name, must_exist=True)) == digest
                                for name, digest in hashes.items())


def prove(root, output, config, variant):
    files = inputs(root, config, variant)
    top = config["top"]
    binaries = tools(("sby", "eqy", "yosys", "yosys-smtbmc", "bitwuzla"))
    hashes = {f: sha256_file(p) for f, p in files.items()}
    identity = {"sources": hashes, "top": top, "tools": binaries, "adapter": sha256_file(Path(__file__))}
    key = sha256_json(identity)
    folder = output / ("proof-" + key)
    if folder.is_symlink():
        raise ValueError("Unsafe proof directory")
    if folder.exists():
        record = json.loads(_safe_relative(folder, "proof.json", must_exist=True).read_text())
        if (record["identity"] != identity or record["status"] != "passed"
                or not files_ok(folder, record["evidence"])):
            raise ValueError("Invalid proof cache")
        return dict(record, cache_hit=True)
    work = Path(tempfile.mkdtemp(prefix="verify-", dir=output))
    for f, source in files.items():
        shutil.copyfile(source, work / f)
    if not files_ok(work, hashes):
        raise ValueError("Changed proof input")
    (work / "check.sby").write_text(f"""[tasks]
prove
cover
[options]
prove: mode prove
cover: mode cover
depth 12
[engines]
smtbmc bitwuzla
[script]
read -formal -sv gate.sv contract.sv
prep -top contract
select -assert-any t:{top}
[files]
gate.sv
contract.sv
""")
    (work / "check.eqy").write_text(f"""[gold]
read_verilog -sv gold.sv
prep -top {top}
[gate]
read_verilog -sv gate.sv
prep -top {top}
[strategy induction]
use sat
depth 8
""")
    steps = []
    evidence = [*files, "check.sby", "check.eqy"]
    for stage in ("prove", "cover", "equivalence"):
        sby = stage != "equivalence"
        cmd = ([binaries["sby"]["path"], "-d", stage, "check.sby", stage] if sby else
               [binaries["eqy"]["path"], "-d", stage, "check.eqy"])
        step = run_step(work, stage, cmd, 120)
        steps.append(step)
        log = (work / step["log"]).read_text(errors="replace")
        evidence.append(step["log"])
        marker = stage + "/PASS"
        if step["exit"] or not (work / marker).is_file() or "DONE (PASS" not in log:
            break
        if stage == "prove":
            model = "prove/model/design_smt2.smt2"
            assertions = (work / model).read_text().count("; yosys-smt2-assert ")
            if not assertions:
                raise ValueError("Empty assertion set")
            step["assertions"] = assertions
            evidence.append(model)
        if stage == "cover":
            reached = log.count("Reached cover statement")
            if not reached:
                raise ValueError("Missing cover witness")
            step["covers"] = reached
        evidence.append(marker)
    else:
        if not all(sha256_file(p) == hashes[f] for f, p in files.items()):
            raise ValueError("Sources changed during proof")
        result = {"status": "passed", "identity": identity, "steps": steps, "cache_hit": False,
                  "path": folder.relative_to(root).as_posix(),
                  "evidence": {f: sha256_file(work / f) for f in evidence}}
        (work / "proof.json").write_text(json.dumps(result, indent=2))
        work.rename(folder)
        return result
    return {"status": "failed", "step": stage, "steps": steps, "identity": identity,
            "path": work.relative_to(root).as_posix(), "cache_hit": False,
            "witnesses": [str(p.relative_to(work)) for p in work.rglob("*.vcd")][:10],
            "detail": log[-700:]}
