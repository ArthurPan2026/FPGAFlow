# FPGAFlow

[English](README.md) · **简体中文**

FPGAFlow 是独立项目。文中的厂商名称用于说明适配的工具和接口。

FPGAFlow 用项目清单描述 FPGA 工程的构建、测试和板卡部署流程。开发者和自动化工具可以从同一份清单执行任务，查看每次运行使用的输入、产物和验证结果。

## 版本与主要功能

当前源码对应 [v1.5.0](CHANGELOG.zh-CN.md)，包含 [Vivado IP 开发与交付](docs/ip-development.zh-CN.md)。已发布的版本以 [GitHub Releases](https://github.com/ArthurPan2026/FPGAFlow/releases) 为准，请使用与安装版本对应的说明。

- 盘点工程，检查工具链，预览阶段依赖和执行计划。
- 复用通过指纹校验的构建产物，协调跨项目工作区及共享板卡。
- 通过 CLI 或 MCP 执行仿真、XSDB 部署和串口验收。

## 系统架构

![FPGAFlow 从清单到执行记录的流程](docs/figures/flow-overview.zh-CN.svg)

[架构说明与可编辑图源](docs/architecture.zh-CN.md)

## 安装

环境要求：Python 3.15 及以上版本。按需安装基础包或包含 MCP 服务的扩展包：

```sh
python3.15 -m venv .venv
. .venv/bin/activate
python -m pip install .
python -m pip install '.[mcp]'
fpga-flow --version
```

## 快速开始

接入新工程时，先执行只读盘点（解析源码与压缩包结构），再生成并审查清单：

```sh
fpga-flow inspect /path/to/project --make-manifest
fpga-flow migrate-config --source /path/to/old/fpga-flow.toml
fpga-flow --project /path/to/project/fpga-project.toml doctor
fpga-flow --project /path/to/project/fpga-project.toml plan
```

预览并应用生成的 schema-v2 清单：

```sh
fpga-flow manifest-preview --project-root /path/to/project --manifest /tmp/fpga-project.toml
fpga-flow manifest-apply --project-root /path/to/project --manifest /tmp/fpga-project.toml
```

FPGAFlow 运行时命令读取 schema-v2 `fpga-project.toml`。旧版 0.3.1 配置可通过 `migrate-config` 一次性转换，转换过程保留本机备份并报告未映射字段。

## 构建与验证

在 `amd.uart.commands` 的查询步骤中，使用 `metrics = [{ name = "errors", equals = 0 }]` 要求响应包含唯一的零错误计数。完整示例见 [UART 验收](docs/uart-validation.zh-CN.md)。

### 快速迭代

快速迭代为默认开发模式。修改声明文件前开启检查点，由 Flow 根据变更路径计算最小验证计划，并标注每个阶段的执行、缓存复用或跳过原因：

```sh
fpga-flow --project fpga-project.toml task-start --goal "Implement the feature"
fpga-flow --project fpga-project.toml checkpoint-begin --label "iteration 1" --paths src/top.v fpga-project.toml
fpga-flow --project fpga-project.toml fast-plan --base-revision HEAD~1 --rationale "RTL and targeted simulation"
fpga-flow --project fpga-project.toml fast-run --plan-id <plan-id>
fpga-flow --project fpga-project.toml checkpoint-complete --checkpoint-id <id> --passed --run-id <run-id>
```

回滚按路径范围执行，仅还原检查点记录的变更；若文件存在后续人工修改，则保留为冲突项并提示。运行日志与产物均保留在运行目录中。

## 稳定发布

稳定发布基于审查通过的发布计划与指定版本号执行，运行项目必选门禁与所选可选套件，并将源码身份、工具链版本、目标板、门禁状态、产物哈希及本地交付包写入 `delivery.json`：

```sh
fpga-flow --project fpga-project.toml release-plan --version 1.2.0
fpga-flow --project fpga-project.toml release-run --plan-id <plan-id>
```

## MCP 与 AMD 工具集成

针对指定工程启动基于 stdio 的 MCP 服务：

```sh
fpga-flow --project /path/to/project/fpga-project.toml mcp
```

MCP 工具覆盖项目盘点、清单预览与应用、`doctor`、快速迭代/发布计划与执行、状态历史、检查点回滚、任务交接、AMD 文档检索、只读 Vivado 诊断桥接，以及通过固定 `open_project -read_only` 查询 Vivado 源码与约束编译顺序（`vivado-project-files`）。Windows 客户端可通过 SSH 隧道调用 Linux 构建主机上的 `fpga-flow mcp`。

本地工具链路径与转发服务在 `fpga-flow.local.toml` 中配置，格式见 [配置示例](docs/fpga-flow.local.toml.example)。

## AMD 软件构建与 JTAG 部署

- **Zynq JTAG 部署**：使用 XSDB Tcl 命令行工具，JTAG 阶段需声明 `xsdb` 工具链与 `amd.zynq.jtag` 执行器。
- **Vitis 平台与软件**：平台与域管理通过项目自有脚本调用 `vitis -s <script.py>` 执行；应用构建支持基于平台导出的 CMake 工具链与 Ninja 进行增量编译；QSPI 烧录由 `program_flash` 执行器独立处理。

## 文档导航

- [UART 验收](docs/uart-validation.zh-CN.md)
- [验证与发布检查](docs/verification.zh-CN.md)

- [Agent 工作流说明](docs/agent-workflow.zh-CN.md)
- [系统架构](docs/architecture.zh-CN.md)
- [跨项目工作区](docs/workspaces.zh-CN.md)
- [Agent 技能说明](.agents/skills/fpga-flow/SKILL.md)
- [更新日志](CHANGELOG.zh-CN.md)

## FPGAFlow 内置 IP 目录

[EmbeddedAudioIP](https://github.com/ArthurPan2026/EmbeddedAudioIP) · [EmbeddedVideoIP](https://github.com/ArthurPan2026/EmbeddedVideoIP)

使用 FPGAFlow 维护的目录。两个 IP 均可独立使用，移除其中一个参数即可单独安装。

也可以将[依赖声明示例](examples/ip-catalog/fpga-ip.toml)放在工程根目录，运行 `fpga-flow ip sync`。版本和参数必须与现有锁一致。

```sh
fpga-flow ip list
fpga-flow ip info EmbeddedVideoIP
fpga-flow ip add EmbeddedAudioIP@0.3.0 EmbeddedVideoIP@2.1.0
fpga-flow ip validate
fpga-flow ip sync --offline
fpga-flow ip generate
```

在工程根目录提交 `fpga-flow.lock` 并忽略 `.fpga-flow-ip/`。首次运行需要网络或本地包，随后可从缓存离线恢复。默认版本使用 `ArthurPanFPGA`。从本地构建接入时，在新目录运行 `fpga-flow ip add EmbeddedAudioIP --manifest ../EmbeddedAudioIP/contracts/ip-manifest.toml --local /path/to/release --offline`。该目录应有配套硬件、驱动 ZIP 和 SHA256SUMS。自行核实本地来源。

使用 `--set EmbeddedAudioIP.RATE=48000` 覆盖参数。视频 TX（DIRECTION=0）的 SUPPORTED_VICS 默认值为 511，位 0 必选，采样率需与监视输出相同。接收端安装时加 `--set EmbeddedVideoIP.DIRECTION=1`。RX 采样率取决于输入，RX 与监视端都是信号源，各自独立引出。生成的 `.fpga-flow-ip/integrate.tcl` 在空白 Block Design 中执行，驱动清单为同目录下的 `drivers.json`。TX 联合模板连接 PCM 和时钟，板级引脚、复位、地址及视频源由接入工程提供。用 `examples/ip-catalog/check.tcl` 对生成脚本做 Vivado 批处理检查。

`ip outdated` 比较内置目录，`ip update` 要求接口身份一致，`ip rollback` 恢复上一次选择。每次更换后重新生成脚本。MCP 提供只读的 `ip_catalog` 和 `ip_validate`。已有工作区可用 `fpga-flow --workspace fpga-workspace.toml --reuse-installed plan` 预览，再以相同选项运行 `run`。只复用已安装且目录树、版本、哈希均匹配的依赖。

## 本地开发

```sh
PYTHONPATH=src python3.15 -m unittest discover -s tests -v
python3.15 -m build
```

## 许可

本项目采用 Apache-2.0 许可证，详见 [LICENSE](LICENSE)。

欢迎用于科研、教学与商业开发。详见[许可范围与第三方声明](src/fpga_flow/knowledge_data/fpga-flow-ip/FPGAFlow-NOTICES.txt)和[项目支持说明](docs/rights.zh-CN.md)。
