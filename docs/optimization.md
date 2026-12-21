# From a verification goal to a local RTL proposal

[简体中文](optimization.zh-CN.md) · [Agent workflow](agent-workflow.md) · [Simulation contract](simulation.md) · [Architecture walkthrough](walkthrough.md)

Choose the engineering question before spending an implementation run.

| Question | Start with | Check before proceeding |
| --- | --- | --- |
| What does the change affect? | `brief`, `fast-plan` | Inputs, affected suites and execution scope |
| Which designs warrant implementation? | `candidate`, `staged` | Prerequisite checks and remaining budget |
| Which measurements are comparable? | `timing-review`, `timing-recheck` | Matched devices, clock constraints and scenarios, with gaps listed separately |
| Should we adopt the change? | `optimize plan`, `verify-optimization` | Measurements, patch and receipt against the objectives and hard limits |


## Setup

Run the installation command from the checkout. Use a configured, trusted project for other commands. Examples span multiple projects. Substitute your own suites, paths and scenarios. Each ID comes from the corresponding plan. Review the plan before execution. Install EDA tools, libraries and solvers separately. Action declarations and memory reservations are scheduling controls. Use appropriate host isolation for HDL and project scripts.

```bash
python -m pip install '.[simulation,optimization,mcp]'
fpga-flow fast-plan --goal quick-validation --changed tests/tb.sv --sim-suite smoke --no-xsim --budget-seconds 60 --json
fpga-flow fast-run --plan-id "$FAST_ID" --json
fpga-flow plan-status --plan-id "$FAST_ID" --json
```

## Review and recovery

### Project brief and cross-entry ceiling

See the [implementation budget schema](../src/fpga_flow/schema/implementation-budget-v1.schema.json). For XC7 devices with compatible placement data, physical summary separates BRAM equivalents from occupied tiles by grouping the two RAMB18 half-sites per tile. Missing locations or inconsistent site assignments leave the count unknown. A partially occupied site does not guarantee routable capacity.

Use brief or MCP project_brief for recent runs, lock state and remaining physical attempts. Explicit changed_paths preview a fast plan without persisting it. A plan_id may identify a fast or optimization plan. For unfinished optimization, inspect reservations and confirm prior workers have stopped before replanning. The summary does not resume execution.

```sh
fpga-flow brief --changed rtl/top.v --limit 5 --json
fpga-flow brief --plan-id "$PLAN_ID" --json
fpga-flow design-review search observations.json --json
```

```json
{"account":"lab","ceiling":3,"stages":["hardware"]}
```

```json
{"baseline":"base","attempts":2,"seconds":45,"direction":"minimize",
 "observations":[
  {"id":"base","context":"A","value":60,"feasible":true,"seconds":20},
  {"id":"x","context":"A","value":45,"feasible":true,"seconds":19},
  {"id":"y","context":"A","value":40,"feasible":false,"seconds":18}],
 "orders":{"first":["x","y"],"reverse":["y","x"]}}
```

The first JSON shows optional implementation-budget.json in the project root. Replace hardware with a real stage. Trusted sibling projects using the same account and ceiling share .fpga-flow-implementations.sqlite3 in their parent. Stage names can differ. The first paid dispatch fixes the cap. Count each listed stage dispatch in builds, fast plans or releases, each physical study trial, and each paid staged interval including nested optimization. Full cache hits and report-only work are free. Interrupted reservations remain spent. Existing fast-plan budgets and approvals still apply. Preserve configuration, parent and ledger between sessions. Deleting records, renaming accounts or moving projects breaks continuity. This local-disk counter excludes undeclared stages, direct tools and multiple retries within opaque adapters.

The second JSON illustrates design-review search or MCP design_review kind search. Each order enumerates every nonbaseline option. Charge the baseline too. Stop at the first cap without looking ahead. Observed regret is the gap to the best feasible observation. Orders and records are supplied by the caller. Replay alone cannot establish provenance, decision chronology or superiority of a search algorithm.

### Dual-port RAM access windows

Capture consecutive cycles on one clock without reset. Use null for a disabled address and width-matched 01xz strings for din and dout. Assert consume when the read data is sampled. Latency is a positive cycle count. Use kind memory with MCP design_review.

```sh
fpga-flow design-review memory trace.json --json
```

```json
{"width":2,"latency":1,"policy":"forward","samples":[
  {"cycle":17,"read":0,"write":0,"din":"11","dout":"00","consume":false},
  {"cycle":18,"read":1,"write":null,"din":"00","dout":"11","consume":true}
]}
```

