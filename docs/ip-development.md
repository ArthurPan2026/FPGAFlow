# Develop and deliver a Vivado IP

**English** · [简体中文](ip-development.zh-CN.md)

Use FPGAFlow 2.0.1 and Python 3.15 or later. The wheel includes the templates, skill and knowledge base for offline use. Run the design checks before starting Vivado. For an existing producer, keep its build scripts and start with the contract review. To consume published IP, see the [catalog instructions](ip-catalog.md).

## Prepare and verify a Product Guide

Inspect whole pages before adjusting pagination. To keep a section with its figure or table, put `<!-- pagebreak -->` in its own paragraph before the level-two heading. Check both editions after repagination.

New projects use the professional bilingual profile. Install the `[docs]` extra from the same FPGAFlow wheel, Pango, Noto Sans, Noto Sans CJK SC and DejaVu Sans Mono before rendering or packaging. Checking and review work without the renderer. Existing producers can opt in with the table below.

```sh
fpga-flow ip docs plan
fpga-flow ip docs check
fpga-flow ip docs review
fpga-flow ip docs render
fpga-flow ip docs build
```

```toml
[documentation]
profile = "professional"
languages = ["en", "zh-CN"]
primary_language = "en"
display_width = 910
rtl = "rtl/top.v"
```

`minimal` uses the README. `standard` uses bilingual Markdown guides. `professional` defaults to PDF and Vivado registration of the primary edition. Override `pdf`, `embed` and languages as needed. The primary language must be selected and embedding requires PDF. Use `README.md` and `docs/product-guide.md` with `.zh-CN` before the extension for Simplified Chinese. Standalone images receive numbered captions. A bold paragraph before a table supplies its caption. Preview and build use separate directories under `build/fpga-flow/docs`. Disabling PDF selects HTML.

Set `rtl` only for fixed-width ANSI Verilog tops with individually declared ports. Start port rows with name, IN/OUT/INOUT and decimal width. An optional `registers` TOML file supplies `[[register]]` entries. The first four register columns correspond to `offset`, `name`, `access` and `reset`. Verify side effects separately and review parameterized modules in their elaborated configurations.

The read-only MCP tool `ip_docs_review` checks local references, unfinished text, selected bilingual facts, diagram sources and declared tables. Engineering signoff remains pending until implementation and layout review. The template package stage registers the primary PDF under `ip_repo/doc` in the IP ZIP and includes alternate editions under `docs`. Existing producers must integrate packaging and declare its inputs. Embedded delivery checks the IP-XACT reference, hashes and documentation sources. Standalone guides preserve local cross-file links as text only. Include the information needed for offline use.

## Create a project

Each IP owns its project directory, Git repository and build outputs. Run the commands below from the common parent directory. Preview the path and hashes first. The second command writes a new or empty directory and initializes Git on main without staging, committing or configuring a remote. From inside FPGAFlow or an existing checkout, the default destination is a sibling directory. Pass `--root` for another standalone location. Nested destinations are rejected.

Installing the optional skill creates `.agents/skills/fpga-flow-ip` in the project. A differing installation is preserved. Compare the files before updating a customized skill.

```sh
fpga-flow ip init MyBridge --template axis-async-bridge
fpga-flow ip init MyBridge --template axis-async-bridge --apply
cd MyBridge
git rev-parse --show-toplevel
fpga-flow skill info fpga-flow-ip
fpga-flow skill install fpga-flow-ip --root .
fpga-flow skill doctor fpga-flow-ip --root .
```

| Template | Reference behavior | Change before reuse |
| --- | --- | --- |
| `axis-async-bridge` | 32-bit AXI4-Stream, TLAST and one TUSER bit, 100 and 125 MHz clocks, 32 entries | Check source backpressure, continuous clocks and the common reset. Hold reset for at least 40 cycles of each clock. Buffered transfers are discarded. |
| `axi4-lite-peripheral` | One 32-bit register at offset zero, byte strobes and SLVERR on other offsets | Define address decoding, read/write collision behavior and outstanding transaction limits. |

The examples target Vivado 2025.2.1 and xc7z020clg400-1. Align the top, clocks, device, version, assertions, tool scripts and declared outputs when adapting the example.

## Check assumptions before writing RTL

In `fpga-project.toml`, use `[ip.features]` to describe the design and `[ip.contracts]` to point to `contracts/design.toml`. Declare each clock, its reset and its relationships. For every crossing identify the payload, loss policy and mechanism. Define acceptance, completion and reset behavior for transactions. Map each `[[requirements]]` entry to real tests such as `tests = ["sim"]`.

```sh
fpga-flow ip inspect
fpga-flow ip review
fpga-flow ip review cdc
fpga-flow ip analyze fifo
fpga-flow knowledge recommend
fpga-flow knowledge search "async fifo"
fpga-flow knowledge show FIFO-003
fpga-flow knowledge audit
fpga-flow knowledge replay
```

`ip inspect` summarizes the project, workflow, delivery and recommendations. Mark a review focus with `architecture`, `cdc`, `rtl` or `constraints`. The full contract is still checked. Use `ip analyze` with `fifo`, `clocks`, `throughput`, `counters` or `timing`. These commands check declarations and calculate budgets. Inspect the actual RTL, synthesis results, CDC paths, applied constraints and routed timing separately.

For example, the bridge depends on a producer that can wait. If a live source cannot pause, bound the maximum service gap, initial fill and drift. At 100 million beats/s a 1 µs output stall admits 100 beats, already beyond 32 empty slots. Exercise that stall in simulation. Sustained excess input needs rate control or an explicit loss policy.

