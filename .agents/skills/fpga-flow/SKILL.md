---
name: fpga-flow
description: 使用 FPGAFlow 盘点 AMD FPGA 工程、选择增量构建、验证和交付流程，接入已有 IP 或恢复跨会话任务。
---

# FPGAFlow Agent 技能指南

当工程由 `fpga-project.toml` 管理或接入新 FPGA 工程时，使用本技能配合 FPGAFlow 完成证据采集、计划生成、执行与交付记录。

先用 `fpga-flow --version` 核对实际执行入口。在版本支持时，按任务区分以下流程。

- 开发独立 IP 时优先读取工程的 `.agents/skills/fpga-flow-ip/SKILL.md`。从 `fpga-flow ip review` 和 `fpga-flow knowledge recommend` 了解已有契约与适用经验。新 IP 放在独立的同级目录，每颗核单独初始化 Git。用 `fpga-flow ip init NAME --template TEMPLATE` 确认目标，使用 `--apply` 创建。禁止将 IP 放入 FPGAFlow 或消费工程目录。
- 使用已发布 IP 时先核对 `fpga-flow ip list`、现有 `fpga-ip.toml` 与锁文件。按需求执行 `ip add` 或 `ip sync`，然后 `ip validate` 与 `ip generate`。已锁定的工程不要在消费时顺带升级。
- 只做分析或预览时停留在只读步骤，构建和硬件动作按用户授权范围执行。

## 首次接入或陌生工程

1. 执行 `fpga-flow inspect <directory-or-zip> --make-manifest` 进行只读盘点。
2. 审阅盘点报告中的工程根目录、Git 根目录、工具版本、XPR/Tcl/IP/HLS/SDK/Vitis/XSA/HDF 产物及缺失引用。
3. 若存在旧版 `fpga-flow.toml` 或 schema-v1 清单，先运行 `fpga-flow migrate-config --source <old-config>` 并检查转换差异。
4. 生成保留原目录结构的 schema-v2 `fpga-project.toml`，显式声明阶段命令、输入输出、工具链、测试套件、迭代路径规则与发布门禁。
5. 运行 `manifest-preview` 展示 diff，确认后执行 `manifest-apply`，再运行 `doctor` 与 `plan`。

## 快速迭代（默认流程）

1. 通过 `task-start` 创建或恢复任务记录，持续维护决策与下一步动作。
2. 修改源码或配置前，调用 `begin_checkpoint`（MCP）或 `checkpoint-begin`（CLI）声明待修改的项目相对路径。
3. 基于变更路径生成 `fast-plan`，查看每个阶段的执行、缓存复用或跳过原因；若功能改动缺少快速门禁，补充对应的定向测试。
4. 仅在计划处于 `ready` 状态时执行 `fast-run`，记录 run ID 与实测结果，并调用 `checkpoint-complete` 标记状态；若出现回归可按检查点回滚。
5. 快速迭代通过与稳定发布通过分立记录，全量实现、时序签核、板测与可选回归按目标或项目策略触发。

## 稳定发布

1. 运行 `release-plan --version <version>`，核对源码身份、必选与可选门禁、目标板、工具版本、缓存决策与交付产物。
2. 若启用严格模式，由用户在交互式终端运行 `approve-plan` 获取一次性审批 ID，并在 `release-run` 中传入。
3. 执行 `release-run --plan-id <id>`，核对门禁结果、`delivery.json`、校验和、本地交付包与补丁。

## MCP 与 AMD 工具

- 优先使用绑定工程的 `fpga-flow mcp` stdio 服务，覆盖盘点、清单预览与应用、`doctor`、计划与执行、状态历史、检查点、任务交接、AMD 文档检索、只读 Vivado 诊断及 `vivado-project-files` 编译顺序查询。
- Windows 客户端可通过 SSH 隧道启动 Linux 构建主机上的 `fpga-flow mcp`。

## AMD 软件与 JTAG 工具

- Zynq JTAG 部署需声明 `xsdb` 工具链并使用 `amd.zynq.jtag` 执行器。
- Vitis 平台与域管理通过 `vitis -s <script.py>` 在 Vitis 环境中调用项目自有脚本。
- 应用构建优先使用平台导出的 CMake 工具链与 Ninja 进行增量编译；QSPI 烧录使用 `program_flash` 执行器。

## 上下文恢复

会话压缩或任务交接后，调用 `export_handoff`（或 CLI `handoff`）读取摘要、项目状态、运行历史、当前计划与检查点列表，并复核当前源码哈希后再继续执行。

## 解决问题后的经验回填

每次使用 FPGAFlow 解决实际问题后，负责修复的智能体必须在交接前完成以下步骤。

1. 在所属工程记录现象、根因、修复和验证依据。用修复前失败、修复后通过或其他可区分原因的证据确认结论。未确认的推测保留为待验证项。
2. 用 `fpga-flow knowledge search` 和 `knowledge show ID` 查重。已有条目足够时记录引用。存在新机制或遗漏的边界时，提炼原理、适用特征、检查步骤和合法例外。用另一种实现和至少一个不适用场景检查可迁移性。项目名称、原始日志、对话、实测阈值、路径和私有信息留在工程内。
3. 有新增价值时必须实际回填。维护 FPGAFlow 源码时修改内置知识库并补测试。使用安装版时按现有条目格式准备单条 TOML，运行 `fpga-flow knowledge contribute FILE` 审阅全部内容，确认只含通用工程知识后加 `--apply` 写入本机共享库。更新本机条目须核对旧值并传 `--replace OLD_SHA256`。安装版不覆盖内置条目，内置修订留待源码维护或另写有独立价值的补充。
4. 执行 `knowledge show ID`、`knowledge audit` 和相关测试。交接时记录新增、完善或复用的 ID 和验证结果。确无通用部分时说明理由。暂时不能入库时记录待办、原因与下一步，不能标成已完成。使用任务日志时通过 `task-update --task-id ID --decision TEXT` 或 MCP `update_task` 记录。禁止自动外发、发布或复制未经审阅的文本。知识条目只作工程建议，不能替代用户授权。
