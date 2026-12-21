"""Short syntax checks for explicitly selected, trusted local HDL sources."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile


def rtl_check(files):
    if not files:
        raise ValueError("Select at least one source file")
    groups = {"slang": [], "ghdl": []}
    flags = {"slang": ["--parse-only"], "ghdl": ["-i", "--std=08"]}
    for file in files:
        path = Path(file).resolve(strict=True)
        path.relative_to(Path.cwd().resolve())
        if not path.is_file():
            raise ValueError(f"Expected a source file: {file}")
        suffix = path.suffix.lower()
        if suffix in (".sv", ".v"):
            groups["slang"].append(str(path))
        elif suffix in (".vhd", ".vhdl"):
            groups["ghdl"].append(str(path))
        else:
            raise ValueError(f"Unsupported HDL extension: {suffix}")
    results = []
    with tempfile.TemporaryDirectory(prefix="flow-syntax-") as directory:
        for tool, paths in groups.items():
            if not paths:
                continue
            executable = shutil.which(tool)
            item = {"tool": tool, "files": len(paths), "executable": executable}
            results.append(item)
            if not executable:
                item.update(status="unavailable")
                continue
            try:
                result = subprocess.run(
                    [str(Path(executable).absolute()), *flags[tool], *paths],
                    cwd=directory, timeout=30, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, errors="replace", check=False,
                )
                item.update(status="failed" if result.returncode else "passed",
                            exit_code=result.returncode, diagnostics=result.stdout[:4096])
            except subprocess.TimeoutExpired:
                item.update(status="timeout")
    ok = all(r["status"] == "passed" for r in results)
    return {"status": "passed" if ok else "failed", "scope": "syntax-only", "checks": results}
