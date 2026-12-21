# Six design questions from edit to delivery

[简体中文](principles.zh-CN.md) · [Home](../README.md)

[User guide](index.md) · [Architecture](architecture.md) · [Source walkthrough](walkthrough.md)

Consider a repository containing software, RTL and constraints. A UART command change triggers an expensive hardware build. Later a clock constraint changes and an old timing report is reused. One error wastes compute, the other produces a misleading conclusion. Both start with how a project declares its inputs.

## 1. Where is the project boundary?

A Git commit identifies a repository snapshot. A manifest describes stages for a project that may occupy only part of that repository or import locked dependencies. Host settings supply executable paths and device connections. Inventory can discover files. The project must still define acceptance criteria.

A project can have multiple targets and stages. A stage defines inputs, actions and outputs. A run records one attempt. Candidates identify designs and experiments associate measurements with a design and scenario. A single requirement may need simulation, routed timing and board evidence.

## 2. What must run again?

![Inputs, execution and records](figures/flow-overview.svg)

[Editable execution diagram](figures/flow-overview.drawio) · [Cross-project dependencies](architecture.md)

The [engine](../src/fpga_flow/engine.py) orders declared dependencies. A typical Zynq build exports a hardware platform, builds the software platform and application, then assembles a boot image. A UART edit can reuse hardware only if the manifest separates those inputs correctly. A missing constraint declaration cannot be fixed by the cache.

Across repositories, import nodes also verify package members and provenance. A skipped optional regression, a blocked downstream node and successful reuse have distinct meanings. See [workspaces](workspaces.md).

## 3. Is a cached result still usable?

[stage_fingerprint](../src/fpga_flow/fingerprint.py) passes an object with four fields to `sha256_json`.

| Field | Example change |
| --- | --- |
| `stage` | Different command, target or relevant parameter |
| `inputs` | Changed RTL or declared constraint content |
| `dependencies` | Different upstream artifact |
| `tool_versions` | Different version of a participating tool |

A matching fingerprint is one condition. Verify previous success, required outputs, saved digests and the stage’s reuse rules. Inputs that change during execution invalidate the claim that a run represents its initial snapshot. Inspect the corresponding [engine tests](../tests/test_engine.py).

## 4. Why plan first?

[Planning](../src/fpga_flow/decision.py) turns goals, changes and limits into checks. The [execution ledger](../src/fpga_flow/execution_book.py) helps recover interrupted work. A plan ID identifies proposed actions, a run ID identifies an attempt and an approval limits permitted actions. Possessing an ID alone grants no authority.

Two experiments compare Original with Compact and Original with Factored. A matching baseline and context reduce the set to three implementations. With two slots and no reusable results, the complete request is one slot short. Different clock constraints may prevent baseline sharing. Time, memory, concurrency and implementation counts are separate limits.

## 5. How do we compare designs?

Check functional evidence first. Simulation covers observed stimuli. Formal conclusions depend on the model and assumptions. [Proof classification](../src/fpga_flow/proof_outcome.py) separates verifiable counterexamples, timeouts and conflicting records. A timeout alone cannot disprove a design.

Check [comparability](../src/fpga_flow/comparison.py) across devices, constraints, tools and measurement stages. Apply hard limits first. A candidate dominates another when it is at least as good on every objective and better on one. Keep nondominated choices and apply the declared priorities. See the [LED case](cases.md#case-1).

## 6. Which conclusions travel with a bundle?

[Delivery review](../src/fpga_flow/delivery_audit.py) distinguishes integrity, historical decision replay and behavioral evidence. A separately saved receipt digest detects file changes. Decision replay also checks the patch, metrics and ranking. Behavioral review identifies remaining gaps. Deployment still requires current project authorization.

Imagine lowering the recorded LUT count and recalculating file digests. The trusted old digest rejects the new receipt. Even with the new digest, decision replay can detect a disagreement with raw measurements. Without an independent trusted record, a digest alone cannot establish origin.
