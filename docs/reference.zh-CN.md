# CLI 与 MCP 接口速查

[English](reference.md) · [中文首页](../README.zh-CN.md)

[用户手册](index.zh-CN.md) · [CLI 定义](../src/fpga_flow/cli.py) · [MCP 定义](../src/fpga_flow/mcp_server.py)

下表按任务归类 60 个顶层命令和 51 个工具。同一行表示用途相近，参数、权限和副作用可能不同。用 `fpga-flow COMMAND --help` 核对选项，用客户端的 `tools/list` 读取已连接服务的输入模式。

| 任务 | CLI | MCP | 注意事项 |
| --- | --- | --- | --- |
| 工程盘点 | `inspect` `inventory` `manifest-preview` `manifest-apply` `migrate-config` `migrate-hardware` | `inspect_project` `preview_project_manifest` `apply_project_manifest` | 预览后再写入，迁移前核对原始证据 |
| 环境与状态 | `doctor` `status` `brief` `history` `watch` `resume` `providers` | `doctor` `project_status` `project_brief` `run_history` | 先确认工程根目录、目标和运行编号 |
| 评估影响 | `impact` `advise` `impl-history` `capability-draft` | `change_impact` `build_advice` `implementation_history` `capability_draft` | 建议与能力草案仍需审阅 |
| 计划与授权 | `plan` `fast-plan` `plan-status` `plan-reconcile` `approve-plan` `release-plan` | `plan` `plan_status` | CLI 的 plan 查阶段，MCP 的 plan 默认生成快速计划 |
| 执行 | `fast-run` `build` `validate` `deploy` `release` `release-run` `run` | `execute_plan` | 按模式复核审批和副作用，run 需工作区 |
| 仿真与设计 | `sim` `rtl-check` `design-review` `state-review` `source-unit` | `simulation_plan` `simulation_history` `simulation_providers` `design_review` `device_state_review` `source_unit` | 规划和历史查询不能代替一次有效测试 |
| 物理与时序 | `physical` `timing-review` `timing-recheck` | `physical_query` `timing_review` `timing_recheck` | 区分新建索引与查阅报告 |
| 候选与优化 | `candidate` `staged` `optimize` `verify-optimization` `transform` `transfer` | `candidate_review` `staged_plan` `optimization_plan` `optimization_evidence` `next_experiment` `transform_review` `design_transfer` | 优化计划会写入本地状态，复核级别需显式选择 |
| 实验 | `study` `explore` | `study_plan` `study_report` `suggest_experiment` | 建议的试验尚未执行 |
| IP 与知识 | `ip` `knowledge` `skill` | `ip_design_review` `ip_acceptance_status` `ip_docs_review` `ip_delivery_plan` `knowledge_search` `knowledge_recommend` `ip_catalog` `ip_validate` | 安装和初始化可能写文件，查询结果不代表验收 |
| 检查点 | `checkpoint-begin` `checkpoint-complete` `checkpoints` `rollback` | `begin_checkpoint` `complete_checkpoint` `list_checkpoints` `rollback_checkpoint` | 回滚前核对修改范围和后续编辑 |
| 任务 | `task-start` `task-update` `handoff` | `start_task` `update_task` `export_handoff` | 交接文件可能含工程路径 |
| 外部工具 | `amd-doc-search` `vivado-diagnose` `vivado-project-files` `mcp` | `amd_doc_search` `vivado_diagnostic` `vivado_project_files` | 查询可能启动工具或访问配置的服务 |

## 物理分析子命令

`index` · `summary` · `hierarchy` · `cells` · `memory` · `regions` · `fanout` · `paths` · `compare` · `map` · `list` · `risk` · `leaves` · `capacity` · `trace` · `closure`

`physical index` 用于受信任的检查点，可能启动 Vivado。已有索引先用 `physical list` 查编号。MCP 的 `physical_query` 面向查询。通过命令帮助核对视图需要的索引编号、源文件和行号。

## 智能体请求示例

调用 `project_brief` 时可将下列 JSON 作为参数。路径相对工程根目录，`limit` 限制历史条数。

```json
{"changed_paths":["rtl/top.sv"],"limit":5}
```

生成快速计划后，用 `plan_status` 查询 `plan_id`。若执行前返回 `blocked`，读取 `blockers` 和 `commands_launched`。修正输入后重新规划。不要把 `plan_id` 当作 `run_id`，也不要用规划结果代替运行记录。

`report-only` 表示仅供审阅。`incomplete` 表示仍缺证据。`conflict` 需要核对不一致的记录。`failed` 需结合命令、阶段和原始日志判断原因。`passed` 仅适用于该项检查及其条件。工具返回的状态集合因接口而异。