observe only reports. forbid disallows consumption of a collision. forward requires the coincident write value at consumption. Truncated windows or unknown consumed values remain unresolved. Forwarding cannot pass without active coverage. Results exclude byte masks, clock crossings, variable latency and actual device collision behavior.

### Multi-file candidates and path families

Use --limit with physical closure to request up to 100 groups, default 12. With at least two slots, one group of each available check type is kept. The by_kind totals cover the report independently of the display limit.

For 2 to 32 trusted, directive-free Verilog or SystemVerilog modules suitable for one compilation unit, concatenate each member's raw bytes followed by one LF, up to 4 MiB total. This local Bash example writes a new file distinct from all inputs. MCP source_unit only returns identities and check results.

```sh
fpga-flow source-unit rtl/child.sv rtl/top.sv --json
fpga-flow source-unit rtl/child.sv rtl/top.sv --emit > joined.sv
fpga-flow source-unit rtl/child.sv rtl/top.sv --check joined.sv --json
```

```json
{"source_units":{"baseline":["rtl/child.sv","rtl/top.sv"]}}
```

Add the field to optimization.json for each multi-file variant. Use that variant's single projection in simulation design_sources, proof and implementation manifests. Planning and offline replay check order, members and emitted bytes. The delivered patch targets the projection only. Separate compilation, macros, external dependencies and mixed languages require independent validation. Existing standalone designs still work.

Physical closure groups reported paths by check type, path group and launch/capture hierarchy. It shows records, unique capture pins, route-dominated counts and worst slack. Groups with more violations come first. These counts depend on report selection and cannot replace the global failing endpoint count.

### Resource tradeoffs and offline diagnostics

Fast plans can use --budget-id workspace.lab or MCP limits.budget_id set to workspace.lab across trusted sibling projects on one local disk. The first dispatch sets the shared time and implementation limits. A single owner spends them at a time. Preserve .fpga-flow-budgets.sqlite3 in the common parent with all project ledgers. Plan status includes a brief of the reviewed scope and recorded progress. Moving a project, changing the ID or losing the database breaks continuity. Other IDs remain project-local. Separate study and optimization entry points retain their own budgets.

The policy defaults to strict-improvement. Under bounded-tradeoff, allowed_increase caps relative increases in lut, ff, bram and dsp in report units. Absolute limits, the minimum primary gain and non-regression of all three timing margins apply to every matched pair. pareto-exploration ranks all seven worst gains for review only and emits no adoption patch. The brief in optimize recommend separates coverage, decision and cost for the current staged default. It cannot authorize execution. Physical summary includes occupied SLICEM and SLICEL sites, control sets and distributed RAM where available. Compare lists worst paths in both reports without inferring causality.

```json
{"policy":"bounded-tradeoff","allowed_increase":{"lut":80,"ff":16}}
```

MCP design_review takes the same kind and inputs. For packing pass an object containing report text under report. CLI files are limited to 16 MiB. These read-only observations grant no execution or signoff.

```sh
fpga-flow design-review packing utilization.rpt --json
fpga-flow design-review width range.json --json
fpga-flow design-review stream samples.json --json
fpga-flow design-review budget experiments.json --json
```

Examples follow in command order after packing. Width assumes the supplied bounds. Trace both streams every cycle from the same origin in one reset-free clock domain. Use canonical payload strings including sidebands. Delay is the nonnegative difference in acceptance cycles. Capture the candidate through the reference end plus maximum delay. Empty references, truncated captures and pending transfers cannot pass. Budget unions outstanding measurements only. Bind each ID to environment, constraints, strategy and design. This calculation does not change the execution ledger.

```json
{"lower":0,"upper":16384,"bits":14,"signed":false}
```
```json
{"reference":[{"valid":true,"ready":true,"payload":"A"}],"candidate":[{"valid":true,"ready":true,"payload":"B"}],"min_delay":0,"max_delay":0}
```
```json
{"ceiling":2,"spent":0,"reserved":0,"experiments":{"left":["base","A"],"right":["base","B"]}}
```

```bash
fpga-flow fast-plan --changed src/module.vhd --diagnostic-only --budget-id sprint1 --json
fpga-flow capability-draft --stage rtl_cpu --json
fpga-flow study --campaign experiments/study.json --mode plan --intent verify --json
fpga-flow study --campaign experiments/study.json --mode verify --plan-id "$STUDY_ID" --approval-id "$APPROVAL_ID" --json
fpga-flow staged --campaign experiments/study.json --variant original --session fused --split-after place --json
fpga-flow optimize recommend --json
fpga-flow verify-optimization "$BUNDLE" --receipt-sha256 "$RECEIPT_SHA256" --level decision --json
fpga-flow --workspace fpga-workspace.toml plan --producer embedded_audio_ip --change-kind driver --json
fpga-flow state-review inventory.json --json
```

