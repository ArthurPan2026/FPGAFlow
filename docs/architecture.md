# FPGAFlow architecture

**English** · [简体中文](architecture.zh-CN.md)

## Execution

![Manifest, execution and evidence layers](figures/flow-overview.svg)

*Fig. 1. The application defines sources, tests and board behavior. The engine orders dependencies, checks reuse, locks resources and records each run.* [Draw.io source](figures/flow-overview.drawio)

| Step | Engine responsibility | What to review |
| --- | --- | --- |
| Read the manifest | Resolve `--project`, `--config` or `--workspace` and inventory XPR, BD, IP-XACT and source references. | Project root, target board and build inputs |
| Schedule stages | Run commands or tool adapters in dependency order. Capture standard output and errors in the run directory. | Stage order, reasons for reuse and tool versions |
| Access devices | AMD adapters handle JTAG and QSPI. The UART adapter runs declared commands and assertions. | Device identity, authorization and measured responses |


Zynq JTAG requires the XSDB Tcl CLI. XSCT-only stages fail before discovery. Project scripts run Vitis platform and domain APIs through `vitis -s` in their own environment, separate from Python 3.15.

## Workspace DAG

![Release, import, consumer build and deployment](figures/workspace-dag.svg)

*Fig. 2. Follow the arrows from the upper left through packaging, import, application build and deployment. The dashed line points to the workspace record. Regression is optional in this example. The workspace manifest defines the actual dependencies.* [Draw.io source](figures/workspace-dag.drawio)

`flow` calls a project stage. `artifact_import` checks release ZIP members, SHA256SUMS, version, VLNV, revision and source commit, records tree hashes before and after import and restores directories if replacement fails. Host locks protect shared `resources`. Failed nodes block descendants. Include optional nodes with `--include-optional`. See [workspaces](workspaces.md).

## Reuse and evidence

Command stages default to `PYTHONDONTWRITEBYTECODE=1` so Python imports leave source directories unchanged. A stage can override this setting explicitly. Keep generated caches outside input directories and declare any bytecode intended for delivery as an output.

`release --stage release` refreshes just the release when prerequisite caches are valid. Fingerprints include inputs, dependency artifacts, argv, tools, provider options and target identity. Reuse rechecks fingerprints and output hashes. Failed attempts remain separate from prior success.

`build/fpga-flow/runs/<run-id>/` contains run.json, logs and work/. The external index holds stage summaries and input locks. Query with `status`, `history`, `resume` and `watch`.

## Devices

The host overlay supplies local tool paths, endpoints and ports. The manifest defines target, stages, inputs and artifacts. `doctor` checks selected requirements. Use `--allow-destructive` for destructive deployment and `--allow-side-effects` for declared external effects. With `require_command_echo` at stage or step scope, assertions start after the current echo.

The core uses the standard library. Serial I/O uses optional PySerial. See [Linux and Windows verification](verification.md).
