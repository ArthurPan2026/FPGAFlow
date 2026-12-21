# FPGAFlow

**FPGA design, verification, optimization and delivery for AI agents.** Engineers and agents share project manifests, experiment records and verification evidence across Vivado, Vitis and open-source tools within a compute budget.

Start with the [project brief, implementation limits and candidate review](docs/optimization.md). Run `fpga-flow brief --json` in a configured project for recent results and recommended next actions. Read-only queries do not authorize deployment.

**English** · [简体中文](README.zh-CN.md)　|　[Quick start](#quick-start) · [IP development](docs/ip-development.md) · [Agent workflow](docs/agent-workflow.md) · [Releases](https://github.com/ArthurPan2026/FPGAFlow/releases)

Keep your Tcl, Python and test scripts. Declare their inputs, dependencies, tool versions and acceptance criteria in `fpga-project.toml`. Before launching a build, see **what must run again and which artifacts are reusable**. At delivery, trace each result to its source revision, toolchain, test record and file digest.

| Engineering task | What FPGAFlow does | What you can inspect |
| --- | --- | --- |
| [Develop standalone IP](docs/ip-development.md) | Start from a template or adopt an existing project. Review clock crossings, resets, interface assumptions and buffer capacity. | Design contracts, requirement coverage and missing evidence |
| [Iterate on RTL and software](docs/agent-workflow.md) | Select tests by changed path, verify input fingerprints and schedule simulation, synthesis, implementation and software builds. | Plans, cache decisions, logs and reports |
| [Integrate released IP](docs/ip-catalog.md) | Pair hardware and driver packages, pin versions and settings, and generate Vivado integration scripts. | `fpga-flow.lock`, `integrate.tcl` and `drivers.json` |
| [Deploy and test on boards](docs/uart-validation.md) | Coordinate shared devices, deploy with XSDB over JTAG and check UART responses. | Board identity, command responses, metrics and verdicts |
| [Deliver and verify](docs/verification.md) | Review the release plan, assemble the requested files and verify evidence and digests. | Local bundle, `delivery.json` and `SHA256SUMS` |

## Architecture

![Project architecture](docs/figures/platform.svg)

[Editable diagram](docs/figures/platform.drawio) · [Trace a request through the source](docs/walkthrough.md)

## Quick start

### Install from source

These commands use Linux and Python 3.15 or later. This development tree targets [2.0.0](CHANGELOG.md). See [optimization and local delivery](docs/optimization.md). For a published build, use the documentation at its release tag.

```sh
git clone https://github.com/ArthurPan2026/FPGAFlow.git
cd FPGAFlow
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install .
fpga-flow --version
python examples/offline_review.py
```

### Example: integrate EmbeddedVideoIP into an application

Install the HDMI transmitter from [EmbeddedVideoIP 2.1.0](https://github.com/ArthurPan2026/EmbeddedVideoIP/releases/tag/v2.1.0) in an empty directory. The first download needs network access. Package verification, offline sync from the cache and script generation all work without launching Vivado.

```sh
cd ..
mkdir VideoDemo && cd VideoDemo
fpga-flow ip info EmbeddedVideoIP
fpga-flow ip add EmbeddedVideoIP@2.1.0 --set EmbeddedVideoIP.DIRECTION=0
fpga-flow ip validate
fpga-flow ip sync --offline
fpga-flow ip generate
```

Expect `passed` from `ip validate`. Commit `fpga-flow.lock` in the application repository and ignore `.fpga-flow-ip/`. Source `.fpga-flow-ip/integrate.tcl` in an empty Vivado Block Design. The adjacent `drivers.json` lists driver sources, include paths and interface metadata.

| Instance configuration | Video interface | PCM interface | Reference clock |
| --- | --- | --- | --- |
| TX · `DIRECTION=0` | Input `s_axis_video` | Input `s_axis_audio_pcm` | 50 MHz |
| RX · `DIRECTION=1` | Output `m_axis_video` | Output `m_axis_audio_pcm` | 200 MHz |

For a receiver, repeat the installation in another empty directory with `EmbeddedVideoIP.DIRECTION=1`. Each instance has one direction. Supply clocks, resets, addresses and board connections in the application. TX can accept the EmbeddedAudioIP PCM monitor output at a matching sample rate. RX and the monitor are both sources and need separate connections. See the [integration guide](docs/ip-catalog.md).

## From design review to delivery

![FPGAFlow from project manifests to execution records](docs/figures/flow-overview.svg)

**Existing projects.** Run `fpga-flow inspect /path/to/project --make-manifest` for a read-only inventory and a draft manifest. Review the draft. In a project with `fpga-project.toml`, run `fpga-flow doctor` and `fpga-flow plan` to inspect tool paths, stage order and cache decisions. See [workspaces](docs/workspaces.md) for dependencies across repositories.

**New IP.** Preview a standalone Git project with `fpga-flow ip init MyBridge --template axis-async-bridge`. Add `--apply` to create it. Each IP lives in its own repository. The built-in catalog tracks only adapter metadata explicitly selected by FPGAFlow maintainers. User-developed IP stays outside the catalog. Share verified engineering methods through the knowledge base and keep project-specific data in its original repository.

**Acceptance and delivery.** In an IP project with design contracts, review design assumptions and test coverage before scheduling expensive runs.

```sh
fpga-flow ip review cdc
fpga-flow knowledge recommend
fpga-flow ip acceptance plan
fpga-flow ip delivery plan
```

Contract review checks declarations. Verify the implementation against netlists, constraints, post-route reports and required board tests. After testing, run `ip acceptance audit` to match evidence to the current inputs. Review `release-plan` before executing `release-run`. Use the default `ip-standard` preset or customize `[delivery]`. Recipients can check the bundle with `ip delivery verify DIR`. See [bilingual product guides and delivery](docs/ip-development.md).

## Connect agents and build hosts

Install the MCP extra with `python -m pip install '.[mcp]'` in the FPGAFlow checkout. This command serves one project over standard input and output. A client can also start it over SSH on a Linux build host.

```sh
fpga-flow --project /path/to/project/fpga-project.toml mcp
```

Agents can inspect stage status, prepare plans, record checkpoints and hand work over. Strict mode supports one-time approvals bound to a plan. Install the `uart` extra for serial access or the `docs` extra and [typesetting dependencies](docs/ip-development.md) for PDF output.

[Architecture](docs/architecture.md) · [Host configuration](docs/fpga-flow.local.toml.example) · [Project workflow skill](.agents/skills/fpga-flow/SKILL.md) · [IP development skill](src/fpga_flow/knowledge_data/fpga-flow-ip/SKILL.md) · [Testing and contributions](docs/verification.md)

## License and support

FPGAFlow is an independent open-source project licensed under [Apache-2.0](LICENSE). Research, teaching and commercial use are welcome. Each IP project specifies its own license. See [third-party notices](src/fpga_flow/knowledge_data/fpga-flow-ip/FPGAFlow-NOTICES.txt) and [project support](docs/rights.md).
