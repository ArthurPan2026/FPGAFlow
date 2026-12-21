# CLI and MCP reference

[简体中文](reference.zh-CN.md) · [Home](../README.md)

[User guide](index.md) · [CLI definitions](../src/fpga_flow/cli.py) · [MCP definitions](../src/fpga_flow/mcp_server.py)

The table groups 60 top-level commands and 51 tools by task. Entries on one row may differ in parameters, permissions and effects. Check `fpga-flow COMMAND --help` and use the client’s `tools/list` for live input schemas.

| Task | CLI | MCP | Operational notes |
| --- | --- | --- | --- |
| Inventory | `inspect` `inventory` `manifest-preview` `manifest-apply` `migrate-config` `migrate-hardware` | `inspect_project` `preview_project_manifest` `apply_project_manifest` | Preview before writing. Check original evidence before import. |
| Environment | `doctor` `status` `brief` `history` `watch` `resume` `providers` | `doctor` `project_status` `project_brief` `run_history` | Verify the project root, target and run ID. |
| Impact | `impact` `advise` `impl-history` `capability-draft` | `change_impact` `build_advice` `implementation_history` `capability_draft` | Review advice and capability drafts. |
| Planning | `plan` `fast-plan` `plan-status` `plan-reconcile` `approve-plan` `release-plan` | `plan` `plan_status` | CLI plan inspects stages. MCP plan defaults to a fast plan. |
| Execution | `fast-run` `build` `validate` `deploy` `release` `release-run` `run` | `execute_plan` | Check mode, approval and side effects. The run command needs a workspace. |
| Simulation | `sim` `rtl-check` `design-review` `state-review` `source-unit` | `simulation_plan` `simulation_history` `simulation_providers` `design_review` `device_state_review` `source_unit` | Plans and history queries do not run a new test. |
| Physical design | `physical` `timing-review` `timing-recheck` | `physical_query` `timing_review` `timing_recheck` | Separate index creation from reading reports. |
| Optimization | `candidate` `staged` `optimize` `verify-optimization` `transform` `transfer` | `candidate_review` `staged_plan` `optimization_plan` `optimization_evidence` `next_experiment` `transform_review` `design_transfer` | Optimization plans persist locally. Select the review level. |
| Studies | `study` `explore` | `study_plan` `study_report` `suggest_experiment` | A suggested trial still needs execution. |
| IP and guidance | `ip` `knowledge` `skill` | `ip_design_review` `ip_acceptance_status` `ip_docs_review` `ip_delivery_plan` `knowledge_search` `knowledge_recommend` `ip_catalog` `ip_validate` | Installation and initialization can write files. Check acceptance separately. |
| Checkpoints | `checkpoint-begin` `checkpoint-complete` `checkpoints` `rollback` | `begin_checkpoint` `complete_checkpoint` `list_checkpoints` `rollback_checkpoint` | Check paths and later edits before rollback. |
| Tasks | `task-start` `task-update` `handoff` | `start_task` `update_task` `export_handoff` | Handoffs may contain project paths. |
| External tools | `amd-doc-search` `vivado-diagnose` `vivado-project-files` `mcp` | `amd_doc_search` `vivado_diagnostic` `vivado_project_files` | Queries can launch tools or contact configured services. |

## Physical subcommands

`index` · `summary` · `hierarchy` · `cells` · `memory` · `regions` · `fanout` · `paths` · `compare` · `map` · `list` · `risk` · `leaves` · `capacity` · `trace` · `closure`

Use `physical index` with a trusted checkpoint. It can start Vivado. Use `physical list` for existing IDs. MCP exposes queries through `physical_query`. Check each view’s help for required indices, source paths and line numbers.

## Agent request example

Pass this object as arguments to `project_brief`. Paths are relative to the project root. The limit bounds history.

```json
{"changed_paths":["rtl/top.sv"],"limit":5}
```

Use `plan_status` with a fast `plan_id`. On a pre-execution `blocked` response inspect `blockers` and `commands_launched`. Replan after fixing inputs. Keep `plan_id` separate from `run_id` and check actual run records before reporting success.

`report-only` is advisory. `incomplete` indicates missing evidence. `conflict` calls for resolving inconsistent records. Interpret `failed` using the command, stage and logs. `passed` applies only to the stated check and conditions. Status vocabularies vary by interface.
