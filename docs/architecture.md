# FPGAFlow architecture

**English** · [简体中文](architecture.zh-CN.md)

## Execution

![Manifest, execution and evidence layers](figures/flow-overview.svg)

*Fig. 1. Projects define files and board behavior. The engine manages dependencies, fingerprints, caches and locks.* [Draw.io source](figures/flow-overview.drawio)

The CLI selects `--project`, `--config` or `--workspace`. Inventory reads XPR, BD, IP-XACT and explicit sources. The stage engine orders dependencies, runs argv commands or invokes providers and streams stdout and stderr to the run directory. AMD providers handle JTAG and QSPI. UART runs project assertions.

Zynq JTAG requires the XSDB Tcl CLI. XSCT-only stages fail before discovery. Project scripts run Vitis platform and domain APIs through `vitis -s` in their own environment, separate from Python 3.15.

## Workspace DAG

![Release, import, consumer build and deployment](figures/workspace-dag.svg)

*Fig. 2. Dependencies carry artifact identity. Consumer tests are optional.* [Draw.io source](figures/workspace-dag.drawio)

`flow` calls a project stage. `artifact_import` checks release ZIP members, SHA256SUMS, version, VLNV, revision and source commit, records tree hashes before and after import and restores directories if replacement fails. Host locks protect shared `resources`. Failed nodes block descendants. Include optional nodes with `--include-optional`. See [workspaces](workspaces.md).

## Reuse and evidence

Command stages default to `PYTHONDONTWRITEBYTECODE=1` so Python imports leave source directories unchanged. A stage can override this setting explicitly. Keep generated caches outside input directories and declare any bytecode intended for delivery as an output.

`release --stage release` refreshes just the release when prerequisite caches are valid. Fingerprints include inputs, dependency artifacts, argv, tools, provider options and target identity. Reuse rechecks fingerprints and output hashes. Failed attempts remain separate from prior success.

`build/fpga-flow/runs/<run-id>/` contains run.json, logs and work/. The external index holds stage summaries and input locks. Query with `status`, `history`, `resume` and `watch`.

## Devices

The host overlay supplies local tool paths, endpoints and ports. The manifest defines target, stages, inputs and artifacts. `doctor` checks selected requirements. Use `--allow-destructive` for destructive deployment and `--allow-side-effects` for declared external effects. With `require_command_echo` at stage or step scope, assertions start after the current echo.

The core uses the standard library. Serial I/O uses optional PySerial. See [Linux and Windows verification](verification.md).
