# FPGAFlow agent workflow

**English** · [简体中文](agent-workflow.zh-CN.md)

`fpga-project.toml` defines the project boundary, board, tools, stage graph, iteration rules, gates and delivery policy. A project can occupy a subdirectory of a Git repository. Runs store inventory, plans, logs and artifacts. Local state stores tasks, checkpoints, approvals and handoffs.

## Inventory and migration

`inspect` reads a directory or ZIP and reports paths, hashes and missing references across XPR, BD, IP, Tcl, XDC, HLS tests, SDK/Vitis sources, XSA, HDF, ELF, bitstreams, DCP and reports. For actual compilation order, `vivado-project-files` uses fixed [get_files](https://docs.amd.com/r/2025.2-English/ug835-vivado-tcl-commands/get_files) and [open_project -read_only](https://docs.amd.com/r/2025.2-English/ug835-vivado-tcl-commands/open_project) queries.

Review `manifest-preview` before `manifest-apply`, which backs up the original. Convert legacy fpga-flow.toml or schema-v1 via `migrate-config --apply`.

## Iteration and release

Use `checkpoint-begin` before editing. Path rules select stages and focused tests. Verify the dependency and hash decisions and record results with `checkpoint-complete`. Rollback preserves later manual changes as conflicts.

`release-plan` previews gates, blockers, cache decisions and artifacts using Git, declared contents, configuration, tools, target, dependencies and version. `release-run` rechecks identity and produces delivery.json, a deterministic local bundle and an auditable patch. Push, PR, publication and flashing remain separate.

With `iteration.strict_mode` or `release.strict_mode`, plan first. The user runs `approve-plan` interactively for a single-use approval ID bound to the plan hash.

## Tools and remote MCP

Set toolchain_roots in fpga-flow.local.toml or use discovery under /tools/AMDDesignTools for Vivado, Vitis and XSDB. `doctor` records resolved paths and versions. Use XSDB for JTAG and `vitis -s <script.py>` for platforms and domains. Export a CMake toolchain for Ninja. Launch remote stdio over SSH as follows.

```toml
[mcp_servers.fpga-flow]
command = "ssh"
args = ["linux-build-host", "/path/to/fpga-flow", "--project", "/path/to/project/fpga-project.toml", "mcp"]
```

For 2018.2 SDK projects, inspect versions, local IP, bitstream, DCP, sources and build order. Missing HDF/XSA or ELF blocks original reproduction. For migration rebuild in current Vivado, export XSA, then [create and verify a fresh platform](https://docs.amd.com/r/2025.2-English/ug1400-vitis-embedded/Creating-a-Platform-Component-from-XSA) and application.

Ross Skills guide the agent. FPGAFlow forwards explicit AMD searches and configured read-only Vivado diagnostics and records declared commands and tool versions.
