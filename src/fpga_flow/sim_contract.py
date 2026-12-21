"""Review an explicit simulation contract and resolve eligible toolchains without executing them."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil

from .fingerprint import _safe_relative, sha256_file, sha256_json

SCHEMA = Path(__file__).parent / "schema" / "simulation-v1.schema.json"
NAMES = ("iverilog", "verilator", "ghdl", "xsim")
# Scheduling reservations, not enforced address-space limits.
RAM = {"iverilog": 256, "verilator": 1536, "ghdl": 512, "xsim": 2048}
TOOLS = {"iverilog": ("iverilog", "vvp"), "verilator": ("verilator", "make", "g++"),
         "ghdl": ("ghdl",), "xsim": ("xelab", "xsim")}
VENDOR = re.compile(r"\b(?:xpm_\w+|unisim|unimacro|secureip|RAMB(?:18|36)E\d|(?:I|O)SERDESE\d|MMCME\d_\w+|PLLE\d_\w+)\b", re.I)


def providers(languages=("sv","vhdl")):
    answer = {}
    for name in NAMES:
        commands = list(TOOLS[name])
        if name == "xsim":
            commands += ["xvhdl" if lang == "vhdl" else "xvlog" for lang in sorted(languages)]
        paths = {tool: shutil.which(tool) for tool in commands}
        answer[name] = {"tools": paths, "available": all(paths.values()), "reserve_mib": RAM[name]}
    return answer


def load(root, name, path="simulation.json"):
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        raise ValueError("Install fpga-flow[simulation] to validate suite contracts") from exc
    source = _safe_relative(root, path, must_exist=True)
    if not source.is_file() or source.stat().st_size > 1024*1024:
        raise ValueError("Invalid simulation manifest")
    data = json.loads(source.read_text(encoding="utf-8"))
    schema = json.loads(SCHEMA.read_text())
    error = next(Draft202012Validator(schema).iter_errors(data), None)
    if error:
        raise ValueError(f"Simulation manifest {error.json_path}: {error.message[:220]}")
    if name not in data["suites"]:
        raise ValueError("Unknown simulation suite")
    spec = data["suites"][name]
    trace = spec.get("trace", {})
    fields = set(trace.get("fields", ()))
    conditions = trace.get("valid_when", {})
    for field, valid in conditions.items():
        if field not in fields or valid not in fields or valid in conditions:
            raise ValueError("Trace validity must reference unconditional single-bit controls")
    if trace.get("version") == 2:
        widths = dict(zip(trace["fields"], trace["widths"], strict=True))
        if "stimulus" in conditions or any(widths[k] != 1 for k in conditions.values()):
            raise ValueError("Stimulus must be unconditional and control widths must equal one")
        if trace.get("latency", [0, 0])[0] > trace.get("latency", [0, 0])[1]:
            raise ValueError("Inverted transaction latency bounds")
    if not set(spec.get("design_sources", [])) <= set(spec["sources"]):
        raise ValueError("design_sources must be an explicit subset of sources")
    inputs, languages = {}, set()
    vendor = spec["vendor"]
    for f in spec["sources"]:
        file = _safe_relative(root, f, must_exist=True)
        suffix = file.suffix.lower()
        if suffix not in (".v", ".sv", ".vhd", ".vhdl") or not file.is_file():
            raise ValueError(f"Expected HDL source: {f}")
        lang = "vhdl" if suffix in (".vhd", ".vhdl") else "sv"
        languages.add(lang)
        if file.stat().st_size > 8*1024*1024:
            raise ValueError("Standalone simulation file too large")
        code = file.read_text(encoding="utf-8", errors="replace")
        if re.search(r"\x60include\b|\$readmem[hb]\b", code):
            raise ValueError("External HDL includes or ROM dependencies require a tracked project adapter")
        vendor |= bool(VENDOR.search(code))
        inputs[f] = sha256_file(file)
    subject = {p: digest for p, digest in inputs.items() if p in spec.get("design_sources", inputs)}
    vectors = {p: sha256_file(_safe_relative(root, p, must_exist=True)) for p in spec.get("vectors", [])}
    tools = providers(languages)
    for backend, state in tools.items():
        reasons = []
        if backend not in spec["backends"]:
            reasons.append("outside-contract")
        if not state["available"]:
            reasons.append("missing-tools")
        if backend != "xsim" and vendor:
            reasons.append("vendor-models")
        if backend != "xsim" and languages != ({"vhdl"} if backend == "ghdl" else {"sv"}):
            reasons.append("language")
        if backend == "verilator" and spec["four_state"]:
            reasons.append("four-state-required")
        if languages != {"sv"} and (vectors or spec.get("seed_port")) and backend != "ghdl":
            reasons.append("unsupported-runtime-arguments")
        if backend == "ghdl" and vectors:
            reasons.append("unsupported-runtime-vectors")
        state["blocked"] = reasons
        if not reasons:
            files = state["files"] = dict(state["tools"])
            for tool, exe in state["tools"].items():
                home = Path(exe).resolve().parents[1]
                for candidate in (home/"libexec"/tool,home/"bin"/"unwrapped"/"lnx64.o"/tool):
                    if candidate.is_file():
                        files[str(candidate)] = str(candidate)
                if tool == "ghdl" and (home/"libexec/ghdl").exists() and (home/"lib/ghdl/libgrt.a").exists():
                    libs = [home/"lib"/n for n in ("libc.so.6","ld-linux-x86-64.so.2","ghdl/libgrt.a")]
                    if all(lib.is_file() for lib in libs):
                        state["runtime"] = str(home/"lib")
                        files.update({str(lib):str(lib) for lib in libs})
            if backend == "xsim":
                xsim = Path(state["tools"]["xelab"]).resolve().parents[1]/"data/xsim"
                if (xsim/"xsim.ini").is_file():
                    files["xsim.ini"] = str(xsim/"xsim.ini")
                if "vhdl" in languages:
                    for lib in ("std", "ieee"):
                        for asset in (xsim/"vhdl"/lib).rglob("*"):
                            if asset.is_file():
                                files[str(asset)] = str(asset)
            if backend == "xsim" and vendor:
                if "xvlog" in state["tools"]:
                    glbl = Path(state["tools"]["xvlog"]).resolve().parents[1]/"data/verilog/src/glbl.v"
                    if not glbl.is_file():
                        reasons.append("missing-glbl")
                        continue
                    state["glbl"] = files["glbl.v"] = str(glbl)
                libraries = ["ip/xpm", "verilog/unisims_ver", "verilog/unimacro_ver"]
                if "vhdl" in languages:
                    libraries.extend(["vhdl/unisim", "vhdl/unimacro"])
                if any(re.search(r"\bsecureip\b", (root/p).read_text(errors="replace"), re.I)
                       for p in inputs):
                    libraries.append("verilog/secureip")
                state["libraries"] = [Path(lib).name for lib in libraries]
                for lib in libraries:
                    folder = xsim/lib
                    if folder.is_dir():
                        for asset in folder.rglob("*"):
                            if asset.is_file():
                                files[str(asset)] = str(asset)
            state["digests"] = {k:sha256_file(Path(v).resolve()) for k,v in files.items()}
    design = sha256_json({"sources": list(subject.items()), "languages": sorted(languages)})
    return {"root": root, "design_id": design, "subject_sources": subject,
            "suite": name, "manifest": path, "spec": spec, "sources": inputs,
            "vectors": vectors, "languages": sorted(languages), "providers": tools,
            "vendor": vendor, "contract": sha256_json(spec)}


def identities(cfg, backend, seed):
    spec = cfg["spec"]
    chain = cfg["providers"][backend]
    if chain["blocked"]:
        raise ValueError(f"Incompatible {backend}: {chain['blocked']}")
    if type(seed) is not int or not 0 <= seed < 2**31 or (seed and not spec.get("seed_port")):
        raise ValueError("Seeds require a declared runtime seed_port and a 31-bit value")
    from .sim_backend import STAGES, commands

    # Hash precisely the argv we dispatch. In particular vendor mode adds
    # a compile command for glbl.v as well as elaboration library bindings.
    recipes = {stage: commands(cfg["root"], cfg, backend, seed, stage) for stage in STAGES}
    base = {"format": 2, "sources": list(cfg["sources"].items()), "backend": backend,
            "tools": chain["tools"], "digests": chain["digests"],
            "env": {k: os.getenv(k) for k in ("VERILATOR_ROOT", "GHDL_PREFIX", "XILINX_VIVADO",
                                               "CXX", "CXXFLAGS", "LD_LIBRARY_PATH", "MAKEFLAGS")},
            "adapter": sha256_file(Path(__file__).with_name("sim_backend.py"))}
    compile_key = sha256_json([base, recipes["compile"]])
    elab_key = sha256_json([compile_key, recipes["elaborate"]])
    run_key = sha256_json({"elaborate": elab_key, "seed": seed, "vectors": list(cfg["vectors"].items()),
                           "argv": recipes["run"], "pass": spec["pass"], "trace": spec.get("trace"),
                           "reader": sha256_file(Path(__file__).with_name("sim_compare.py"))})
    return {"compile": compile_key, "elaborate": elab_key, "run": run_key}
