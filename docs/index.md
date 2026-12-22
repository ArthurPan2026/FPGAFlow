# FPGAFlow 2.0.1 user guide

[简体中文](index.zh-CN.md) · [Home](../README.md)

Start with the [offline example](../README.md#quick-start). The commands use a POSIX shell. Substitute your own paths, stages, suites and IDs.

| Task | Start here | Completion check |
| --- | --- | --- |
| Try a new project | [Create an IP](#create-an-ip) | Distinguish contract review from missing measurements |
| Adopt an existing design | [Inspect and connect](#inspect-and-connect) | Verify the target, inputs, tools and dependencies |
| Connect an agent | [Connect and hand off](#connect-and-hand-off) | Query the project and identify actions requiring approval |
| Evaluate a change | [From change to result](#from-change-to-result) | Trace a plan to the run and its evidence |

## Installation and host settings

See [Quick start](../README.md#quick-start) for Python and base installation. Install extras from the checkout and run project commands from the project root.

```sh
python -m pip install '.[simulation,optimization,mcp]'
fpga-flow sim providers --json
```

`simulation` adds schema validation, `optimization` adds search dependencies and `mcp` provides the agent server. Use `uart` for serial access and `docs` for manual rendering. Install simulators, solvers and vendor tools separately. Keep machine paths and devices in [host settings](fpga-flow.local.toml.example) and portable rules in the project. Review the file selected by `FPGA_FLOW_LOCAL_CONFIG`.

## Create an IP

Start in a writable parent directory outside existing project repositories. Review the first command’s preview before the second creates a separate Git repository.

```sh
fpga-flow ip init MyBridge --template axis-async-bridge
fpga-flow ip init MyBridge --template axis-async-bridge --apply
cd MyBridge
fpga-flow ip review
fpga-flow ip acceptance plan
fpga-flow ip acceptance status
fpga-flow ip acceptance audit
```

A new project can pass contract review while lacking measured results. Expect `incomplete` from the status query and a nonzero exit from the audit when evidence is missing. Map requirements to tests and check mandatory suites, clocks, resets and backpressure rules. Follow [IP development](ip-development.md) to collect evidence. For released IP, see [installing and locking dependencies](ip-catalog.md).

## Inspect and connect

Skip to the three queries if you have a manifest. Otherwise run the first command below. Save just the returned TOML draft as `draft.toml`. Check the top, source order, constraints, outputs and board before previewing the diff.

```sh
fpga-flow inspect /path/to/project --make-manifest --json
fpga-flow manifest-preview --project-root /path/to/project --manifest draft.toml --json
```

Inventory identifies files and unresolved references. For the actual Vivado compile order, use the [read-only XPR query](agent-workflow.md). Check the backup policy and current digest before writing. Preview again if the manifest changes. Move into the directory containing `fpga-project.toml`.

```sh
fpga-flow brief --json
fpga-flow doctor --json
fpga-flow plan --json
```

Correct missing host paths and rerun `doctor`. Resolve unexpected files before proceeding. Review the stage order and reasons for reuse in `plan`.

## Connect and hand off

Follow [MCP setup](../README.md#quick-start). Configure the client’s stdio server with the absolute path to the virtual environment’s `fpga-flow` executable. Pass `--project`, the absolute manifest path and `mcp` in that order. SSH can start the same command on a build host. Resolve paths there and keep banners off protocol stdout.

1. Inspect the project and outstanding work with `project_brief`, `project_status` and `run_history`.
2. Record the goal with `start_task`. Name affected paths in `begin_checkpoint` before editing. Review `plan` and use `execute_plan` only when requirements are met.
3. After interruption, check `plan_status` and worker activity before reserving more budget. Record decisions with `update_task` and export a handoff with `export_handoff`.
4. Check later edits before rollback. A checkpoint cannot reverse device operations. See [recovery and approval](agent-workflow.md).

## From change to result

Suppose the project maps changed paths to checks and you edited `rtl/top.sv`. Generate a fast plan.

```sh
fpga-flow fast-plan --changed rtl/top.sv --json
```

Review `status`, `plan_id` and `blockers`. Resolve blockers and replan if necessary. Assign the reviewed, ready ID to `FAST_ID`. The first command below executes work. Strict mode also requires a matching approval.

```sh
fpga-flow fast-run --plan-id "$FAST_ID" --json
fpga-flow plan-status --plan-id "$FAST_ID" --json
fpga-flow history --limit 5 --json
```

Check whether tools actually ran. Match the run ID, inputs and logs. Regenerate the plan if sources changed after approval. Stage records normally live under `runs/<run-id>/` in the output directory. Simulations, experiments and physical indices maintain separate records.

## Topic guides

See the [interface reference](reference.md) for CLI commands, MCP tools, physical subcommands and result states.

| Goal | Guide and checks |
| --- | --- |
| Simulate and replay | [Simulation](simulation.md) · Seeds, signal validity, divergence, reuse and forced runs |
| Prove and inspect | [Workflow](agent-workflow.md) · Single-clock assumptions, counterexamples, DCP identity and resource tracing |
| Optimize RTL | [Optimization](optimization.md) · Candidates, recovery, scenarios, budgets and independent review |
| Share IP and software | [Workspaces](workspaces.md) · Packages, dependency locks, optional tests and resource locks |
| Validate and deliver | [UART](uart-validation.md) · [IP release](ip-development.md) · [Acceptance](verification.md) |
| Read the implementation | [Architecture](architecture.md) · [Principles](principles.md) · [Source walkthrough](walkthrough.md) |
| Review results | [Case studies](cases.md) · [Validation record](validation.md) · [Support and licensing](rights.md) |

## Troubleshooting

For launch failures check host configuration and the first error. For a cache miss compare sources, constraints, dependencies and tool versions. Preserve seeds and logs before distinguishing compilation errors, timeouts and design counterexamples. Investigate missing evidence before changing acceptance rules.
