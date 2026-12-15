# FPGAFlow Agent 工作流

[English](agent-workflow.md) · **简体中文**

FPGAFlow 作为外部 Agent 的工作流协调层，负责项目边界管理、决策记录、测试筛选、缓存校验、声明式命令执行、检查点回滚与稳定交付打包。

## 架构与范围

- 每个工程由单一清单文件 `fpga-project.toml` 描述项目身份、目标板、工具链要求、阶段 DAG、迭代规则、发布门禁与交付策略。
- 盘点报告、执行计划、运行日志与构建产物保存在运行目录；任务日志、检查点、审批记录与交接包保存在本机状态目录。
- 工程目录可嵌套在更大的 Git 仓库内，Flow 以工程根目录作为输入指纹与交付边界，并保持原有目录结构。

## 项目盘点与配置迁移

`inspect` 支持目录或 ZIP 压缩包，以只读方式识别 Vivado XPR/BD/IP/Tcl/XDC、HLS 源码与测试、SDK/Vitis 源码、XSA/HDF、ELF、bitstream、DCP 与报告，记录路径、摘要与缺失引用。

需要获取 Vivado 运行时编译顺序时，可通过 `vivado-project-files` 执行固定的 `open_project -read_only` 与 `get_files -compile_order` 查询（参考 [UG835 get_files](https://docs.amd.com/r/2025.2-English/ug835-vivado-tcl-commands/get_files)、[UG835 open_project](https://docs.amd.com/r/2025.2-English/ug835-vivado-tcl-commands/open_project)）。

基于盘点报告生成清单后，使用 `manifest-preview` 查看 unified diff，确认后通过 `manifest-apply` 写入（自动备份原有文件）。旧版 `fpga-flow.toml` 或 schema-v1 清单可通过 `migrate-config --apply` 转换为 schema-v2。

## 快速迭代

快速迭代为默认开发路径。项目清单将路径规则映射到对应构建阶段与定向测试套件，Flow 核对阶段依赖与精确输入哈希，输出每个阶段的执行、缓存复用或跳过说明。

修改代码前通过 `checkpoint-begin` 声明待改文件，验证完成后调用 `checkpoint-complete` 记录结果。需要回退时，按检查点路径范围还原，若存在后续人工改动则保留为冲突项。

## 稳定发布

稳定发布结合 Git 提交与声明输入的内容快照、配置、工具版本、目标板、依赖与版本号生成发布计划：

- `release-plan`：只读预览门禁清单、缓存决策、阻塞项与预期产物。
- `release-run`：核对源码与配置身份未变更后执行计划，生成 `delivery.json`、确定性本地交付包及可审计补丁。

远端推送、PR、公开发布与板级烧录作为独立操作按需触发。

## 严格模式

启用 `iteration.strict_mode` 或 `release.strict_mode` 时，构建、验证、部署与发布须先生成计划，再由用户在交互式终端执行 `approve-plan` 签发绑定计划哈希的一次性审批 ID 后运行。

## 工具链与 SSH MCP

本机配置文件 `fpga-flow.local.toml` 可通过 `toolchain_roots` 指定工具链根目录，同时支持自动检索 `/tools/AMDDesignTools` 下的 `Vivado/bin/vivado`、`Vitis/bin/vitis` 与 `xsdb`，`doctor` 会记录实际解析路径与版本号。

Zynq JTAG 部署使用 `xsdb` 工具链。Vitis 平台与域脚本通过 `vitis -s <script.py>` 在 Vitis 环境中运行；应用阶段可使用平台导出的 CMake 工具链与 Ninja 实现增量编译。

跨主机使用时，客户端可通过 SSH stdio 启动远程构建主机上的 MCP 服务：

```toml
[mcp_servers.fpga-flow]
command = "ssh"
args = ["linux-build-host", "/path/to/fpga-flow", "--project", "/path/to/project/fpga-project.toml", "mcp"]
```

## 经典 2018.2 SDK 工程迁移

盘点报告会识别 Vivado/SDK 版本、本地 IP、已有 bitstream/DCP、SDK 源码与构建顺序，分别给出原环境复现路径与现代 Vitis 迁移路径：

- 若缺少 HDF/XSA 或 ELF，原环境复现标记为阻塞。
- 现代 Vitis 迁移路径为使用当前 Vivado 重新构建硬件并导出新 XSA，再基于该 XSA 创建并验证新的 Vitis 平台与应用（参考 [AMD Vitis UG1400](https://docs.amd.com/r/2025.2-English/ug1400-vitis-embedded/Creating-a-Platform-Component-from-XSA)）。

## AMD Ross 集成边界

Ross Skills 为 Agent 提供方法论指导；FPGAFlow 负责转发显式 AMD 文档检索与配置的只读 Vivado 诊断工具，并统一管理项目声明式命令的执行与工具版本记录。