The independent diagnostic flag creates a narrower, explicit simulation plan. Partial success leaves other requirements in remaining and returns incomplete with a nonzero exit. Read required, runnable_now, minimum_budget, timing and telemetry before dispatching. Estimates are advisory. Snapshot reuse ends with each read-only request. Declare explicit_suites and negative_suites separately. Review scripts, command digests and nested actions before adopting a capability draft.

Equivalent requests share progress by execution key. To constrain several tasks, specify the same budget ID. Reservations are persisted before dispatch. An owner crash cannot refund them. Use plan-status to check attempt ID, child groups and pending work. Only after independently confirming every process has stopped, use plan-reconcile with --plan-id, --attempt-id and --confirm-stopped. Live or unverifiable recorded process groups block reconciliation. The command does not launch a replacement. Confirm the remaining budget and revalidate the plan before resuming.

Strict studies require the exact plan and one-time approval. In MCP use study_plan and execute_plan with mode study. Show never runs trials. A formal timeout, tool error or insufficient coverage leaves the design unresolved. Only conclusive counterexamples reject it. For independent proof checks allow at least 361 seconds on a cold cache including dispatch headroom.

Separate is the default session. Fused joins adjacent stages within the approved window. Split-after adds boundaries. Archive only inspects older results. An archived placement supplied via --placed-sha256 is an isolated experiment, not a current environment match. Use --audit-reopen with the fused session and report-only range to verify the routed checkpoint separately. Compare total cost including any required audit. A single pair does not justify a default change.

Use next_experiment or optimize recommend for missing comparisons. Require a common context. A historical leader cannot substitute for an unmeasured current baseline. Review delivery bytes at integrity level, then verify the patch, source, evidence and historical ranking at decision level. When necessary pass a trusted project via --evidence-root. Behavior reports replay gaps without launching tools. Preserve the independent receipt digest.

Workspace impact reports apply only to the declared producer and type of change. Recheck shared dependency locks. They authorize no imports, deployments or cache use. State-review takes JSON containing before, proposed, allowed and optionally restored. Values represent per-item snapshots or digests. The allowed list specifies keys permitted to change. This checks supplied records only. It neither accesses nor restores a real device.

## Unified verification

Regenerate old fast plans in the v4 format. The default quick-validation goal selects independent simulations by changed path. Diagnose uses the same fail-fast mechanism for scoped investigation. Compare-candidates binds at least two designs. Regression preserves project rules and affected suites. Release acceptance remains a separate workflow.

Register project stages using the [verification.json schema](../src/fpga_flow/schema/verification-v1.schema.json). An unreviewed stage blocks execution. Inspect its command and the corresponding contract in reviewed_inputs. Declare action, reserve_mib and workers. Pin adapter scripts in scripts using relative paths and SHA-256. List deliberately broken controls in explicit_suites to prevent automatic selection. Address unknown actions, changed inputs, uncovered functional paths and over-budget requests before replanning. Standalone simulation uses design_sources and ordered sources in simulation.json. Changing a runtime seed preserves eligible compilation and elaboration products.

Independent simulations and proofs share worker slots. Project stages run exclusively. An uncached proof needs a reservation of 360 seconds for three commands capped at 120 seconds each. No implementation is allowed by default. Command and dispatch budgets exclude some file verification and cleanup overhead. Query plan-status after launch. A concurrent request for the same locked execution returns its owner. Inspect interrupted work and reservations before making a new plan. Preserve locks and original evidence.

```bash
fpga-flow fast-plan --goal compare-candidates --changed experiments/compact.v --sim-suite baseline --sim-suite compact --seed 17 --backend iverilog --jobs 2 --proof-campaign experiments/study.json --proof-variant compact --json
fpga-flow candidate --json
fpga-flow timing-recheck --run-id "$RUN_ID" --scenario 720p60 --min-setup 0.5 --min-hold 0.2 --json
fpga-flow impl-history --stage hardware --max-attempts 2 --json
```

## Recovery and timing scenarios

