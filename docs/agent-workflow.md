# FPGAFlow agent workflow

**English** · [简体中文](agent-workflow.zh-CN.md)

`fpga-project.toml` defines the project boundary, board, tools, dependencies, acceptance criteria and delivery policy. A project may occupy a subdirectory of a Git repository. Run directories hold inventories, plans, logs and artifacts. Host state holds tasks, checkpoints, approvals and handoffs.

## Share a verification budget

Opt in with `dispatch.guard_stages` in the project’s `verification.json`. Give each guarded stage a `cold_seconds` estimate and describe its `covers`. With fewer than five successful non-cache samples the maximum observed time is used, then P90. Estimates guide admission while the ledger charges elapsed time.

In quick checks, `focus_rules` suppress only advisory expansion for matching paths. Explicit requests, mandatory suites and other paths retain their requirements. `separate_builds` lists builds tracked separately in `remaining`. Release requirements stay intact.

Reuse the same ID with `fast-plan` and `validate --suite NAME --budget-id ID`. The initial budget defaults to 300 seconds and accepts `--budget-seconds`. MCP clients use `validate_bounded`. Repeating an ID does not replenish it. Supply `--full-reason TEXT` for an intentional direct regression. Deployment permissions remain separate.

`fpga-project.toml` defines the project boundary, board, tools, stage graph, iteration rules, gates and delivery policy. A project can occupy a subdirectory of a Git repository. Runs store inventory, plans, logs and artifacts. Local state stores tasks, checkpoints, approvals and handoffs.

## Resume an existing task

Run these read-only queries from the project root. Confirm the project and board before scheduling new work.

```sh
fpga-flow brief --json
fpga-flow status --json
fpga-flow plan --json
```

Read recent results and recommendations in `brief`, find run records through `status` and inspect dependencies and reuse decisions in `plan`. If a fast plan returns `blocked`, address its `blockers` and regenerate the plan. Execution, approval and deployment each have separate requirements.

## Check targets and cache decisions before building

Run `fpga-flow plan --stage deploy_jtag --json` with the actual deployment stage name. Inspect `local_config` for the selected source, load status and ignored adjacent file. Unified manifests use host configuration by default. Review executable paths and environment settings before selecting another file with `FPGA_FLOW_LOCAL_CONFIG`. Relative paths resolve from the manifest directory. A built-in JTAG stage lists `missing_target_options` for incomplete connections. Offline builds remain available.

Deployment and validation consume transport settings. Declare explicit build inputs or stage environment variables for any connection values embedded in hardware or firmware. Review `action` and `detail` before running. Older fingerprints containing transport data may miss once. Historical snapshots explain differences. Reuse still requires matching fingerprints and valid artifacts. Check vendor logs to determine which internal steps actually ran.

Reserve `poll_until` for repeatable read-only queries. When a tagged log interrupts an echo and a prompt follows, a simple poll may discard that response and request a fresh, complete echo within the original deadline. Steps with rejection criteria, metrics or framing markers keep strict checks. Never poll writes, resets or start commands.

## Inspect existing physical designs

Start with `physical list`. Only an explicit `physical index` cache miss launches tools. The first two commands below are alternatives. Select a slot in a reviewed resume record or supply a project-relative checkpoint and an independently trusted SHA-256. Substitute the expected top, part, digest, index IDs and instance path. A declared snapshot fingerprint does not establish that current RTL and constraints are unchanged.

