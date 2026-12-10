# FPGAFlow

FPGAFlow 1.1.0 coordinates external Agents through project intake, fast iteration, stable releases, rollback and task handoff. The LLM stays outside FPGAFlow. Flow owns project evidence, versioned tool execution, precise cache decisions, checkpoints and delivery records.

## Start here

Use Python 3.15 or newer. Install FPGAFlow and, when an Agent client needs it, the optional MCP extra:

```sh
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install .
python -m pip install '.[mcp]'
fpga-flow --version
```

Inspect a new project before adding a workflow. The command reads source files and ZIP members; it never runs Tcl, Make, HLS, SDK or Vitis scripts.

```sh
fpga-flow inspect /path/to/project --make-manifest
fpga-flow migrate-config --source /path/to/old/fpga-flow.toml
fpga-flow --project /path/to/project/fpga-project.toml doctor
fpga-flow --project /path/to/project/fpga-project.toml plan
```

Review and apply a generated schema-v2 manifest explicitly:

```sh
fpga-flow manifest-preview --project-root /path/to/project --manifest /tmp/fpga-project.toml
fpga-flow manifest-apply --project-root /path/to/project --manifest /tmp/fpga-project.toml
```

FPGAFlow 1.1 runtime commands read only schema-v2 `fpga-project.toml`. `migrate-config` is the one-time conversion path for 0.3.1 full-flow and descriptor configurations. Migration preserves a recoverable host-local backup and reports unmapped fields.

## Fast iteration

Fast iteration is the default development path. The Agent opens a checkpoint before modifying its declared project files, then asks Flow for the smallest relevant functional plan. Each row says whether it will run, reuse an exact cache entry or be skipped and why.

```sh
fpga-flow --project fpga-project.toml task-start --goal "Implement the requested behavior"
fpga-flow --project fpga-project.toml checkpoint-begin --label "iteration 1" --paths src/top.v fpga-project.toml
fpga-flow --project fpga-project.toml fast-plan --base-revision HEAD~1 --rationale "RTL and focused simulation"
fpga-flow --project fpga-project.toml fast-run --plan-id <plan-id>
fpga-flow --project fpga-project.toml checkpoint-complete --checkpoint-id <id> --passed --run-id <run-id>
```

A functional change without a reliable targeted test remains unpassed. Add the fastest useful check to the plan or state the verification gap. Broad regression, synthesis, implementation, timing and board tests run when the goal or project policy requires them. Fast-pass and release-pass are different states.

Rollback is path-scoped. It restores only the Agent's recorded changes and leaves a later user edit untouched as a reported conflict. Run logs and artifacts are retained.

## Stable release

Stable releases use a reviewed plan and a declared version. Required project gates run; optional suites can be selected. Source identity, toolchain, target, gate status, output hashes and local bundle are written to `delivery.json`.

```sh
fpga-flow --project fpga-project.toml release-plan --version 1.2.0
fpga-flow --project fpga-project.toml release-run --plan-id <plan-id>
```

Remote pushes, PRs, public release publication and board programming require independent authorization. The first version writes a local delivery bundle and patch.

## MCP and AMD Ross

Start the generic MCP-compatible service on a project-bound config:

```sh
fpga-flow --project /path/to/project/fpga-project.toml mcp
```

MCP tools cover inspection, manifest preview/apply, doctor, fast/release planning and execution, project status, history, checkpoint/rollback, task handoff, AMD doc search, a read-only Vivado diagnostic allowlist, and Vivado source/constraint compile order through a fixed `open_project -read_only` query. Arbitrary Tcl is not exposed. A Windows client can launch this stdio process via SSH on its Linux tool host; toolchain, license and hardware access remain there. For an XPR, `vivado-project-files` reports the source and constraint order that Vivado resolves at runtime.

Ross Skills guide the Agent's methodology. AMD documentation search and Vivado MCP diagnostics are tools the Agent can call separately. FPGAFlow can forward these providers using `fpga-flow.local.toml`; see [the example](docs/fpga-flow.local.toml.example). AMD tool versions are discovered from the local roots and recorded by `doctor`; FPGAFlow never installs licensed tools.

## AMD software and JTAG

Zynq JTAG deployment uses the XSDB Tcl command-line tool. A JTAG stage must declare `xsdb`; XSCT-only stages fail before tool probing or board operations. Platform and domain creation belong to the project adapter and can use the Vitis Python API through `vitis -s <script.py>`. Keep application builds incremental with the exported platform toolchain and CMake/Ninja where the project supports it. FPGAFlow does not import AMD Vitis modules into its Python 3.15 process.

## Agent guide and architecture

The detailed mandatory sequence and evidence rules are in [the FPGAFlow Agent Skill](.agents/skills/fpga-flow/SKILL.md) and [the workflow guide](docs/agent-workflow.md). Project roots remain the boundary even when nested in a parent Git repository. Project layouts are preserved unless a separate migration is reviewed.

## Development

```sh
PYTHONPATH=src python3.15 -m unittest discover -s tests -v
python3.15 -m build
```

## License

Apache-2.0. See [LICENSE](LICENSE).
