# FPGAFlow

**FPGA Engineering for AI Agents**　·　`V2.0.1`　·　`Python ≥ 3.15`　·　[Apache-2.0](LICENSE)

[![CI](https://github.com/ArthurPan2026/FPGAFlow/actions/workflows/ci.yml/badge.svg)](https://github.com/ArthurPan2026/FPGAFlow/actions/workflows/ci.yml)
[![Documentation](https://github.com/ArthurPan2026/FPGAFlow/actions/workflows/documentation.yml/badge.svg)](https://github.com/ArthurPan2026/FPGAFlow/actions/workflows/documentation.yml)

[English](README.md) · **简体中文**　|　[快速开始](#快速开始) · [用户手册](docs/index.zh-CN.md) · [设计原理](docs/principles.zh-CN.md) · [工程案例](docs/cases.zh-CN.md) · [更新日志](CHANGELOG.zh-CN.md)

**FPGAFlow 是一个面向 AI 智能体的 FPGA 工程设计、验证、优化与交付平台。它通过统一的工程数据、可复现的实验管理、自动化工具协同和可审计的验证证据，帮助 AI 在有限计算资源下完成复杂 FPGA 系统的开发与优化。**

![工程师和智能体共享工程清单、执行引擎与验证记录](docs/figures/platform.zh-CN.svg)

[可编辑平台图](docs/figures/platform.zh-CN.drawio) · [系统架构](docs/architecture.zh-CN.md) · [从一次请求读懂源码](docs/walkthrough.zh-CN.md)

**V2.0.1**　用同一预算编号串联多次验证。平台会在启动昂贵测试前核对剩余时间，并列出延期项和未完成的构建。[调度策略](docs/agent-workflow.zh-CN.md) · [版本记录](CHANGELOG.zh-CN.md)

## 为什么需要 FPGAFlow

改动一段 RTL 后，应该先跑哪组测试？昨天的实现报告还能用吗？如果只剩一次布局布线的预算，哪个方案最值得测？

这些问题贯穿 FPGA 工程开发。仿真、综合、实现、软件构建和板测往往由不同的工具完成。一次运行结束后，工程师还需要知道工具读了哪些源码、采用了哪套约束，以及结论适用于哪个目标板和工作模式。

FPGAFlow 把这些信息串联起来。工程师在 `fpga-project.toml` 中声明输入、依赖、工具动作和验收条件，保留已有的 Tcl、Python 和测试脚本。外部智能体通过命令行接口（CLI）或模型上下文协议（MCP）查询工程、提出方案并申请执行。每轮实验留下的记录可供下一轮规划和人工复核。

| 核心能力 | 工程中的用法 | 可以检查的结果 |
| --- | --- | --- |
| [统一工程数据](docs/architecture.zh-CN.md) | 从已有工程盘点源码、IP 和约束 | 输入清单、未解析的引用、工程边界 |
| [智能体协作](docs/agent-workflow.zh-CN.md) | 按改动规划测试，中断后交接任务 | 计划编号、阻塞原因、检查点 |
| [工具协同](docs/simulation.zh-CN.md) | 用同一组激励比较多个仿真器 | 有效周期、首个差异、运行日志 |
| [实验管理](docs/principles.zh-CN.md) | 区分可复用结果和必须重跑的阶段 | 输入指纹、工具版本、产物摘要 |
| [有限预算下的优化](docs/optimization.zh-CN.md) | 先做低成本检查，再为合格候选分配实现次数 | 资源与时序对照、未完成的检查 |
| [验收与交付](docs/verification.zh-CN.md) | 核对需求、原始报告与交付文件 | 验收缺口、候选补丁、交付收据 |

## 智能体如何完成一次优化

> 保持 LED 控制器的接口和功能，减少查找表（LUT）用量。时序裕量不能低于基线，最多执行三次模块独立实现。

![智能体规划任务、复用结果、检查预算并根据证据决定是否继续](docs/figures/agent-workflow.zh-CN.svg)

[可编辑工作流图](docs/figures/agent-workflow.zh-CN.drawio) · [计划、授权与恢复](docs/agent-workflow.zh-CN.md)

以一次已归档的 LED 实验为例。原版和两个候选共用一份基线，已知错误的对照设计在进入物理实现前被淘汰。三次预算分别用于 Original、Compact 和双文件 Factored。三组都使用 Vivado 2025.2.1、XC7Z020-CLG400-1 和 100 MHz 时钟，按模块独立实现（OOC）比较布线后结果。

| 设计 | LUT | 触发器 | 最差建立裕量 WNS（ns） | 最差保持裕量 WHS（ns） |
| --- | ---: | ---: | ---: | ---: |
| Original | 264 | 160 | 2.767 | 0.128 |
| Compact | 253 | 160 | 3.222 | **0.160** |
| Factored | **223** | 160 | **3.988** | 0.145 |

Factored 比原版少用 **41 个 LUT（15.5%）**，触发器数量不变。Compact 的保持裕量最大。两者都满足这次实验的硬性限制，按事先声明的 LUT 优先规则，历史决策选择了 Factored。

该结论限于这组 OOC 实验。交付包保留候选补丁和决策依据，生产 RTL 仍由工程维护者决定是否替换。整机时序和实板行为需要另外验证。[查看实验条件和复核方法](docs/cases.zh-CN.md)

## 快速开始

### 1. 无需开发板的离线示例

在 Linux 上使用 Python 3.15 或更高版本。克隆仓库和安装依赖后，示例无需网络、Vivado 或现成工程。

```sh
git clone https://github.com/ArthurPan2026/FPGAFlow.git
cd FPGAFlow
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install .
fpga-flow --version
python examples/offline_review.py
```

```json
{"version":"2.0.1","unknown":"incomplete","forwarded":"passed","budget":"blocked","required":3,"signoff":false}
```

[示例程序](examples/offline_review.py)先检查一次同地址读写。下一拍读到未知值时，证据不足，返回 `incomplete`。读到刚写入的值时，写入转发检查通过。最后把上例的预算收紧至两次，三项实现无法全部安排，预期结果为 `blocked`。程序没有执行硬件签核。

### 2. 接入已有工程

没有清单时，先运行 `fpga-flow inspect /path/to/project --make-manifest` 并审阅清单草案。已有 `fpga-project.toml` 时，进入工程根目录执行以下命令。

```sh
fpga-flow brief --json
fpga-flow doctor --json
fpga-flow plan --json
```

先读近期结果，再检查工具环境、执行顺序和复用条件。确认目标、输入和预算后再安排构建。详见[首次接入与日常操作](docs/index.zh-CN.md)。

### 3. 连接 AI 智能体

在 FPGAFlow 源码目录安装 MCP 扩展。第二条命令是客户端启动标准输入输出服务时使用的命令，需替换成工程清单的实际路径。

```sh
python -m pip install '.[mcp]'
fpga-flow --project /path/to/project/fpga-project.toml mcp
```

首次连接可请智能体执行以下任务。

> 调用 `project_brief` 和 `project_status`。列出最近一次成功运行、缺失的验证证据和下一步建议。先报告，不启动构建或访问板卡。

## 工程案例

| 工程 | 如何判断结果可信 | 详解 |
| --- | --- | --- |
| LED 控制器 | 在相同约束下权衡面积、建立裕量和保持裕量 | [优化决策](docs/cases.zh-CN.md#案例一) |
| 音频流接口 | 两个采样值不同，为什么功能比较仍然通过？ | [有效周期](docs/cases.zh-CN.md#案例二) |
| 视频 IP | 帧级比较与像素级回放分别覆盖什么？ | [采样范围](docs/cases.zh-CN.md#案例三) |
| Zynq 视频系统 | 建立和保持均通过，为什么 1080p60 仍未通过验收？ | [脉宽检查](docs/cases.zh-CN.md#案例四) |

## 工具与运行环境

核心工具使用 Python。按任务单独安装外部工具。仿真可使用 Icarus Verilog、Verilator、GHDL 和 Vivado XSim，形式验证涉及 Yosys、SBY 和 EQY，AMD 硬件和软件流程涉及 Vivado、Vitis、Bootgen 与 XSDB。可用后端取决于 HDL、测试平台与工程配置。

跨工程导入、部署与烧写需要独立审查目标和权限。请只在可信环境下运行工程脚本。预算控制用于限制已纳入管理的任务，无法约束用户在平台外直接启动的工具。

## 文档与验证

[CLI 与 MCP 接口速查](docs/reference.zh-CN.md)按任务列出命令、智能体工具与操作影响。

- **使用平台**　[用户手册](docs/index.zh-CN.md) · [智能体工作流](docs/agent-workflow.zh-CN.md) · [仿真与重放](docs/simulation.zh-CN.md) · [设计优化](docs/optimization.zh-CN.md)
- **接入系统**　[独立 IP 开发](docs/ip-development.zh-CN.md) · [IP 集成](docs/ip-catalog.zh-CN.md) · [工作区](docs/workspaces.zh-CN.md) · [串口验收](docs/uart-validation.zh-CN.md)
- **理解与复核**　[系统架构](docs/architecture.zh-CN.md) · [设计原理](docs/principles.zh-CN.md) · [源码导读](docs/walkthrough.zh-CN.md) · [版本验证记录](docs/validation.zh-CN.md) · [自行运行检查](docs/verification.zh-CN.md)
- **配置与扩展**　[主机配置](docs/fpga-flow.local.toml.example) · [工程技能](.agents/skills/fpga-flow/SKILL.md) · [IP 技能](src/fpga_flow/knowledge_data/fpga-flow-ip/SKILL.md) · [发行版本](https://github.com/ArthurPan2026/FPGAFlow/releases)

## 许可与贡献

FPGAFlow 采用 [Apache-2.0](LICENSE) 许可。外部工具和各 IP 遵循各自的许可。提交问题时请附版本、最小复现步骤、预期与实际结果，并移除凭据及私有设计。参阅[第三方声明](src/fpga_flow/knowledge_data/fpga-flow-ip/FPGAFlow-NOTICES.txt)与[项目支持](docs/rights.zh-CN.md)。