```bash
fpga-flow physical index --checkpoint routed --state build/fpga-flow/state/hardware_design_resume.json --provider rapidwright --top "$TOP" --part "$PART" --json
fpga-flow physical index --checkpoint build/design.dcp --sha256 "$EXPECTED_SHA256" --json
fpga-flow physical list --limit 20 --json
fpga-flow physical summary --id "$ID" --json
fpga-flow physical hierarchy --id "$ID" --depth 4 --sort bram --limit 8 --json
fpga-flow physical cells --id "$ID" --prefix "$INSTANCE" --json
fpga-flow physical leaves --id "$ID" --prefix "$INSTANCE" --json
fpga-flow physical memory --id "$ID" --limit 6 --json
fpga-flow physical fanout --id "$ID" --limit 10 --json
fpga-flow physical paths --id "$ID" --json
fpga-flow physical regions --id "$ID" --json
fpga-flow physical map --id "$ID" > build/regions.html
fpga-flow physical risk --id "$ID" --json
fpga-flow physical compare --id "$ID" --other-id "$OTHER_ID" --json
```

Use trusted 7-series checkpoints only. Set `FPGA_FLOW_VIVADO` or configure PATH with the real executable for the exact checkpoint version. The default provider opens a private copy in Vivado, reads utilization, primitives and logical nets, and reports timing when locations exist. It never runs synthesis, placement or routing or writes to the input DCP. Each tool invocation has a 240-second timeout. Temporary copies and readable netlists are removed on normal exit. Keep cached net names, reports and logs private to the project.

