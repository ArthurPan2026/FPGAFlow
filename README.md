# FPGAFlow

**English** · [简体中文](README.zh-CN.md)　|　[Quick start](#quick-start) · [Architecture walkthrough](docs/walkthrough.md) · [Agent workflow](docs/agent-workflow.md) · [Changelog](CHANGELOG.md)

**FPGAFlow helps AI agents design, verify, optimize and deliver FPGA projects.** Engineers declare sources, tools, dependencies and acceptance criteria in `fpga-project.toml`. Agents use that manifest to schedule Vivado, Vitis and open-source tools within a compute budget. Projects keep their existing Tcl, Python and test scripts.

After an RTL change, run `fpga-flow brief --json` to review recent results, then `fpga-flow plan --json` to see what must run again and which artifacts can be reused. Run both commands from a project root with a manifest. New users can start with the [offline example](#quick-start).


| Engineering task | What FPGAFlow does | What you can inspect |
| --- | --- | --- |
| [Develop standalone IP](docs/ip-development.md) | Start from a template or adopt an existing project. Review clock crossings, resets, interface assumptions and buffer capacity. | Design contracts, requirement coverage and missing evidence |
| [Iterate on RTL and software](docs/agent-workflow.md) | Select tests by changed path, verify input fingerprints and schedule simulation, synthesis, implementation and software builds. | Plans, cache decisions, logs and reports |
| [Plan simulations](docs/simulation.md) | Compare backends using the same suite, stimulus and signal validity rules. | First divergence, run IDs and replay records |
| [Evaluate RTL changes](docs/optimization.md) | Compare candidates under matched conditions and a fixed implementation budget. | Resource and timing metrics, outstanding checks and a reviewable patch |
| [Integrate released IP](docs/ip-catalog.md) | Pair hardware and driver packages, pin versions and settings, and generate Vivado integration scripts. | `fpga-flow.lock`, `integrate.tcl` and `drivers.json` |
| [Deploy and test on boards](docs/uart-validation.md) | Coordinate shared devices, deploy with XSDB over JTAG and check UART responses. | Board identity, command responses, metrics and verdicts |
| [Deliver and verify](docs/verification.md) | Review the release plan, assemble the requested files and verify evidence and digests. | Local bundle, `delivery.json` and `SHA256SUMS` |

## Architecture

![Project architecture](docs/figures/platform.svg)

[Editable diagram](docs/figures/platform.drawio) · [Trace a request through the source](docs/walkthrough.md)

## Quick start

### Install from source

Use Linux and Python 3.15 or later. Once installed, the example checks memory behavior and experiment budgets without Vivado, a board or an existing project. For [published builds](https://github.com/ArthurPan2026/FPGAFlow/releases), use the documentation at the corresponding tag.

```sh
git clone https://github.com/ArthurPan2026/FPGAFlow.git
cd FPGAFlow
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install .
fpga-flow --version
python examples/offline_review.py
```

Expect three verdicts. A `blocked` result means the budget check worked as intended.

| Field | Expected result | Reason |
| --- | --- | --- |
| `unknown` | `incomplete` | The consumer reads an unknown value one cycle after a same-address collision. |
| `forwarded` | `passed` | The next read returns the newly written value as the forwarding policy requires. |
| `budget` | `blocked` | A shared baseline and two candidates require three implementations. The budget allows two. |

The [example](examples/offline_review.py) reports `signoff=false` because it makes no hardware signoff decision.

### Optional example · Integrate EmbeddedVideoIP

Version 2.1.0 below identifies the IP. FPGAFlow remains at 2.0.0.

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
