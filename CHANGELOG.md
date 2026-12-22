# Changelog

**English** · [简体中文](CHANGELOG.zh-CN.md)

## 2.0.1

- Projects can select focused checks, budgeted stages and separately tracked builds in `verification.json`. Explicit suites, dependencies and release requirements remain in effect.
- Share one budget across fast plans and `validate --budget-id ID`. Admission uses successful uncached timings. Work that cannot fit returns `incomplete` with deferred stages. Use `--full-reason` for deliberate direct regression.
- MCP adds `validate_bounded`. Plans report coverage and cost sources. Regenerate fast plans after upgrading.

[Agent guide](https://github.com/ArthurPan2026/FPGAFlow/blob/v2.0.1/docs/agent-workflow.md) · [中文说明](https://github.com/ArthurPan2026/FPGAFlow/blob/v2.0.1/CHANGELOG.zh-CN.md)

## 2.0.0

### Plan and execute

- Inspect recent evidence with `brief`. Fast plans use schema 4. Regenerate executable plans after upgrading.
- Track shared implementation budgets across entry points and sibling projects. Projects declare the tool actions they permit. Vivado can share a session across stages while retaining separate receipts and recovery points.
- Inspect multi-file source units, synchronous RAM behavior, timing paths and XC7 block RAM placement. Compare search strategies under equal budgets. Try the [offline example](docs/walkthrough.md).

### Evaluate and deliver

- Compare candidates under matched scenarios. Review resource tradeoffs, Pareto fronts, constrained RTL changes and cross-design experiments in the [optimization guide](docs/optimization.md).
- Keep simulation, proof, out-of-context implementation and board evidence separate. Optimization bundles use audit format 2 and preserve historical decision rules for replay.

### Validation fixes

- Cross-check imported hardware results against original timing and DRC reports. Reject inconsistent metrics, ambiguous output mappings and inputs that change during import.
- Report malformed proof steps and the earliest stream mismatch. Preserve global `--json` settings and return blockers when MCP rejects a blocked fast plan.
- Resolve Vivado from the host path when no explicit tool entry is present. Include XPR provenance in IP repository entries and handle Windows snapshot timestamps consistently.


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
