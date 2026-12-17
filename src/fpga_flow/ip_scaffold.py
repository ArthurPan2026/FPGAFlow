"""Preview and initialize a self-contained Vivado IP producer project."""

from __future__ import annotations

import hashlib
import os
from importlib.resources import files
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

TEMPLATES = ("axis-async-bridge", "axi4-lite-peripheral")


def _render(name: str, template: str) -> dict[str, bytes]:
    resources = files("fpga_flow").joinpath("ip_templates")
    stream = template == TEMPLATES[0]
    family = "axis" if stream else "axil"
    variables = {
        "NAME": name, "TEMPLATE": template,
        "REGISTER_SPEC": "" if stream else 'registers = "contracts/registers.toml"',
        "REGISTER_INPUT": "" if stream else ', "contracts/registers.toml"',
        "MULTI": "true" if stream else "false",
        "REPORTS": (', "build/fpga-flow/cdc.rpt", "build/fpga-flow/skew.rpt", '
                    '"build/fpga-flow/interaction.rpt"') if stream else "",
        "PYTHON": "python" if os.name == "nt" else "python3.15",
        "BUSES": "s_axis s_axis_aclk m_axis m_axis_aclk" if stream else "s_axi s_axi_aclk",
        "CLOCKS": "s_axis_aclk 100000000 m_axis_aclk 125000000" if stream else "s_axi_aclk 100000000",
    }
    entries = {
        "AGENTS.md": "agents", "README.md": family + ".md",
        "fpga-project.toml": "project", "contracts/design.toml": family + ".toml",
        "rtl/top.v": family + ".v", "tests/tb.sv": family + "_tb.sv",
        "tools/run.py": "run.py", "tools/vivado.tcl": "vivado.tcl",
        "tools/route.tcl": "route.tcl", "constraints/ooc.xdc": family + ".xdc",
        ".gitignore": "ignore", ".gitattributes": "attributes",
    }
    output = {}
    from .ip_verify import RIGHTS
    for filename in RIGHTS:
        output[filename] = files("fpga_flow").joinpath("knowledge_data", "fpga-flow-ip", filename).read_bytes()
    entries.update({"README.zh-CN.md": family + ".zh-CN.md",
                    "docs/product-guide.md": family + ".guide.md",
                    "docs/product-guide.zh-CN.md": family + ".guide.zh-CN.md",
                    "docs/interface.drawio": family + ".drawio",
                    "docs/interface.svg": family + ".svg"})
    if not stream:
        entries["contracts/registers.toml"] = "registers.toml"
    for path, source in entries.items():
        content = resources.joinpath(source + ".in").read_text(encoding="utf-8")
        for variable, value in variables.items():
            content = content.replace(f"@{variable}@", value)
        if path.endswith(".toml"):
            tomllib.loads(content)
        output[path] = content.encode("utf-8")
    return output


def _check_destination(root: Path) -> None:
    for part in (root, *root.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError(f"Refusing linked project path: {part}")
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError(f"IP initialization requires an empty project directory: {root}")


def _repository(path: Path) -> Path | None:
    """Detect tool source archives, FPGA projects and Git checkouts, including worktrees."""
    for folder in (path, *path.parents):
        if ((folder / "fpga-project.toml").is_file()
                or (folder / "src/fpga_flow/cli.py").is_file()
                or (folder != Path.home() and (folder / ".git").exists())):
            return folder
    return None


def project_destination(start: Path, name: str, explicit: Path | None = None) -> Path:
    """Use a sibling of the current checkout or a child of a plain projects directory."""
    if explicit is None:
        start = start.expanduser().resolve(strict=True)
        owner = _repository(start)
        explicit = (owner.parent if owner else start) / name
    raw = explicit.expanduser().absolute()
    for part in (raw, *raw.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError(f"Refusing linked project path: {part}")
    destination = raw.resolve(strict=False)
    owner = _repository(destination)
    if owner:
        raise ValueError(f"An IP needs a separate repository outside {owner}. "
                         f"Choose an empty sibling directory such as {owner.parent / name}")
    return destination


def _init_git(destination: Path) -> None:
    # Isolate Git metadata until initialization and root verification both succeed.
    env = {key: value for key, value in os.environ.items() if key not in {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX",
    }}
    with tempfile.TemporaryDirectory(dir=destination, prefix=".git-init-") as temp:
        for command in (["init", "--quiet", "--initial-branch=main"],
                        ["rev-parse", "--show-toplevel"]):
            try:
                result = subprocess.run(["git", *command], cwd=temp, env=env, text=True,
                                        capture_output=True, timeout=30, check=True)
            except (subprocess.SubprocessError, OSError) as exc:
                raise ValueError(f"Cannot initialize Git repository: {getattr(exc, 'stderr', None) or exc}") from exc
        if not Path(result.stdout.strip()).samefile(temp):
            raise ValueError("Unexpected Git worktree root")
        if (destination / ".git").exists() or (destination / ".git").is_symlink():
            raise ValueError("Destination acquired Git metadata during initialization")
        (Path(temp) / ".git").rename(destination / ".git")


def initialize(root: Path, name: str, template: str, *, apply: bool = False,
               git_init: bool = False) -> dict:
    """Render the exact future file hashes without writing unless explicitly requested."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", name):
        raise ValueError("Use a 1–48 character IP name starting with a letter (ASCII letters, digits, _).")
    if name.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(COM|LPT)[1-9]", name.upper()):
        raise ValueError("Reserved device name")
    if template not in TEMPLATES:
        raise ValueError(f"Unknown template. Choose from {', '.join(TEMPLATES)}")
    if type(apply) is not bool:
        raise ValueError("apply must be a boolean")
    destination = Path(root).expanduser().absolute()
    if ".." in destination.parts:
        raise ValueError("Remove parent references from the destination")
    _check_destination(destination)
    if git_init:
        project_destination(destination.parent, name, destination)
    content = _render(name, template)
    if apply:
        directories = []
        written = []
        try:
            for folder in (*reversed(destination.parents), destination):
                if not folder.exists():
                    folder.mkdir()
                    directories.append(folder)
            _check_destination(destination)
            for path, data in content.items():
                target = destination / path
                if target.parent != destination and target.parent not in directories:
                    target.parent.mkdir()
                    directories.append(target.parent)
                with target.open("xb") as handle:
                    written.append(target)
                    handle.write(data)
            if git_init:
                _init_git(destination)
        except BaseException:
            for target in reversed(written):
                target.unlink(missing_ok=True)
            for folder in reversed(directories):
                try:
                    folder.rmdir()
                except OSError:
                    pass  # Never delete unrelated files if a concurrent writer appeared.
            raise
    return {
        "status": "created" if apply else "preview", "root": str(destination), "name": name,
        "template": template, "applied": apply,
        "git": {"initialize": git_init, "branch": "main" if git_init else None,
                "committed": False, "remote": None},
        "files": {k: hashlib.sha256(v).hexdigest() for k, v in content.items()},
        "next": f'fpga-flow ip review --root "{destination}"' if apply else "Repeat with --apply to create the files",
    }
