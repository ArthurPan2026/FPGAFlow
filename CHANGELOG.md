# Changelog

**English** · [简体中文](CHANGELOG.zh-CN.md)

## 2.0.0

Added the project brief, cross-entry implementation limits, checked multi-file projections, synchronous RAM diagnostics, timing path groups, XC7 BRAM placement counts and equal-budget search replay. The [architecture walkthrough](docs/walkthrough.md) includes an offline example and distribution checks.

Added bounded resource tradeoffs, advisory Pareto fronts, shared fast-plan budgets for sibling projects, packing metrics and design-review diagnostics. Fixed a Windows snapshot timestamp mismatch. Optimization bundles use audit format 2 and retain replay of historical policies.

This build integrates five development milestones. Projects now declare reviewed tool actions. Simulation, formal proofs, OOC measurement and local delivery have distinct evidence. Added staged recovery, independent timing review, constrained RTL transformations, cross-design evaluation and offline-verifiable optimization bundles. See the [optimization guide](docs/optimization.md).

Regenerate fast plans in schema 4. Independent diagnostics, shared execution budgets, proof outcome classification, comparable scenarios and offline decision review are available. Vivado sessions may be fused explicitly while retaining stage receipts. Prior experiments and archived checkpoints remain historical evidence. See [verification and delivery](docs/optimization.md).

## 1.5.0

The catalog is maintained by FPGAFlow. Starter projects and IP deliveries include license and attribution files for the FPGAFlow materials they contain.

The [IP development guide](docs/ip-development.md) covers AXI4-Stream and AXI4-Lite templates, early contract checks, requirement mapping, measured limits and verified local delivery. New IP projects default to separate sibling Git repositories with their own build directories. The wheel includes a project-local agent skill, cross-project engineering guidance, reviewed local contributions after verified fixes and eight synthetic replay models. Read-only MCP tools expose reviews, acceptance status, delivery plans and knowledge queries.

## 1.4.1

The FPGAFlow catalog now pins EmbeddedVideoIP 2.1.0. Generated Tcl and driver manifests distinguish video and PCM sources from sinks. TX connects a rate-matched audio monitor. RX keeps both outputs independent. DVI disables audio first. Legacy video entries have been removed. Regenerate integrations with the new manifest.

## 1.4.0

FPGAFlow adds a built-in IP catalog, paired hardware and driver downloads, SHA-256 verification, offline sync, version locks and rollback. Generate Vivado integration Tcl and a driver manifest with `fpga-flow ip generate`. The audio and video adapters check sample rates and connect the monitor stream. Existing workspaces can verify and reuse installed releases with `--reuse-installed`.

## 1.3.0

Workspaces accept custom hardware and driver archives via `ip_metadata_path`, `ps_metadata_path` and `component_xml_path`. An explicit component XML enables VLNV verification. Retained EmbeddedVideoIP defaults and tested the two EmbeddedAudioIP packages.

## 1.2.0

UART steps gained `metrics`, inclusive and exclusive bounds and equality. Checks reject malformed configurations before opening the port and reject missing, repeated, malformed or nonfinite values. `start_regex` and `result_regex` isolate results. `metrics.json` records decisions. Thresholds affect stage fingerprints. Use `poll_until` for repeatable queries and `delay_before` for delays.

Install with Python 3.15 or later from the downloaded assets.

```sh
sha256sum -c SHA256SUMS
python3.15 -m pip install 'fpga_flow-1.2.0-py3-none-any.whl[uart]'
fpga-flow --version
```

Legacy text and regex assertions remain supported. New fields require v1.2.0. See [UART validation](docs/uart-validation.md).

## 1.1.0

Zynq JTAG now uses XSDB exclusively. XSCT-only manifests fail before tool discovery. Deployment reuses SHA-256 dependency snapshots and rechecks bitstream, PS init and ELF before launch. The Zynq7000 RTL/HLS and PS example covers project-owned `vitis -s` platform scripts and incremental CMake/Ninja builds. The schema remains backward compatible.

## Earlier versions

- 0.3.1 added targeted release refresh with dependency checks and `mutable_inputs` for Vivado metadata.
- 0.3.0 introduced workspaces, shared locks and verified imports.
