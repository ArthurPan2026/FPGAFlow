# Trace a request through FPGAFlow

**English** · [简体中文](walkthrough.zh-CN.md) · [Home](../README.md)

## Reproduce three decisions

Run from the repository root in a clean Python 3.15 environment. This example needs no EDA executable or board.

```sh
python -m pip install .
python examples/offline_review.py
```

The [example](../examples/offline_review.py) issues a simultaneous read and write at address zero. The consumer sees an unknown value one cycle later, so the result is incomplete. Supply the written value and the forward contract passes. Finally, two comparisons sharing one baseline need three implementations in total. With a cap of two the result is blocked. Any unexpected verdict raises an exception.

## Decisions and execution

![Architecture](figures/platform.svg)

Engineers and agents use the same engine through the [CLI](../src/fpga_flow/cli.py) and [MCP](../src/fpga_flow/mcp_server.py). Read the four project activities across the diagram. The execution layer checks identity, authorization and budgets against project rules. Tools, recorded evidence and devices each have their own requirements. See the [design principles](principles.md).

| Step | Question | Source and exercise |
|---|---|---|
| 1 | What does the project know? | Read [brief](../src/fpga_flow/experiment_budget.py). Distinguish history, live locks, preview and a persisted plan. Change one input and compare previews |
| 2 | Which checks are required? | Follow [prepare](../src/fpga_flow/decision.py) to [summarize](../src/fpga_flow/planning_view.py). Limit workers to one and inspect outstanding obligations |
| 3 | Is prior evidence reusable? | Read [fingerprinting](../src/fpga_flow/fingerprint.py) and [stage execution](../src/fpga_flow/engine.py). Try tests with corrupted outputs and restored input modification times |
| 4 | How do interrupted runs recover? | Compare the [execution ledger](../src/fpga_flow/execution_book.py) with [staged implementation](../src/fpga_flow/staged.py). Find reservations, liveness checks and DCP revalidation |
| 5 | When can a winner be declared? | Follow [scenario comparison](../src/fpga_flow/comparison.py) to [candidate ranking](../src/fpga_flow/optimization.py). Separate missing data, hard failures, historical leaders and current selection |
| 6 | What can another machine verify? | Read the [delivery audit](../src/fpga_flow/delivery_audit.py). Distinguish file integrity, historical decisions and current behavior |

## Common mistakes

- Different snapshots can have the same version. Keep the commit, source manifest, wheel digest, configuration and tool versions.
- Check setting and color write enables independently. A capture without active consumption cannot demonstrate forwarding.
- Saving one RAMB18 reduces capacity by half a tile. Compare routed site coordinates to determine whether an entire position became available.
- Shared dispatch counts, approvals and plan time limits apply separately. External tools are outside the counter. See the [optimization guide](optimization.md).

## Maintainer checks

Start from a fresh checkout with no prior contents in dist. Review skips by platform, tools and optional dependencies. Both sdist and wheel must contain runtime resources.

```sh
python -m pip install build ".[simulation]"
python scripts/check_docs.py
python -m unittest discover -s tests -v
python -m build
python scripts/check_distribution.py dist
```

Install the wheel into another environment. Check its version and run the example from outside the repository. Vivado, boards and third-party IP implementations are separate dependencies.
