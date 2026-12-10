# FPGAFlow 1.1 Agent Workflow

FPGAFlow 1.1.0 is an external-agent workflow coordinator. The model interprets the goal and evidence; FPGAFlow constrains project scope, records decisions, selects checks, verifies cached artifacts, runs declared commands, maintains rollback checkpoints and packages stable deliveries.

## Architecture and scope

- One project-owned file, `fpga-project.toml`, contains the project identity, targets, toolchain requirements, custom stage DAG, iteration rules, release gates and delivery policy.
- Inventory, intake reports, plans, run records and build products are generated. Task journals, checkpoints, approvals and handoff exports live under the host-local state directory.
- A project root can sit below a larger Git root. Flow treats the project root as the boundary for project inputs and delivery; it does not include unrelated parent-repository changes.
- Existing project structure stays intact. Agent-proposed directory moves are a separate reviewed change.
- Flow does not contain a model or model credentials. It can call configured AMD Ross documentation and Vivado diagnostic MCP services.

## Intake

`inspect` accepts a directory or ZIP and records path, digest, parser and confidence for recognized evidence. It discovers Vivado XPR/BD/IP/Tcl/XDC, HLS source and test files, SDK/Vitis sources, XSA/HDF, ELF, bitstreams, checkpoints and reports. It reports missing imports and uncertain dynamic Tcl inputs. It executes no project scripts. Once the Agent has reviewed the project plan, it may request the constrained Vivado inventory tool; that opens an in-project XPR with `-read_only` and asks Vivado for `get_files -compile_order` sources and constraints. It does not expose arbitrary Tcl. AMD documents that `get_files -compile_order` and `-used_in` return Vivado's resolved source/constraint order, and `open_project -read_only` opens an XPR without changing it ([UG835 get_files](https://docs.amd.com/r/2025.2-English/ug835-vivado-tcl-commands/get_files), [UG835 open_project](https://docs.amd.com/r/2025.2-English/ug835-vivado-tcl-commands/open_project)).

Use the report to build a custom stage DAG from the commands the project already uses. Add an explicit test stage or suite for every functional area that needs a fast gate. `manifest-preview` produces a unified diff; `manifest-apply` writes only after review and protects an existing file with a host-local backup.

For schema-v1/0.3.1 conversion, `migrate-config` produces a proposal and records fields that cannot be mapped. `--apply` writes the unified file, backs up replaced contents and archives a superseded `fpga-flow.toml`. Runtime operations require schema version 2.

## Fast iteration

Fast is the default development mode. Each project maps paths to stages and focused suites. The Agent may add checks for this task; Flow validates stage names, dependencies and exact input hashes, then reports which work will run, reuse cache or be skipped.

The smallest check that can establish the requested behavior is required. If the plan has no functional gate, it stays in `needs-fast-gate`; the Agent should choose the shortest trustworthy check or report that the change is not verified. Full synthesis, implementation, timing, board test and broad regression are included only when the objective or a required project policy demands them.

The Agent opens a checkpoint before editing and completes it after checks. A rollback restores only declared paths whose current hashes still match the Agent's recorded after-state. Later user edits become conflicts and are left untouched. Failed run logs and artifacts remain available.

## Stable release

A stable release uses a Git commit when available plus a content snapshot over declared project inputs, config, tool versions, target, dependencies, gates and version label. Required gates run; optional suites run only when selected. Matching fingerprints and valid output hashes can be reused.

`release-plan` is read-only and includes blockers, gates, cache reasons and output expectations. `release-run` verifies that source/config identity did not change, executes the approved plan, writes `delivery.json`, creates a local deterministic bundle and includes an auditable patch when available. Remote pushes, PRs, public releases and board writes remain separate operations with separate authorization.

## Strict mode

When `iteration.strict_mode` or `release.strict_mode` is true, direct CLI build/validate/deploy/release execution is rejected. The Agent must submit a plan; a human issues a short-lived, one-use approval for the exact plan hash in an interactive terminal. Board writes, pushes and publication are separate. A strict deployment must run where the Agent cannot bypass FPGAFlow to use toolchain, board or publishing credentials directly.

## Toolchains and SSH

The host-local `fpga-flow.local.toml` can specify `toolchain_roots`; FPGAFlow also checks `/tools/AMDDesignTools` when present. It searches known AMD layouts, so a shell with a minimal `PATH` can still resolve `Vivado/bin/vivado`, `Vitis/bin/vitis` and related tools. `doctor` records the resolved binary and reported version. FPGAFlow never downloads or installs licensed AMD tools.

Zynq JTAG uses the XSDB Tcl CLI and requires the `xsdb` toolchain. A stage that declares XSCT is rejected before probing tools or touching the board. Vitis Python APIs are project-owned: invoke them with `vitis -s <script.py>` for platform and domain management. The Flow process itself continues to use Python 3.15; do not import Vitis modules into that interpreter. Application stages may call CMake/Ninja directly using the toolchain exported by the Vitis platform to preserve incremental builds.

A Codex/MCP host can use an SSH stdio command to start the project-bound server on the Linux build host. Example shape (use the host's installed executable and project path):

```toml
[mcp_servers.fpga-flow]
command = "ssh"
args = ["ubuntu-FPGA", "/home/pzy/.local/bin/fpga-flow", "--project", "/home/pzy/Projects/Example/fpga-project.toml", "mcp"]
```

SSH carries MCP stdin/stdout; tool execution and credentials stay on the SSH host. Configure SSH to suppress shell banners on protocol stdout. Do not place secrets in the project manifest or handoff.

## Legacy 2018.2 SDK projects

The intake report identifies the XPR/Vivado version, local IP, existing bitstream/DCP/report evidence, SDK source, README conversion order, and separate original-reproduction and modern-Vitis migration paths. It marks original rebuild blocked when the HDF/XSA or ELF is missing. `doctor` then checks whether the configured tool host has the required Vivado/SDK version. Keep modern migration as a proposal until a fresh XSA and new Vitis application have been built and validated. The modern route is to rebuild the hardware with an available Vivado release, export a fresh XSA, then create and validate a Vitis platform and application against that XSA ([AMD Vitis UG1400](https://docs.amd.com/r/2025.2-English/ug1400-vitis-embedded/Creating-a-Platform-Component-from-XSA)). Reuse of an old bitstream is not evidence that this route was reproduced.

## AMD Ross boundary

Ross Skills provide methodology to the Agent. FPGAFlow's documentation bridge forwards explicit AMD doc-search calls; its Vivado diagnostic bridge only allows the configured read-only session/status/log/history tools. It does not proxy arbitrary Tcl. Project stages still execute declared commands through FPGAFlow and record toolchain versions.
