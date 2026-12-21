# Simulation planning and replay

[简体中文](simulation.zh-CN.md) · [Agent workflow](agent-workflow.md) · [Editable diagram](figures/simulation.drawio)

![From simulation inputs to replay](figures/simulation.svg)

Use `sim run` to check a backend, `sim compare` to compare sampled traces across backends and `sim replay` to rerun a recorded case after checking input identity. Use `sim history` to inspect records without rerunning them.

For example, with `valid_when = {"data": "valid"}`, two backends may produce different data when `valid=0`. Check the stimulus and control signals first, then locate the first divergence on a valid cycle. Raw differences can still help diagnose initialization.

## First run

Install from the FPGAFlow checkout, then run the remaining commands in a trusted project with a project descriptor. Install simulator binaries separately and expose them on PATH. The simulation extra provides JSON Schema validation. Only studies need optimization. Set RUN_ID to a simulation or comparison ID from history.

```bash
python -m pip install '.[simulation,optimization,mcp]'
fpga-flow sim providers --json
fpga-flow sim plan --suite smoke --json
fpga-flow sim run --suite smoke --backend iverilog --json
fpga-flow sim benchmark --suite smoke --repeat 2 --jobs 2 --memory-mib 4096 --json
fpga-flow sim compare --suite smoke --jobs 2 --json
fpga-flow sim history --suite smoke --limit 10 --json
fpga-flow sim replay --run-id "$RUN_ID" --json
```

MCP exposes read-only `simulation_providers`, `simulation_plan` and `simulation_history`. Only explicit CLI execution starts simulators. These standalone checks return `signoff=false`. Keep the project release suite, vendor checks and board tests in their original flow.

## Contract and supported tools

Put [a versioned contract](../src/fpga_flow/schema/simulation-v1.schema.json) in `simulation.json` or specify a project-relative path with `--manifest`. Adapt these paths and implement the marker and sampling protocol in the testbench.

```json
{
  "version": 1,
  "suites": {
    "smoke": {
      "sources": ["rtl/dut.sv", "tests/tb.sv"],
      "top": "tb",
      "pass": "SIM_PASS",
      "backends": ["iverilog", "verilator", "xsim"],
      "four_state": false,
      "vendor": false,
      "seed_port": "SEED",
      "timeout": 120,
      "trace": {
        "fields": ["input", "valid", "data"],
        "valid_when": {"data": "valid"}
      }
    }
  }
}
```

| Backend | Inputs and phases | Reserved MiB |
|---|---|---:|
| iverilog | Verilog/SV, combined compile and elaboration, then vvp | 256 |
| verilator | Verilog/SV, timed C++ translation, single-job make, native binary | 1536 |
| ghdl | VHDL-2008, analysis, native executable elaboration, execution | 512 |
| xsim | xvlog or xvhdl, xelab snapshot, xsim | 2048 |

Preserve source order within each language. XSim handles mixed languages and recognized vendor models. Declare vendor dependencies explicitly because the primitive scan only recognizes selected names. Four-state requirements exclude Verilator. Keep undeclared includes, ROM loads, external libraries and generated IP in the project flow. GHDL requires an executable-producing backend. The tested Linux LLVM bundle uses its own loader and runtime when present. An executable on PATH alone does not establish compatibility.

The SV testbench reads `+SEED=N` and any ordered vector files as `+VECTOR0=vector0.dat` and so on. GHDL uses a named integer generic and does not accept vectors. Omit seed_port for fixed tests. A deterministic stimulus generator must consume the seed. Avoid untracked file reads and time-dependent inputs. Use only trusted HDL, tools and caches. Child processes are not sandboxed.

## Cost and failure handling

Plan filters incompatible tools and memory requirements first. It totals uncached command durations using stage medians from up to 100 recent successful records of the same identity. Fallback estimates are marked. Costs omit orchestration, copying and contention. Benchmark forces a cold first seed on each selected backend, then reuses models for later seeds and repeats. Auto benchmark and compare require all declared tools. Use an explicit benchmark backend to measure just one.

Workers are capped by jobs (1–16), available CPUs and the largest reservation in the batch. Memory is a scheduling estimate, not an OS limit. Each command has a timeout. Up to 128 distinct 31-bit nonnegative seeds, 20 repeats and 256 total runs are allowed. A failed first wave prevents later seeds.

Under the project output directory, `simulation-v1` contains private run folders and hashed receipts. Compilation tracks ordered source files, tools, adapter and selected environment variables. Elaboration includes the top. Runtime includes the seed, vectors, marker and trace. Cache hits do not add latency samples. Replay checks identity, reuses eligible models and forces execution. Failed runs retain logs and available VCD witnesses. Inspect the first failed stage before retrying. Restore changed inputs or start a new run if replay is refused.

Sample once per cycle at a stable edge. Print one line such as `SAMPLE 0010 1 1010` in declared order. The first backend is the reference. Each comparison reports raw and functional mismatch counts. Only equal-width payloads with both controls low may differ. Active X/Z, unknown controls, width changes and missing samples fail. Cycle indices start at one. Keep stimulus in the trace. Self-checks and matching samples only cover the observed behavior.

```bash
fpga-flow sim run --suite smoke --seed 11 --seed 42 --jobs 2 --fresh --json
fpga-flow study --campaign experiments/study.json --mode show --min-trials 4 --patience 2 --json
```

The project ledger `lab/implementation.sqlite3` keeps per-run identities, durations, comparison IDs and replay links. Study run also archives audited proof and implementation observations. Show and MCP `study_report` only review. Patience defaults to zero. Positive patience stops a proposed search after every variant has passed, the minimum number of accepted trials is reached and the last N consecutive accepted objective vectors each repeat an earlier one. Rejections reset the streak. Identical objectives do not imply identical netlists. Review the policy before spending implementation budget.