Shared guidance covers transferable engineering principles. Keep logs, versions, measurements, exceptions and thresholds in the owning project. Each entry states a principle (`principle`), applicability (`when`), verification method (`check`) and limits (`boundary`). Recommendations match features and require every tag listed in `requires`. For example, frame configuration binding applies to streams with frame semantics and runtime configuration. Use `knowledge search` to find entries outside the current feature set.

`knowledge audit` validates the records and counts entries by stage. `knowledge replay` checks synthetic models of reset polarity, frame configuration, queue conservation, minimum transaction separation, vacuous properties, counter wrap, synthesis structure and deployment identity. Each model exercises valid, invalid and inapplicable inputs. These checks do not establish product acceptance.

## Collect evidence

```sh
fpga-flow ip acceptance plan
fpga-flow ip delivery plan
fpga-flow doctor
fpga-flow plan
fpga-flow validate --suite host
fpga-flow validate --suite sim
fpga-flow build --stage package --with-deps
fpga-flow ip acceptance status
fpga-flow ip acceptance audit
```

Inspect planned coverage and delivery contents first. The host suite checks source consistency. Simulation uses XSim. Packaging launches a separate Vivado process to import the unzipped IP in a clean project and generate targets. Inspect acceptance status and audit the evidence against current inputs. A requirement mapped to a passing stage still depends on the quality of its assertions. Add negative tests, implementation, board or instrument checks wherever required by the product.

The three acceptance commands launch no project stages. For a valid plan with missing or stale results, `status` reports `incomplete` and `audit` reports `blocked`. Inspect the blockers and rerun the affected stages.

Both templates run `route` before packaging. They synthesize, place and route out of context using reference BUFG sites, then check internal endpoints, routing, setup, hold and pulse width. The bridge also checks two XPM reset synchronizers and two Gray pointer skew constraints. Review the expected topology and report format when porting to another Vivado version. Verify system clocks and board I/O delays in the consumer.

The templates set WNS, WHS and WPWS limits to 0 ns. Adjust an existing metric for the project budget, for example to require 0.20 ns of WNS. A custom stage must declare the exact JSON path in its `outputs` and extract measured values from its report.

```toml
[[ip.acceptance.metrics]]
stage = "route"
report = "build/fpga-flow/ooc.json"
key = "wns_ns"
min = 0.20
```

Use a finite numeric top-level field. Specify inclusive `min` and/or `max`, or use `equals` alone. The gate checks the recorded output hash and rejects missing or out-of-range values. Include every requirement test and metric producer in the release scope. Verify units and report provenance in the adapter.

## Choose and verify the delivery

With no explicit delivery request, use `ip-standard`. This includes `README.md`, `README.zh-CN.md` when present, the declared contracts and the bundle artifacts. Without a bundle artifact map the default can infer build-stage ZIP outputs. For a custom request, replace the template's `[delivery]` table with the following. Use project-relative paths and unique filenames. Each artifact must be the logical output of exactly one selected stage.

```toml
[delivery]
preset = "custom"
documents = ["README.md", "contracts/design.toml"]

[delivery.artifacts]
vivado_ip = "build/fpga-flow/releases/MyBridge-1.0.0-vivado.zip"
```

```sh
fpga-flow ip delivery plan
fpga-flow release-plan --version 1.0.0
fpga-flow release-run --plan-id ID
fpga-flow ip delivery verify DIR
```

Review the plan, replace `ID` with its returned identifier and `DIR` with the resulting local delivery directory. Replan after changes. The IP delivery includes `acceptance.json`, `verify.py`, `delivery.json`, `SHA256SUMS`, `FPGAFlow-LICENSE.txt` and `FPGAFlow-NOTICES.txt`. No source patch is added. Inspect the packaged IP itself for source content and licensing before distribution. External publication and board programming are separate operations.

Agents can inspect the project through read-only MCP tools `ip_design_review`, `ip_acceptance_status`, `ip_delivery_plan`, `knowledge_search` and `knowledge_recommend`. Keep user requirements, observed results and remaining verification gaps distinct in the handoff.

## Capture reusable engineering lessons after a fix

After each verified fix, the agent must identify transferable lessons before handoff. Search first and reference an existing entry when it already covers the issue. Add or refine new guidance, verify it, then record the disposition, ID and checks using `task-update --task-id ID --decision TEXT`. Keep project-specific details and unconfirmed hypotheses in project records. Document any pending contribution and its next action.

For an installed wheel, prepare a single reviewed entry in `lesson.toml`. Review the preview for applicability, exceptions, duplicate concepts and private details. Structural checks cannot establish generality.

```toml
[QUEUE-101]
title = "核对取消后的队列容量"
kind = "pattern"
stage = "verification"
features = ["buffers", "cancellation"]
requires = ["buffers", "cancellation"]
principle = "取消操作只能归还仍由该事务持有的容量。"
when = "取消与正常完成可能并发。"
check = "让同一事务的完成和取消同拍抵达，核对可用容量只恢复一次。"
boundary = "允许延迟归还时在约定的完成边界核对，不能强制要求当拍恢复。"
```

```sh
fpga-flow knowledge search cancellation
fpga-flow knowledge contribute lesson.toml
fpga-flow knowledge contribute lesson.toml --apply
fpga-flow knowledge show QUEUE-101
fpga-flow knowledge audit
```

`knowledge audit` reports the shared local path and counts. Projects sharing the state root see the same guidance. Set `FPGA_FLOW_STATE_ROOT` for isolation. Identical submissions are idempotent. To update a local entry, inspect the existing entry and pass the preview's `previous_sha256` as `--replace OLD_SHA256` with `--apply`. Local guidance cannot override bundled entries. Maintainers can edit `knowledge_data/cases.toml` in the source tree and add regression coverage. The command never uploads data.
