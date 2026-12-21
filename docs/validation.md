# V2.0.0 validation record

[简体中文](validation.zh-CN.md) · [Home](../README.md)

[Case studies](cases.md) · [Reproduction guide](verification.md) · [Audited commit](https://github.com/ArthurPan2026/FPGAFlow/commit/bcc5811f63e77db5bcd2cd9564faeb6950fe49fe)

This page records one local audit of `bcc5811`. Documentation and packages can change under the same version. Record the commit, package digest, OS, dependencies and tools when comparing results. For later automation see [GitHub Actions](https://github.com/ArthurPan2026/FPGAFlow/actions).

| Check | Observation | Interpretation |
| --- | --- | --- |
| Linux / Python 3.15 | 479 passed, 2 skipped | Windows-specific behavior skipped |
| Windows / Python 3.15 | 444 passed, 37 skipped | Optional packages, tools, privileges and platform semantics |
| Cross-platform review | 481 matched test names | Each passed on at least one host |
| Interfaces | 102 CLI calls, 48 invalid inputs, 51 MCP tools | Includes expected refusals and unconfigured paths |
| Simulation reuse | Five fresh runs and five reuse requests | No simulator commands launched on reuse |
| Bundle review | Four altered copies rejected | Changes to selection, resource values, patch and RTL |

Linux main-process coverage was 77.12% of statements and 67.15% of branches. It excludes subprocesses, Windows and independent tool runs. The Windows rerun isolated host-injected Git configuration in the test process. IP scaffolding tests need a writable temporary directory outside project repositories.

The LED, audio, video and VHDL pacing tests used different backends. GHDL and XSim ran the pacing test independently. This does not establish cycle equivalence for the entire system. See [four cases](cases.md) for simulation, archival timing and delivery checks.

## Limits

Live AMD documentation and Vivado MCP diagnostics were unconfigured. The read-only Vivado project query used local tools. This audit did not rebuild every DCP index or perform a fresh full-system implementation, board download, serial measurement, flash write, power cycle or certification. Software tests do not establish board acceptance for an individual design.
