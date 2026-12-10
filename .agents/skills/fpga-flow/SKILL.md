---
name: fpga-flow
version: 1.1.0
description: Operate FPGAFlow 1.1 for project intake, fast iteration, rollback, stable releases and agent handoff.
---

# FPGAFlow 1.1.0 Agent Skill

Use this skill whenever an FPGA project is governed by `fpga-project.toml` or when a new project is being onboarded. The model stays external; FPGAFlow supplies evidence, workflow plans, execution, checkpoints and delivery records.

## First use or unfamiliar project

1. Run `fpga-flow inspect <directory-or-zip> --make-manifest`. Inspection is read-only and never executes project scripts.
2. Read the report carefully: project root, Git root, parent-repository relationship, tool versions, XPR/Tcl/IP/HLS/SDK/Vitis/XSA/HDF artifacts, unresolved references and confidence gaps.
3. For an old `fpga-flow.toml` or schema-v1 `fpga-project.toml`, run `fpga-flow migrate-config --source <old-config>` first. Review the proposal and its diff; apply only after the mapping is understood.
4. Propose a schema-v2 `fpga-project.toml` that preserves the original tree. Define explicit stage commands, input/output paths, toolchains, tests, iteration path rules, release gates and local delivery artifacts. Do not reorder files just to match an example layout.
5. Run `manifest-preview` and show the diff. Apply the reviewed manifest, then run `doctor` and `plan`. A first intake must not launch Vivado, Vitis, Tcl or project-owned build scripts.

## Fast iteration (default)

1. Create or resume a task record with `task-start` and keep decisions, unknowns and the next action current.
2. Before changing source/config files, call `begin_checkpoint` (MCP) or `checkpoint-begin` (CLI) with the exact project-relative files the agent intends to modify.
3. Generate `fast-plan` from the changed paths, Git base or project rules. Read every selected, cached and skipped stage with its reason. Add a focused suite when a functional change has no trustworthy fast gate.
4. A plan in `needs-agent-plan` or `needs-fast-gate` is not ready. Ask the model to resolve missing mapping or choose the smallest useful test; do not mark the iteration passed without evidence.
5. Execute only a `ready` plan. Record all run IDs and evidence. Complete the checkpoint with the observed pass/fail state. If a regression appears, roll back that checkpoint; conflicts with later user edits are preserved and reported.
6. Keep fast-iteration pass separate from stable-release pass. Full implementation, timing, board tests and optional regression run only when the current goal or project policy requires them.

## Stable-point release

1. Start `release-plan --version <version>`. Review source identity, required gates, optional gates, target, tool versions, cache decisions and delivery artifacts.
2. If strict mode is enabled, have the user issue a one-time approval in a TTY with `approve-plan`; pass the approval ID to `release-run`.
3. Execute `release-run --plan-id <id>`. Review gate results, `delivery.json`, checksums, local bundle and patch. For non-Git projects, link the task journal so the package can use checkpoint baselines for its patch. Remote push, board programming and external publication always need their own explicit authorization.

## MCP and AMD Ross

- Prefer the project-bound `fpga-flow mcp` stdio server. It exposes intake/config preview, doctor, fast/release planning and execution, status/history, checkpoints, task handoff, AMD documentation search, an allowlisted read-only Vivado diagnostic bridge, and a fixed `open_project -read_only` query for Vivado source/constraint compile order.
- The server has no model API or model credentials. It does not expose arbitrary Tcl. The Vivado compile-order query is a fixed script and rejects XPR files outside the configured project root.
- On a Windows agent host, MCP stdio can be tunneled through an SSH command that starts `fpga-flow mcp` on the configured Linux tool host. Keep Vivado/Vitis licensing, board access, SSH keys and release credentials on that host.
- AMD Ross Skills guide the model's reasoning; AMD documentation search and Vivado MCP diagnostics are separate tools. Search the AMD docs when tool version, Tcl behavior or device details matter.

## AMD software and JTAG tools

- For Zynq JTAG deployment, declare the `xsdb` toolchain and use the `amd.zynq.jtag` runner. FPGAFlow 1.1 rejects JTAG stages that declare XSCT before probing tools or touching the board.
- Use `vitis -s <script.py>` to run project-owned Vitis Python API scripts for platform and domain management. Run them under the Vitis environment; do not import Vitis modules into FPGAFlow's Python 3.15 process.
- Use the platform-exported CMake toolchain with Ninja for incremental application builds when the project supports it. Keep QSPI programming on the separate `program_flash` runner.

## Context recovery

After context compaction or an agent handoff, call `export_handoff` (or CLI `handoff`) and read the JSON/Markdown summary, project status, run history, the active plan and checkpoint list. Recheck current source hashes before continuing; the handoff is a pointer to evidence, not a substitute for it.

## Guardrails

- Keep all intake, patches, bundles and rollback paths inside the configured project root; identify a Git parent root separately.
- Treat dynamic Tcl, missing HDF/XSA, unbuilt SDK/Vitis apps and stored bitstreams as evidence with limited certainty, not proof of a reproducible build.
- A 2018.2 SDK project without its HDF/ELF and without a matching tool host is an intake/migration plan, not an executable modern Vitis project. Keep original reproduction separate from a newly exported and revalidated XSA migration.
- Do not classify a fast iteration as a stable release. A failed check, an unverified functional change or an unresolved rollback conflict must remain visible in the task journal.