Use the [staged study schema](../src/fpga_flow/schema/staged-v1.schema.json) for standalone single-clock designs. Establish SBY and EQY evidence first. Stages synth, opt, place, route and report have distinct receipts binding tools, sources, constraints, upstream checkpoints and output hashes. Start is the earliest permitted action. Missing prerequisites block execution. Repeat the scope with the latest plan ID to run. Existing validated upstream stages are preserved. The adapter accepts a limited single-clock XDC subset. Strict projects use staged in planning mode and execute inside an approved optimization workflow.

By default timing-recheck evaluates archived reports offline. Explicit --generate, --checkpoint and --dcp-sha256 permit missing reports to be generated using a verified routed checkpoint. This requires a project timing-scenes.json and matching historical inputs. Preserve raw pulse-width violations. The analysis neither promotes a current design nor performs physical fixes or writes bitstreams. The --max-attempts 2 option on impl-history only evaluates combined costs. Insufficient comparable data leaves predictions unknown.

```bash
fpga-flow staged --campaign experiments/study.json --variant original --start route --stop report --max-implementations 1 --json
fpga-flow staged --campaign experiments/study.json --variant original --start route --stop report --max-implementations 1 --mode run --plan-id "$STAGE_ID" --json
fpga-flow transform plan --seconds 150 --json
fpga-flow transform run --seconds 150 --plan-id "$TRANSFORM_ID" --json
fpga-flow transform show --seconds 150 --json
```

## Constrained transformations

[transforms.json](../src/fpga_flow/schema/transforms-v1.schema.json) generates isolated unsigned arithmetic, pipelined or single-write single-read kernels. The reference and candidate share vectors, and a deliberately broken control must fail. Arithmetic also uses bounded SAT checks. Yosys estimates local resources, with LUTRAM cells separate from logic LUTs. Verify integrated timing, interfaces and actual collision semantics independently. Register project alternatives in [candidates.json](../src/fpga_flow/schema/candidates-v1.schema.json). Compare designs under the same testbench, stimuli, contracts and matched implementation directives.

## Cross-design experiments

The [transfer schema](../src/fpga_flow/schema/transfer-v1.schema.json) and [synthetic example](../examples/transfer.json) describe portable observations. Filter by device, tools, clock and design features. Separate designs and timestamps during backtesting. Repeated measurements from one design do not establish independent samples. Require at least three earlier independent holdouts. Abstain if normalized mean absolute error on any metric exceeds the unchanged baseline across the latest eight available holdouts. Add the largest recent cost underestimate to the observed upper estimate. The first regime shift can still exceed that estimate, so enforce execution budgets separately. Recommendations guide ordering only. Use scripts/audit_iterations.py in the checkout to replay the [policy fixtures](../examples/iteration-audit.json).

```bash
fpga-flow transfer --manifest experiments/study.json --mode export --json
fpga-flow transfer --manifest transfer.json --mode backtest --json
fpga-flow transfer --manifest transfer.json --mode recommend --json
fpga-flow optimize plan --manifest optimization.json --budget-seconds 600 --max-implementations 0 --json
fpga-flow optimize run --plan-id "$GOAL_ID" --json
fpga-flow optimize show --plan-id "$GOAL_ID" --json
fpga-flow optimize verify --plan-id "$GOAL_ID" --json
fpga-flow verify-optimization "$BUNDLE" --receipt-sha256 "$RECEIPT_SHA256" --json
```

## Automatic selection and delivery

[optimization.json](../src/fpga_flow/schema/optimization-v1.schema.json) refers to the project candidate matrix. Bind suites to their proof and implementation campaign and variant. A negative control may have a null binding and cannot advance. Priority orders the objectives. Minimum_gain specifies the minimum improvement in the first objective. Limits are hard constraints. The run budget cannot exceed implementation_ceiling. Use eligible measurements first, then fill missing simulations and proofs. New staged OOC work requires sufficient budget. Rank the worst gain across matched pairs, disallow resource or timing regression and use the declared priority to break ties on the Pareto front.

The local bundle contains original and proposed RTL when applicable, a unified diff, plan, evidence, decision and receipt. Store receipt_sha256 separately for offline verification. Show and verify describe archived contents. A repeat run also checks current eligibility. Incomplete or conflicting evidence cannot produce an adoption patch. Keep the original when there is no improvement. Production files are untouched. Integrated timing, board testing and release approval remain independent.

MCP uses plan, execute_plan and plan_status. Persist a local plan with optimization_plan and pass mode optimization to execute_plan. Strict mode requires a one-time approval. Read-only tools include candidate_review, timing_recheck, staged_plan, design_transfer, transform_review and optimization_evidence.
