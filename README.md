# FPGAFlow

**FPGA Engineering for AI Agents**　·　`V2.0.1`　·　`Python ≥ 3.15`　·　[Apache-2.0](LICENSE)

[![CI](https://github.com/ArthurPan2026/FPGAFlow/actions/workflows/ci.yml/badge.svg)](https://github.com/ArthurPan2026/FPGAFlow/actions/workflows/ci.yml)
[![Documentation](https://github.com/ArthurPan2026/FPGAFlow/actions/workflows/documentation.yml/badge.svg)](https://github.com/ArthurPan2026/FPGAFlow/actions/workflows/documentation.yml)

**English** · [简体中文](README.zh-CN.md)　|　[Quick start](#quick-start) · [User guide](docs/index.md) · [Design principles](docs/principles.md) · [Case studies](docs/cases.md) · [Changelog](CHANGELOG.md)

**FPGAFlow is an FPGA design, verification, optimization, and delivery platform for AI agents. It combines a unified project model, reproducible experiment management, automated toolchain orchestration, and auditable verification evidence to help AI agents develop and optimize complex FPGA systems under limited computational resources.**

![Engineers and agents share a project manifest, execution engine and verification records](docs/figures/platform.svg)

[Editable overview](docs/figures/platform.drawio) · [Architecture](docs/architecture.md) · [Trace a request through the source](docs/walkthrough.md)

**V2.0.1**　Share a budget across checks. Before launching costly work, FPGAFlow checks remaining time and lists deferred stages and outstanding builds. [Scheduling](docs/agent-workflow.md) · [Changes](CHANGELOG.md)

## Why FPGAFlow?

After an RTL change, which tests should run first? Does yesterday’s implementation report still apply? If there is time for one more place-and-route run, which candidate should get it?

Simulation, synthesis, implementation, software builds and board tests often take place in different tools. To use a result, an engineer needs to know which sources and constraints the tool read and which board and operating mode the result covers.

FPGAFlow connects those records. Engineers declare inputs, dependencies, tool actions and acceptance criteria in `fpga-project.toml`, keeping their Tcl, Python and test scripts. An external agent queries the project, proposes changes and requests execution through the command-line interface (CLI) or Model Context Protocol (MCP). Each experiment leaves evidence for the next iteration and for human review.

| Capability | Engineering task | What to inspect |
| --- | --- | --- |
| [Project model](docs/architecture.md) | Inventory sources, IP and constraints | Inputs, unresolved references and project boundaries |
| [Agent coordination](docs/agent-workflow.md) | Plan checks for a change and hand off interrupted work | Plan IDs, blockers and checkpoints |
| [Tool orchestration](docs/simulation.md) | Compare simulators under the same stimulus | Valid cycles, first divergence and logs |
| [Experiment management](docs/principles.md) | Determine which stages must run again | Input fingerprints, tool versions and artifact hashes |
| [Budgeted optimization](docs/optimization.md) | Screen candidates before allocating implementation runs | Resource use, timing and outstanding checks |
| [Verification and delivery](docs/verification.md) | Check requirements against reports and delivered files | Coverage gaps, candidate patches and receipts |

## How an agent approaches an optimization

> Reduce the LED controller’s lookup table (LUT) count. Preserve its interface and behavior, meet or exceed baseline timing margins and allow at most three out-of-context implementations.

![Planning, evidence reuse, budget checks and the decision to iterate or submit for acceptance](docs/figures/agent-workflow.svg)

[Editable workflow](docs/figures/agent-workflow.drawio) · [Planning, authorization and recovery](docs/agent-workflow.md)

In an archived LED experiment, two candidates shared one baseline. A known-bad control was rejected before implementation. The three runs covered Original, Compact and the two-file Factored design. All three used Vivado 2025.2.1, an XC7Z020-CLG400-1 and a 100 MHz clock. These are routed, out-of-context (OOC) results.

| Design | LUTs | Flip-flops | Worst setup slack (ns) | Worst hold slack (ns) |
| --- | ---: | ---: | ---: | ---: |
| Original | 264 | 160 | 2.767 | 0.128 |
| Compact | 253 | 160 | 3.222 | **0.160** |
| Factored | **223** | 160 | **3.988** | 0.145 |

Factored used **41 fewer LUTs (15.5%)** than Original with the same flip-flop count. Compact had the most hold margin. Both met the hard limits. The declared LUT-first policy selected Factored.

The decision applies to this OOC experiment. The bundle preserves a proposed patch and its rationale. The maintainer decides whether to change production RTL. Full-system timing and board behavior require separate checks. [Review the experiment and its limits](docs/cases.md).

## Quick start

### 1. Run an offline example

Use Linux and Python 3.15 or later. After checkout and installation, the example runs without network access, Vivado, a board or an existing project.

```sh
git clone https://github.com/ArthurPan2026/FPGAFlow.git
cd FPGAFlow
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install .
fpga-flow --version
python examples/offline_review.py
```

```json
{"version":"2.0.1","unknown":"incomplete","forwarded":"passed","budget":"blocked","required":3,"signoff":false}
```

The [example](examples/offline_review.py) checks a read and write at the same address. An unknown value consumed one cycle later leaves the check `incomplete`. Returning the newly written value satisfies the forwarding policy. The final check reduces the budget to two runs. Scheduling three implementations is therefore `blocked` as expected. The example makes no hardware signoff decision.

### 2. Connect an existing project

If you have no manifest, run `fpga-flow inspect /path/to/project --make-manifest` and review the draft. With `fpga-project.toml` in place, run these queries from the project root.

```sh
fpga-flow brief --json
fpga-flow doctor --json
fpga-flow plan --json
```

Review recent results, the tool environment, stage order and reuse decisions. Confirm the target, inputs and budget before scheduling a build. See the [user guide](docs/index.md).

### 3. Connect an AI agent

Install the MCP extra from the FPGAFlow checkout. The second command shows how a client launches the stdio server. Substitute the absolute path to your project manifest.

```sh
python -m pip install '.[mcp]'
fpga-flow --project /path/to/project/fpga-project.toml mcp
```

Try this first request in the client.

> Call `project_brief` and `project_status`. Report the last successful run, missing verification evidence and the next recommended step. Do not launch a build or access a board.

## Case studies

| Project | Engineering question | Analysis |
| --- | --- | --- |
| LED controller | How should we trade area for setup and hold margin? | [Candidate selection](docs/cases.md#case-1) |
| Audio stream | Why did two samples differ in a passing comparison? | [Valid cycles](docs/cases.md#case-2) |
| Video IP | What do frame and pixel checks cover? | [Sample scope](docs/cases.md#case-3) |
| Zynq video system | Why did 1080p60 fail despite passing setup and hold? | [Pulse width](docs/cases.md#case-4) |

## Tools and environment

The core runs on Python. Install external tools according to the task. Simulation backends include Icarus Verilog, Verilator, GHDL and Vivado XSim. Formal workflows use Yosys, SBY and EQY. AMD hardware and software workflows use Vivado, Vitis, Bootgen and XSDB. Backend eligibility depends on the HDL, testbench and project settings.

Review the target and permissions for cross-project imports, deployment and flash operations. Run project scripts only in a trusted environment. Budgets apply to managed work. They cannot limit tools launched independently on the host.

## Documentation and verification

Use the [CLI and MCP reference](docs/reference.md) to find commands, agent tools and their operational effects.

- **Use the platform** · [User guide](docs/index.md) · [Agent workflow](docs/agent-workflow.md) · [Simulation and replay](docs/simulation.md) · [Optimization](docs/optimization.md)
- **Integrate a system** · [IP development](docs/ip-development.md) · [IP integration](docs/ip-catalog.md) · [Workspaces](docs/workspaces.md) · [UART acceptance](docs/uart-validation.md)
- **Understand and verify** · [Architecture](docs/architecture.md) · [Design principles](docs/principles.md) · [Source walkthrough](docs/walkthrough.md) · [Validation record](docs/validation.md) · [Run the checks](docs/verification.md)
- **Configure and extend** · [Host configuration](docs/fpga-flow.local.toml.example) · [Project skill](.agents/skills/fpga-flow/SKILL.md) · [IP skill](src/fpga_flow/knowledge_data/fpga-flow-ip/SKILL.md) · [Releases](https://github.com/ArthurPan2026/FPGAFlow/releases)

## License and contributions

FPGAFlow uses the [Apache-2.0 license](LICENSE). External tools and IP retain their own terms. When reporting a problem, include versions, minimal reproduction steps and expected and actual results. Remove credentials and private designs. See [notices](src/fpga_flow/knowledge_data/fpga-flow-ip/FPGAFlow-NOTICES.txt) and [project support](docs/rights.md).
