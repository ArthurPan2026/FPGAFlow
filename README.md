# FPGAFlow

**English** · [简体中文](README.zh-CN.md)

FPGAFlow is an independent project. Vendor names identify the tools and interfaces it works with.

FPGAFlow runs FPGA builds, tests and board deployments from a project manifest. Developers and automation share a dependency graph and can trace each run to its inputs, outputs and verification results.

## Features and version

This source tree documents [v1.5.0](CHANGELOG.md), including [Vivado IP development and delivery](docs/ip-development.md). Check [GitHub Releases](https://github.com/ArthurPan2026/FPGAFlow/releases) for published versions and use the documentation matching your installation.

- Inventory existing projects, locate tools and preview stage dependencies.
- Verify cached outputs, import shared IP across projects and lock shared boards.
- Run simulations, XSDB deployment and UART checks from the CLI or MCP.

![Execution from manifests to recorded evidence](docs/figures/flow-overview.svg)

[Architecture and editable diagrams](docs/architecture.md)

## Install

Use Python 3.15 or later. Choose the base package or the MCP extra.

```sh
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install .
python -m pip install '.[mcp]'
fpga-flow --version
```

## Quick start

Inspect sources or a ZIP without changing the project. Use migration for an existing legacy configuration. Run doctor and plan against the reviewed project manifest.

```sh
fpga-flow inspect /path/to/project --make-manifest
fpga-flow migrate-config --source /path/to/old/fpga-flow.toml
fpga-flow --project /path/to/project/fpga-project.toml doctor
fpga-flow --project /path/to/project/fpga-project.toml plan
```

Preview the schema-v2 manifest before applying it.

```sh
fpga-flow manifest-preview --project-root /path/to/project --manifest /tmp/fpga-project.toml
fpga-flow manifest-apply --project-root /path/to/project --manifest /tmp/fpga-project.toml
```

Runtime commands read schema-v2 `fpga-project.toml`. Migration from 0.3.1 preserves a local backup and reports unmapped fields.

## Build and verify

For `amd.uart.commands`, require a unique zero error count with `metrics = [{ name = "errors", equals = 0 }]`. See [UART validation](docs/uart-validation.md).

Start a checkpoint before editing declared files. The default fast plan maps changes to tests and explains which stages run, reuse artifacts or skip. Mark a checkpoint passed only after the run succeeds.

```sh
fpga-flow --project fpga-project.toml task-start --goal "Implement the feature"
fpga-flow --project fpga-project.toml checkpoint-begin --label "iteration 1" --paths src/top.v fpga-project.toml
fpga-flow --project fpga-project.toml fast-plan --base-revision HEAD~1 --rationale "RTL and targeted simulation"
fpga-flow --project fpga-project.toml fast-run --plan-id <plan-id>
fpga-flow --project fpga-project.toml checkpoint-complete --checkpoint-id <id> --passed --run-id <run-id>
```

Rollback restores only checkpoint paths, preserving subsequent manual changes as conflicts. Logs and artifacts remain in the run directory.

## Release

Use a reviewed plan and an explicit project version. Required gates and selected suites run before delivery. `delivery.json` records source identity, tool versions, target, results, hashes and local package.

```sh
fpga-flow --project fpga-project.toml release-plan --version 1.2.0
fpga-flow --project fpga-project.toml release-run --plan-id <plan-id>
```

## MCP and AMD tools

Start the stdio server for a project.

```sh
fpga-flow --project /path/to/project/fpga-project.toml mcp
```

MCP supports inventory, manifest review and apply, doctor, iteration and release, status, history, rollback, handoff, AMD document search and read-only Vivado diagnostics. `vivado-project-files` uses `open_project -read_only` for compilation order. A Windows client can start the Linux server over SSH. Configure paths and forwarding in [fpga-flow.local.toml](docs/fpga-flow.local.toml.example).

Use `xsdb` with `amd.zynq.jtag`. Manage Vitis platforms and domains in project-owned `vitis -s <script.py>` scripts. Export the platform toolchain for incremental CMake/Ninja builds. A separate `program_flash` provider handles QSPI.

## Documentation

[UART](docs/uart-validation.md) · [Verification](docs/verification.md) · [Agent workflow](docs/agent-workflow.md) · [Architecture](docs/architecture.md) · [Workspaces](docs/workspaces.md) · [Agent skill](.agents/skills/fpga-flow/SKILL.md) · [Changelog](CHANGELOG.md)

## FPGAFlow IP catalog

[EmbeddedAudioIP](https://github.com/ArthurPan2026/EmbeddedAudioIP) · [EmbeddedVideoIP](https://github.com/ArthurPan2026/EmbeddedVideoIP)

Use the catalog maintained by FPGAFlow. Omit either package for a standalone installation.

Alternatively, place the [dependency manifest](examples/ip-catalog/fpga-ip.toml) in the project root and run `fpga-flow ip sync`. Existing locked versions and settings must agree.

```sh
fpga-flow ip list
fpga-flow ip info EmbeddedVideoIP
fpga-flow ip add EmbeddedAudioIP@0.3.0 EmbeddedVideoIP@2.1.0
fpga-flow ip validate
fpga-flow ip sync --offline
fpga-flow ip generate
```

Commit `fpga-flow.lock` and ignore `.fpga-flow-ip/`. Prime the cache online or from local archives before offline sync. Default releases use `ArthurPanFPGA`. To use a trusted local build in a fresh directory run `fpga-flow ip add EmbeddedAudioIP --manifest ../EmbeddedAudioIP/contracts/ip-manifest.toml --local /path/to/release --offline`. Provide paired ZIPs and SHA256SUMS.

Override settings with `--set EmbeddedAudioIP.RATE=48000`. For video TX (DIRECTION=0), SUPPORTED_VICS defaults to 511 and must include bit 0. Match the monitor rate. For RX add `--set EmbeddedVideoIP.DIRECTION=1` to the install command. The incoming rate is measured. RX and monitor are independent sources and remain separate. Source `.fpga-flow-ip/integrate.tcl` in an empty block design and read the adjacent `drivers.json`. The joint TX template connects PCM and its clock. Supply board pins, reset, addresses and video externally. Run `examples/ip-catalog/check.tcl` in batch with the generated script and a fresh output directory.

Use `ip outdated` to compare catalog versions, `ip update` for compatible replacements and `ip rollback` to restore the prior selection. Regenerate after changes. MCP exposes read-only `ip_catalog` and `ip_validate`. Preview existing workspaces with `fpga-flow --workspace fpga-workspace.toml --reuse-installed plan` and use the same option with `run`. Reuse requires exact installed trees, versions and hashes.

## Development

```sh
PYTHONPATH=src python3.15 -m unittest discover -s tests -v
python3.15 -m build
```

Licensed under [Apache-2.0](LICENSE).

Research, teaching and commercial use are welcome. See [license scope and third-party notices](src/fpga_flow/knowledge_data/fpga-flow-ip/FPGAFlow-NOTICES.txt) and [project support](docs/rights.md).