The optional provider exports EDIF in the same Vivado session. Tested on Linux with Vivado 2025.2.1, JDK 21 and the [RapidWright 2025.2.2-beta](https://github.com/Xilinx/RapidWright/releases/tag/v2025.2.2-beta) standalone JAR. Point `FPGA_FLOW_JAVA` at a source-mode Java executable, `FPGA_FLOW_RW_JAR` at the local JAR and `RAPIDWRIGHT_PATH` at the directory containing data/parts.db, data/unisim_data.dat and the target device database. These dependencies are not bundled. The adapter disables automatic EDIF generation and data downloads. Unplaced inputs use EDIF only. Supply missing local dependencies or explicitly choose the default provider.

The lookup key includes checkpoint identity and hashes of extractor and tool files. Reads by ID verify SHA-256 for the original DCP, index and requested data without starting Vivado or Java. Digests detect changes but do not authenticate provenance. MCP `physical_query` reads existing indexes only. Use `view=list` first, then supply `index_id` and the view. Depth ranges from 1 to 64 and result limits from 1 to 100. Prefixes match complete path components. Export HTML through the CLI.

- `cells` reads Vivado primitives and `leaves` reads RapidWright EDIF leaf instances. Their totals can differ. Hierarchy buckets aggregate descendants at the depth cutoff and report direct ownership above it. Shared LUT slots count once per site and letter at the nearest common parent. Verify totals against the same DCP with `resource_check`. Missing placement counts are unknown.
- Memory reports the largest direct owners and port settings. Half tiles count as 0.5. Check logical depth, concurrency and byte writes before estimating savings. The regions view lists the largest direct BRAM owners per region. Summary and risk report occupied slices separately from LUT use when the report provides both. Region occupancy does not measure routing congestion.
- Physical fanout counts site pins. The logical fallback ranks flat pin counts. Span measures the half perimeter of the endpoint tile bounding box. Worst detailed timing paths join by exact net name only and display up to 64 segments. Unmatched physical attributes remain absent.
- Compare subtracts the first index from the second and requires identical part, top and tool version. Unknown provenance precludes claims about optimization gains. `risk` flags baseline evidence for review. Check input changes, affected modules and historical costs separately. Results do not establish signoff, predict incremental success, authorize reuse or trigger retries.

## Link RTL and physical resources

```bash
fpga-flow physical trace --id "$ID" --stage hardware --source "$FILE" --line "$LINE" --json
fpga-flow physical trace --id "$ID" --stage hardware --prefix "$CELL" --json
fpga-flow physical capacity --id "$ID" --stage hardware --limit 30 --json
fpga-flow physical closure --id "$ID" --json
fpga-flow impl-history --stage hardware --refresh --json
fpga-flow impl-history --stage hardware --limit 10 --json
```

Trace uses a successful producer record. Select a historical run with `--run-id`. Use a project-relative source path and the starting line of an instantiation or definition. Reverse lookup accepts an exact instance or primitive name. MCP `physical_query` takes `rtl_source`, `line` and `prefix`. Inclusive resource counts overlap across ancestors.

Inspect the run ID, input digest, skipped files, `snapshot_verified` and `dcp_bound` in provenance. Binding requires the output digest of a DCP or a verified resume record pointing to that DCP. Changed scanned HDL aborts the lookup. Hierarchy and label matches remain candidates without elaboration. Generic labels missing parent evidence, ambiguous names and optimized-away hierarchy may have no match. Review mixed-language libraries, macros and conditional generates manually.

Capacity recognizes a subset of named arguments, integer constants, XPM MEMORY_SIZE and zero-based VHDL vector arrays with explicit block RAM attributes. Raw capacity uses 36 Kib tile equivalents. Estimated fill and the half-tile lower bound do not account for port geometry, dual clocks, byte enables, concurrency or collisions. Unknown and inconsistent values cannot establish savings. Closure separates primitive clock limits from data paths and suggests checks for logic, routing and hold. It never changes constraints.

`impl-history --refresh` imports recent noncached executions to lab/implementation.sqlite3 under the project output directory. Run IDs deduplicate imports. Changed record digests abort the transaction. Only digest-checked logs classify modes. Preserve unknown modes and mixed retries separately. Stage wall time cannot isolate a failed first attempt. Break-even sensitivity requires independent clean successes, incremental successes and incremental failures. MCP `implementation_history` reads the historical snapshot only.

## Single-clock proofs and multi-objective studies

Use trusted standalone Verilog or SystemVerilog and OOC constraints. Paths are relative to the project root. This recipe targets single-clock 7-series experiments on Linux. Install the optimization extra and put sby, eqy, yosys, yosys-smtbmc, bitwuzla and vivado on PATH. Define a contract top instantiating the DUT directly with meaningful assertions and covers. Provide one standalone source file per variant without includes or external memory initialization files. Substitute your own project files in this example.

```json
{
  "top": "dut", "part": "xc7z020clg400-1",
  "reference": "rtl/dut.v", "properties": "experiments/contract.sv",
  "constraints": "constraints/ooc.xdc",
  "variants": {"base": "rtl/dut.v", "candidate": "experiments/candidate.v"},
  "space": {"place": ["Default", "Explore"], "route": ["Default", "Explore"]},
  "objectives": {"lut": "minimize", "ff": "minimize", "wns_ns": "maximize"},
  "limits": {"wns_ns": {"min": 0}, "whs_ns": {"min": 0}, "wpws_ns": {"min": 0}},
  "seed": 17, "budget": 6
}
```

```bash
fpga-flow study --campaign experiments/study.json --mode verify --json
fpga-flow study --campaign experiments/study.json --mode show --json
fpga-flow study --campaign experiments/study.json --mode run --steps 1 --json
```

Verify runs SBY induction and reachability before EQY comparison against reference RTL. SBY depth is 12 and EQY SAT strategy depth is 8. Inspect proof logs, cover traces and counterexamples. Check reset, modeling and partition boundaries before attributing failures to RTL. Unspecified behavior, board timing and liveness require separate validation.

Show proposes a configuration without running experiments. MCP `study_report` is also read-only. Run executes up to the requested steps and remaining budget, one by default. Only eligible measured candidates enter the Pareto set after proof, synthesis, implementation and report checks. Each formal invocation has a 120-second timeout and Vivado has 240 seconds. Retain failed and rejected attempts. Execution errors stop the batch. Inspect pending records before resuming interrupted work. Compare matching directives and count distinct objective vectors separately from parameter combinations. Tool executables, scripts or input changes can create a new study identity. Keep evidence under lab private. Studies do not constitute release signoff.

See [simulation planning and replay](simulation.md) for backend selection, cycle checks and the optional duplicate-result stopping policy.

## Comparing stage inputs and tracing RTL changes

```sh
fpga-flow impact --stage hardware --checks --json
fpga-flow impact --stage hardware --run-id RUN_ID --changed rtl/bridge.sv --timing --checks --json
```

Choose an actual build or test stage. The first query compares its expanded inputs with the latest successful run for the same target. The second focuses the source trace on a proposed edit. Repeat `--changed` to select more files. Focus paths remain separate from measured `input_changes`, including when the files have not changed yet. The MCP tool `change_impact` accepts `stage`, `target`, `run_id`, `changed_paths`, `timing` and `checks`.

1. Inspect `baseline_run`, `issues`, `layers` and `contract_changes`. The comparison verifies the saved stage fingerprint. A missing snapshot leaves equality unknown. The layers group declared inputs by test roots and file type for diagnosis. A Tcl script can change the design. Only the normal engine evaluates the complete cache entry, including upstream artifacts. External dependencies that would require Git remain unprobed. No tool version probe, test, implementation or cache write is requested.
2. Inspect `scope` for direct and downstream stages. With `--checks`, distinguish required suites from candidates. A candidate can be inferred from a matching bench, from the declared suite and source list, or from a test input. Check prerequisites before running any suite. A suggestion entirely covered by a required suite moves to `covered_candidates` with its covering suite. A cache hit never removes a required check from the plan.
3. Read `rtl.files` for a witness chain, edge-sensitive signals, reset name hints and possible instance labels. The index follows conservative case-folded references in the stage and declared benches, including literal includes. Limits are 2 MiB per file and 32 MiB total. Macros, generated logic, deleted definitions, libraries and synthesis renaming can obscure or add links. It does not elaborate a design or establish clock domains.
4. With `--timing`, the agent sees exact segment matches from hash-verified historical timing reports. It keeps the worst path per report, segment, path kind and endpoint side, showing up to 20 matches. A consumer match can belong to a sibling circuit. Neither a match nor a missing path proves timing impact. Recheck the relevant implementation and constraints before signoff.

Fast planning detects staged and unstaged changes, untracked paths and both sides of renames. [Version 4 plans](optimization.md) merge shared dependencies into one graph. The reviewed plan pins the local input set and contract of every selected stage. Changes require replanning before execution. After independent pre-build tests, build inputs are checked again. Older plans must be regenerated.

## Controlling implementation cost

Start with read-only queries. Replace the stage, run ID and source paths with the project's own values. The last command launches local parsers on trusted files below the current directory.

```sh
fpga-flow providers
fpga-flow advise --stage hardware --limit 100 --inspect-logs --json
fpga-flow timing-review --run-id RUN_ID --json
fpga-flow rtl-check rtl/core.sv rtl/bridge.vhd
```

`providers` reports paths and package versions without testing licenses. `advise` uses the existing plan and searches the last 1–500 stage records, filtering by target. It excludes cache hits from attempt costs. Repeated fingerprints and failed time warrant inspection. A deliberate repeat can be useful. With `--inspect-logs`, verified logs distinguish checkpoint recovery, clean implementation, incremental implementation, fallback and unknown cases. The optional break-even calculation compares median durations assuming one clean retry. Combined attempts cannot supply separate durations. Mixed revisions cannot predict success.

`timing-review` verifies registered report hashes, lists setup, hold and pulse-width failures, and shows worst detailed paths when present. It can also read utilization and CDC summaries, plus elapsed phase times, congestion and reuse from the recorded log. Missing data stays unknown. A missing or invalid timing summary fails the command. A verified report with violations still returns `report-only`. Apply the project gates separately. The MCP equivalents are `build_advice` and `timing_review`.

To permit an application build only if hardware and platform can be reused, run `fpga-flow build --stage app --with-deps --reuse-only hardware --reuse-only platform`. Only listed stages are protected. A miss stops execution with `FLOW-REUSE-REQUIRED`. Tool probes may run. Force and out-of-scope guards are rejected. Fast plans bind reviewed actions and build cache hits. Independent short tests precede implementation work. Recreate older plans before execution. Declare the shortest meaningful checks in the iteration rules. For an HDL syntax stage use `slang --parse-only` or GHDL import via `rtl-check`. Each parser has a 30 second limit. Include files, macros, libraries, functional simulation and signoff still require project-specific coverage.

### Optional offline exploration

Install the `optimization` extra in a separate environment, then run `fpga-flow explore --campaign examples/exploration.json` from this repository. The example uses synthetic data. The MCP tool `suggest_experiment` takes the same JSON object. Supply a stable baseline identity including constraints and tool version, discrete choices, objective directions, limits and a budget in attempts. Every trial consumes budget, including pending, failed and rejected trials. Only passing observations within limits feed Optuna and the Pareto set. The caller must persist each pending proposal before requesting another. This interface never launches an implementation, changes constraints or grants release approval.

## Inventory and migration

For a blocked fast plan, MCP `execute_plan` returns `status=blocked`, the plan ID, `blockers` and `commands_launched=false`. Resolve the blockers and plan again before execution.

`migrate-hardware` imports historical evidence for a standalone hardware stage with local inputs. Review the target, tool versions and input hashes. For changed inputs, document the new digest, reason and unchanged sources in `equivalent_inputs`. Map each output to a distinct historical file. The importer checks `qor_gate.tsv` against `timing_summary.rpt` and `drc.rpt` and rechecks inputs before recording success. Missing reports or inconsistent values block import. A successful import records provenance only. It does not run synthesis or verify a board.

`inspect` reads a directory or ZIP and reports paths, hashes and missing references across XPR, BD, IP, Tcl, XDC, HLS tests, SDK/Vitis sources, XSA, HDF, ELF, bitstreams, DCP and reports. For actual compilation order, `vivado-project-files` uses fixed [get_files](https://docs.amd.com/r/2025.2-English/ug835-vivado-tcl-commands/get_files) and [open_project -read_only](https://docs.amd.com/r/2025.2-English/ug835-vivado-tcl-commands/open_project) queries.

Review `manifest-preview` before `manifest-apply`, which backs up the original. Convert legacy fpga-flow.toml or schema-v1 via `migrate-config --apply`.

## Iteration and release

Use `checkpoint-begin` before editing. Path rules select stages and focused tests. Verify the dependency and hash decisions and record results with `checkpoint-complete`. Rollback preserves later manual changes as conflicts.

`release-plan` previews gates, blockers, cache decisions and artifacts using Git, declared contents, configuration, tools, target, dependencies and version. `release-run` rechecks identity and produces delivery.json, a deterministic local bundle and an auditable patch. Push, PR, publication and flashing remain separate.

With `iteration.strict_mode` or `release.strict_mode`, plan first. The user runs `approve-plan` interactively for a single-use approval ID bound to the plan hash.

## Tools and remote MCP

Set toolchain_roots in fpga-flow.local.toml or use discovery under /tools/AMDDesignTools for Vivado, Vitis and XSDB. `doctor` records resolved paths and versions. Use XSDB for JTAG and `vitis -s <script.py>` for platforms and domains. Export a CMake toolchain for Ninja. Launch remote stdio over SSH as follows.

```toml
[mcp_servers.fpga-flow]
command = "ssh"
args = ["linux-build-host", "/path/to/fpga-flow", "--project", "/path/to/project/fpga-project.toml", "mcp"]
```

For 2018.2 SDK projects, inspect versions, local IP, bitstream, DCP, sources and build order. Missing HDF/XSA or ELF blocks original reproduction. For migration rebuild in current Vivado, export XSA, then [create and verify a fresh platform](https://docs.amd.com/r/2025.2-English/ug1400-vitis-embedded/Creating-a-Platform-Component-from-XSA) and application.

Ross Skills guide the agent. FPGAFlow forwards explicit AMD searches and configured read-only Vivado diagnostics and records declared commands and tool versions.
