#!/usr/bin/env python3
"""Build a Zynq-7000 platform with Vitis Python APIs or build its app with Ninja."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


def _copy_platform_artifact(component: Path, pattern: str, destination: Path, label: str) -> Path:
    candidates = sorted(path for path in component.rglob(pattern) if path.is_file() and path.stat().st_size)
    if not candidates:
        raise RuntimeError(f"Vitis platform is missing {label}: {pattern}")
    source = candidates[0]
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return source


def _build_platform(args: argparse.Namespace) -> None:
    import vitis

    xsa = Path(args.xsa).expanduser().resolve()
    platform_dir = Path(args.platform_dir).expanduser().resolve()
    workspace = Path(args.workspace).expanduser().resolve()
    if not xsa.is_file() or not xsa.stat().st_size:
        raise RuntimeError(f"Hardware XSA is missing or empty: {xsa}")
    try:
        workspace.relative_to(platform_dir)
    except ValueError as exc:
        raise RuntimeError(f"Vitis workspace must remain under the platform output directory: {workspace}") from exc

    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    client = vitis.create_client()
    try:
        client.set_workspace(str(workspace))
        platform = client.create_platform_component(
            name=args.name,
            hw_design=str(xsa),
            os=args.os,
            cpu=args.cpu,
            domain_name=args.domain,
            generate_dtb=False,
        )
        build_result = platform.build()
    finally:
        vitis.dispose()

    if not (build_result is True or (type(build_result) is int and build_result == 0)):
        raise RuntimeError(f"Vitis platform.build() failed: {build_result!r}")

    component = workspace / args.name
    xpfm = _copy_platform_artifact(component, "*.xpfm", platform_dir / "platform.xpfm", "XPFM")
    fsbl = _copy_platform_artifact(component, "fsbl.elf", platform_dir / "fsbl.elf", "FSBL ELF")
    ps_init = _copy_platform_artifact(component, "ps7_init.tcl", platform_dir / "ps7_init.tcl", "PS init Tcl")
    toolchain = _copy_platform_artifact(
        component, "cortexa9_toolchain.cmake", platform_dir / "cortexa9_toolchain.cmake", "Cortex-A9 CMake toolchain"
    )
    print(f"PLATFORM_BUILD_PASS XPFM={xpfm} FSBL={fsbl} PS_INIT={ps_init} TOOLCHAIN={toolchain}")


def _run(command: list[str], cwd: Path, env: dict[str, str]) -> None:
    result = subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, check=False)
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)
    if result.returncode:
        raise RuntimeError(f"Command failed with exit code {result.returncode}: {command!r}")


def _build_app(args: argparse.Namespace) -> None:
    project_root = Path(__file__).resolve().parents[1]
    source = Path(args.source).expanduser().resolve()
    build_dir = Path(args.build_dir).expanduser().resolve()
    platform_component = Path(args.platform_component).expanduser().resolve()
    toolchain_file = Path(args.toolchain_file).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()
    if not (source / "CMakeLists.txt").is_file():
        raise RuntimeError(f"Application CMakeLists.txt is missing: {source / 'CMakeLists.txt'}")
    if not toolchain_file.is_file():
        raise RuntimeError(f"Vitis CMake toolchain is missing: {toolchain_file}")

    vitis_bin = os.environ.get("VITIS_BIN") or shutil.which("vitis")
    cmake = shutil.which("cmake")
    if not vitis_bin or not cmake:
        raise RuntimeError(f"Vitis or CMake was not found (VITIS_BIN={vitis_bin!r}, cmake={cmake!r})")
    vitis_root = Path(vitis_bin).resolve().parent.parent
    ninja = vitis_root / "bin" / "ninja"
    compiler_dir = vitis_root / "gnu" / "aarch32" / "lin" / "gcc-arm-none-eabi" / "bin"
    if not ninja.is_file():
        raise RuntimeError(f"Vitis Ninja was not found: {ninja}")
    if not (compiler_dir / "arm-none-eabi-gcc").is_file():
        raise RuntimeError(f"Vitis ARM GCC was not found: {compiler_dir}")

    toolchain_candidates = sorted(platform_component.rglob("cortexa9_toolchain.cmake"))
    exported = [path for path in toolchain_candidates if "/export/" in path.as_posix()]
    if not exported:
        raise RuntimeError(f"Exported Cortex-A9 toolchain is missing under {platform_component}")
    platform_sw = exported[0].parent

    env = os.environ.copy()
    env["VITIS_ROOT"] = str(vitis_root)
    env.setdefault("ESW_REPO", str(vitis_root / "data" / "embeddedsw"))
    env["PATH"] = os.pathsep.join((str(vitis_root / "bin"), str(compiler_dir), env.get("PATH", "")))
    library_paths = [str(vitis_root / "lib" / "lnx64.o"),
                     str(vitis_root / "aietools" / "lib" / "lnx64.o")]
    if env.get("LD_LIBRARY_PATH"):
        library_paths.append(env["LD_LIBRARY_PATH"])
    env["LD_LIBRARY_PATH"] = os.pathsep.join(library_paths)

    configure = [
        cmake, "-S", str(source), "-B", str(build_dir), "-G", "Ninja",
        f"-DCMAKE_TOOLCHAIN_FILE={toolchain_file}",
        f"-DCMAKE_MAKE_PROGRAM={ninja}",
        f"-DCMAKE_MODULE_PATH={platform_sw}",
        f"-DCMAKE_INCLUDE_PATH={platform_sw / 'include'}",
        f"-DCMAKE_LIBRARY_PATH={platform_sw / 'lib'}",
    ]
    _run(configure, project_root, env)
    _run([cmake, "--build", str(build_dir), "--target", args.target, "--parallel", args.jobs],
         project_root, env)

    candidates = [build_dir / args.elf_name]
    candidates.extend(build_dir.rglob(args.elf_name))
    elf = next((path for path in candidates if path.is_file() and path.stat().st_size), None)
    if elf is None:
        raise RuntimeError(f"Application ELF was not produced: {args.elf_name}")
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(elf, output)
    print(f"APP_BUILD_PASS ELF={output}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("platform", "app"), required=True)
    parser.add_argument("--xsa", default="hardware/system.xsa")
    parser.add_argument("--workspace", default="platform/vitis-workspace")
    parser.add_argument("--platform-dir", default="platform")
    parser.add_argument("--name", default="zynq7000_platform")
    parser.add_argument("--cpu", default="ps7_cortexa9_0")
    parser.add_argument("--os", default="freertos")
    parser.add_argument("--domain", default="freertos_ps7_cortexa9_0")
    parser.add_argument("--source", default="../ps/app")
    parser.add_argument("--build-dir", default="app/build")
    parser.add_argument("--platform-component", default="platform/vitis-workspace/zynq7000_platform")
    parser.add_argument("--toolchain-file", default="platform/cortexa9_toolchain.cmake")
    parser.add_argument("--target", default="application")
    parser.add_argument("--elf-name", default="application.elf")
    parser.add_argument("--output", default="app/application.elf")
    parser.add_argument("--jobs", default=str(max(1, min(8, os.cpu_count() or 1))))
    args = parser.parse_args()
    try:
        if args.stage == "platform":
            _build_platform(args)
        else:
            _build_app(args)
    except Exception as exc:
        print(f"build_ps.py: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
