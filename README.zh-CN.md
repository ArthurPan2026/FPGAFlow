# FPGAFlow

[English](README.md) · **简体中文**　|　[快速开始](#快速开始) · [架构导读](docs/walkthrough.zh-CN.md) · [智能体工作流](docs/agent-workflow.zh-CN.md) · [更新日志](CHANGELOG.zh-CN.md)

**FPGAFlow 是面向 AI 智能体的 FPGA 工程设计、验证、优化与交付平台。** 工程师在 `fpga-project.toml` 中声明源码、工具、阶段依赖和验收条件。智能体据此规划任务，在给定的计算预算内调用 Vivado、Vitis 和开源验证工具，保留现有的 Tcl、Python 和测试脚本。

一次 RTL 修改后，先用 `fpga-flow brief --json` 查看近期结果，再用 `fpga-flow plan --json` 核对哪些阶段需要重跑、哪些产物可以复用。两个命令都在已有清单的工程根目录运行。初次体验可直接跳到[离线示例](#快速开始)。


| 工程任务 | FPGAFlow 提供的能力 | 可核对的结果 |
| --- | --- | --- |
| [开发独立 IP](docs/ip-development.zh-CN.md) | 从模板建仓或接入已有工程，审查跨时钟域、复位、接口和缓冲区假设 | 设计契约、需求与测试映射、验收缺口 |
| [迭代 RTL 和软件](docs/agent-workflow.zh-CN.md) | 按改动选择测试，核对输入指纹，协调仿真、综合、实现和软件构建 | 执行计划、复用依据、日志与报告 |
| [规划仿真](docs/simulation.zh-CN.md) | 按套件、激励和信号有效条件对照多个仿真器 | 首个差异、运行编号与重放记录 |
| [评估 RTL 优化](docs/optimization.zh-CN.md) | 在实现次数上限内比较同等条件下的候选方案 | 资源与时序指标、未完成的检查、可复核的补丁 |
| [集成已发布 IP](docs/ip-catalog.zh-CN.md) | 配对硬件包与驱动包，锁定版本和参数，生成 Vivado 集成脚本 | `fpga-flow.lock`、`integrate.tcl`、`drivers.json` |
| [部署与板测](docs/uart-validation.zh-CN.md) | 协调共享设备，按工程配置执行 XSDB/JTAG 部署与串口断言 | 目标板、命令响应、指标与判定结果 |
| [交付与复核](docs/verification.zh-CN.md) | 审查发布计划，按交付清单打包，核对证据和摘要 | 本地交付包、`delivery.json`、`SHA256SUMS` |

## 平台架构

![平台架构](docs/figures/platform.zh-CN.svg)

[可编辑源图](docs/figures/platform.zh-CN.drawio) · [从一次请求读懂源码](docs/walkthrough.zh-CN.md)

## 快速开始

### 从源码安装

以下步骤使用 Linux 和 Python 3.15 或更高版本。安装完成后，示例只检查内存读写和实验预算，无需 Vivado、开发板或现成工程。使用[已发布版本](https://github.com/ArthurPan2026/FPGAFlow/releases)时，请对照相应标签下的文档。

```sh
git clone https://github.com/ArthurPan2026/FPGAFlow.git
cd FPGAFlow
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install .
fpga-flow --version
python examples/offline_review.py
```

示例应返回三个判断。出现 `blocked` 表示预算检查按预期生效。

| 输出字段 | 预期结果 | 原因 |
| --- | --- | --- |
| `unknown` | `incomplete` | 同地址读写后，下一拍使用的数据仍为未知值 |
| `forwarded` | `passed` | 下一拍读到了刚写入的值，符合写入转发约定 |
| `budget` | `blocked` | 共用基线和两个候选需要 3 次实现，预算只有 2 次 |

`signoff=false` 表示示例未对硬件作出签核结论。详见[示例源码](examples/offline_review.py)。

### 可选示例 · 集成 EmbeddedVideoIP

下文的 2.1.0 是 IP 版本，FPGAFlow 的版本仍为 2.0.0。

在空目录中安装 [EmbeddedVideoIP 2.1.0](https://github.com/ArthurPan2026/EmbeddedVideoIP/releases/tag/v2.1.0) 的 HDMI 发送端。首次下载需要网络。下列步骤会校验发布包、从缓存离线同步并生成集成文件，无需启动 Vivado。

```sh
cd ..
mkdir VideoDemo && cd VideoDemo
fpga-flow ip info EmbeddedVideoIP
fpga-flow ip add EmbeddedVideoIP@2.1.0 --set EmbeddedVideoIP.DIRECTION=0
fpga-flow ip validate
fpga-flow ip sync --offline
fpga-flow ip generate
```

`ip validate` 成功时返回 `passed`。将 `fpga-flow.lock` 纳入应用工程的 Git，忽略 `.fpga-flow-ip/`。在 Vivado 空白 Block Design 中执行 `.fpga-flow-ip/integrate.tcl`。同目录的 `drivers.json` 列出驱动源文件、头文件路径及接口信息。

| 单实例配置 | 视频接口 | PCM 接口 | 参考时钟 |
| --- | --- | --- | --- |
| TX · `DIRECTION=0` | 输入 `s_axis_video` | 输入 `s_axis_audio_pcm` | 50 MHz |
| RX · `DIRECTION=1` | 输出 `m_axis_video` | 输出 `m_axis_audio_pcm` | 200 MHz |

要接收视频，在另一空目录中将安装参数改为 `EmbeddedVideoIP.DIRECTION=1`。两种方向互斥。应用工程负责时钟、复位、地址和板级连线。与 EmbeddedAudioIP 联用时，TX 可接收匹配采样率的 PCM 监视输出。RX 与监视端都是信号源，应分别引出。详见[集成指南](docs/ip-catalog.zh-CN.md)。

## 从设计审查到交付

![FPGAFlow 从项目清单到执行记录的流程](docs/figures/flow-overview.zh-CN.svg)

**已有工程**　先用 `fpga-flow inspect /path/to/project --make-manifest` 只读盘点源码和工程文件，审查返回的清单草案。在已有 `fpga-project.toml` 的根目录运行 `fpga-flow doctor` 和 `fpga-flow plan`，确认工具路径、阶段顺序与缓存决策。跨仓库依赖见[工作区指南](docs/workspaces.zh-CN.md)。

**新建 IP**　用 `fpga-flow ip init MyBridge --template axis-async-bridge` 预览独立 Git 工程，加 `--apply` 后创建。每个 IP 与 FPGAFlow 分仓管理。内置目录仅记录维护者明确收录的适配元数据，用户自研 IP 不收录。经验证的通用方法可回填知识库，工程特有的数据留在原仓库。

**验收与交付**　在声明了设计契约的 IP 工程中，先检查设计假设和测试覆盖，再决定是否运行耗时的验证。

```sh
fpga-flow ip review cdc
fpga-flow knowledge recommend
fpga-flow ip acceptance plan
fpga-flow ip delivery plan
```

契约审查检查声明。实现质量须对照网表、约束、布线后报告及所需板测。完成验证后，用 `ip acceptance audit` 核对结果是否对应当前输入。按 `release-plan` 审查的计划执行 `release-run`。默认采用 `ip-standard`，可用 `[delivery]` 定制。接收方可用 `ip delivery verify DIR` 核验交付目录。详见[双语产品手册与交付规范](docs/ip-development.zh-CN.md)。

## 连接智能体与构建主机

在 FPGAFlow 源码目录用 `python -m pip install '.[mcp]'` 安装 MCP 扩展。下列命令通过标准输入输出服务指定项目，客户端也可以通过 SSH 在 Linux 构建主机上启动它。

```sh
fpga-flow --project /path/to/project/fpga-project.toml mcp
```

智能体可读取阶段状态、生成计划、记录检查点并交接任务。严格模式支持绑定计划的一次性审批。按需安装 `uart` 扩展以访问串口，或安装 `docs` 扩展及[排版依赖](docs/ip-development.zh-CN.md)生成 PDF。

[系统架构](docs/architecture.zh-CN.md) · [主机配置示例](docs/fpga-flow.local.toml.example) · [工程工作流技能](.agents/skills/fpga-flow/SKILL.md) · [IP 开发技能](src/fpga_flow/knowledge_data/fpga-flow-ip/SKILL.md) · [测试与贡献](docs/verification.zh-CN.md)

## 许可与项目支持

FPGAFlow 是独立开源项目，采用 [Apache-2.0](LICENSE) 许可证，欢迎用于科研、教学与商业开发。各 IP 的许可由所属项目说明。参阅[第三方声明](src/fpga_flow/knowledge_data/fpga-flow-ip/FPGAFlow-NOTICES.txt)与[支持说明](docs/rights.zh-CN.md)。
