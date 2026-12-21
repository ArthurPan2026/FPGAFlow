# FPGAFlow

**面向 AI 智能体的 FPGA 工程设计、验证、优化与交付平台。** 工程师与智能体共用工程清单、实验记录和验证证据，在有限计算预算下协同使用 Vivado、Vitis 和开源验证工具。

从 [工程摘要、实现限额与候选复核](docs/optimization.zh-CN.md) 开始。进入已配置的工程运行 `fpga-flow brief --json`，查看近期结果及下一步建议。只读查询不授予部署权限。

[English](README.md) · **简体中文**　|　[快速开始](#快速开始) · [IP 开发](docs/ip-development.zh-CN.md) · [智能体工作流](docs/agent-workflow.zh-CN.md) · [版本下载](https://github.com/ArthurPan2026/FPGAFlow/releases)

保留现有的 Tcl、Python 和测试脚本，在 `fpga-project.toml` 中声明输入、阶段依赖、工具版本与验收条件。执行前可以看出**哪些阶段需要重跑、哪些产物可以复用**。交付时可以追溯每项结果对应的源码、工具链、测试记录和文件摘要。

| 工程任务 | FPGAFlow 提供的能力 | 可核对的结果 |
| --- | --- | --- |
| [开发独立 IP](docs/ip-development.zh-CN.md) | 从模板建仓或接入已有工程，审查跨时钟域、复位、接口和缓冲区假设 | 设计契约、需求与测试映射、验收缺口 |
| [迭代 RTL 和软件](docs/agent-workflow.zh-CN.md) | 按改动选择测试，核对输入指纹，协调仿真、综合、实现和软件构建 | 执行计划、复用依据、日志与报告 |
| [集成已发布 IP](docs/ip-catalog.zh-CN.md) | 配对硬件包与驱动包，锁定版本和参数，生成 Vivado 集成脚本 | `fpga-flow.lock`、`integrate.tcl`、`drivers.json` |
| [部署与板测](docs/uart-validation.zh-CN.md) | 协调共享设备，按工程配置执行 XSDB/JTAG 部署与串口断言 | 目标板、命令响应、指标与判定结果 |
| [交付与复核](docs/verification.zh-CN.md) | 审查发布计划，按交付清单打包，核对证据和摘要 | 本地交付包、`delivery.json`、`SHA256SUMS` |

## 平台架构

![平台架构](docs/figures/platform.zh-CN.svg)

[可编辑源图](docs/figures/platform.zh-CN.drawio) · [从一次请求读懂源码](docs/walkthrough.zh-CN.md)

## 快速开始

### 从源码安装

以下命令适用于 Linux 和 Python 3.15 及以上版本。当前工作树为 [2.0.0](CHANGELOG.zh-CN.md) 本地构建。新流程见[优化与本地交付](docs/optimization.zh-CN.md)。使用已发布版本时，请阅读对应标签下的文档。

```sh
git clone https://github.com/ArthurPan2026/FPGAFlow.git
cd FPGAFlow
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install .
fpga-flow --version
python examples/offline_review.py
```

### 实例：将 EmbeddedVideoIP 接入应用工程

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
