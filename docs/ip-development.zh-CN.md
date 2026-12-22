# Vivado IP 开发与交付

[English](ip-development.md) · **简体中文**

使用 FPGAFlow 2.0.1 和 Python 3.15 或更高版本。安装包内置模板、技能和知识库，可离线使用。启动 Vivado 前先检查设计假设。已有 IP 工程可保留原构建脚本，直接从契约审查开始。安装已发布的 IP 请参考[FPGAFlow 内置目录说明](ip-catalog.zh-CN.md)。

## 编制与核验产品手册

排版时先试读完整页面。若短章、图注或表格孤立在下一页，可在对应二级标题前加入独立段落 `<!-- pagebreak -->`，明确在 PDF 中另起一页。页面调整后重新检查两个语言版本。

新工程使用双语专业版。渲染和封装前安装同一份 FPGAFlow wheel 的 `[docs]` 扩展、Pango、Noto Sans、Noto Sans CJK SC 和 DejaVu Sans Mono。检查和评审无需排版依赖。已有工程保留原交付方式，按需加入下列配置。

```sh
fpga-flow ip docs plan
fpga-flow ip docs check
fpga-flow ip docs review
fpga-flow ip docs render
fpga-flow ip docs build
```

```toml
[documentation]
profile = "professional"
languages = ["en", "zh-CN"]
primary_language = "en"
display_width = 910
rtl = "rtl/top.v"
```

`minimal` 使用 README，`standard` 使用双语 Markdown 手册，`professional` 默认生成 PDF 并在 Vivado 中登记主手册。可显式设置 `pdf`、`embed` 和语言。主语言须在所选语言中，嵌入要求 PDF。约定入口为 `README.md`、`docs/product-guide.md`，简体中文版本在扩展名前加 `.zh-CN`。Markdown 独立插图自动编号。表格前的独立粗体段落作为表题。预览和生成分别写入 `build/fpga-flow/docs` 下独立目录，关闭 PDF 时生成 HTML。

`rtl` 仅用于固定宽度、逐个声明端口的 ANSI Verilog 顶层。端口表前三列依次为信号名、IN/OUT/INOUT、十进制位宽。可选的 `registers` 指向含 `[[register]]` 的 TOML，按 `offset`、`name`、`access`、`reset` 与寄存器表前四列核对。此检查不推断 RTL 写入副作用。参数化模块需在实际展开配置下另行核实。

`ip_docs_review` 是只读 MCP 工具。自动检查覆盖本地引用、未完成标记、部分双语事实、图源及声明的表格。评审项保留待核状态，需对照实现和最终版面。新模板在 package 阶段生成手册，在 IP ZIP 的 `ip_repo/doc` 中登记主 PDF，其他版本放在 `docs`。已有工程须自行接入对应封装步骤，声明所有相关输入。启用嵌入后，本地交付核对 IP-XACT 引用、文件摘要和文档源。独立手册仅保留本地跨文件链接的文字，正文应足以离线使用。

## 建立工程

每颗 IP 有独立的工程目录、Git 仓库和构建目录。请在存放各工程的父目录执行以下命令。第一条预览路径和文件哈希，第二条在新目录或空目录内创建工程并用 Git 初始化 main 分支。不会暂存、提交或设置远端。若从 FPGAFlow 或已有工程内部发起，默认目标为其同级目录。也可用 `--root` 指定独立路径，工具会拒绝在现有工程或仓库中嵌套新 IP。

可选技能安装在工程内的 `.agents/skills/fpga-flow-ip`。如果已有内容与内置版本不同，安装命令会保留原文件。更新前请先比较本地改动。

```sh
fpga-flow ip init MyBridge --template axis-async-bridge
fpga-flow ip init MyBridge --template axis-async-bridge --apply
cd MyBridge
git rev-parse --show-toplevel
fpga-flow skill info fpga-flow-ip
fpga-flow skill install fpga-flow-ip --root .
fpga-flow skill doctor fpga-flow-ip --root .
```

| 模板 | 示例行为 | 复用前要核对的条件 |
| --- | --- | --- |
| `axis-async-bridge` | 32 位 AXI4-Stream，附带 TLAST 和 1 位 TUSER，时钟为 100 和 125 MHz，深度为 32 | 上游支持背压，两个时钟持续运行。共用复位至少覆盖各自的 40 个周期，复位时丢弃缓存中的传输。 |
| `axi4-lite-peripheral` | 偏移零处有一个 32 位寄存器，支持按字节写入，其余偏移返回 SLVERR | 明确地址译码、同周期读写冲突时的行为和未完成事务数量上限。 |

示例面向 Vivado 2025.2.1 和 xc7z020clg400-1。移植时同步调整顶层、时钟、器件、版本、断言、工具脚本及输出声明。

## 编写 RTL 前检查设计假设

在 `fpga-project.toml` 的 `[ip.features]` 中声明设计特征，用 `[ip.contracts]` 指向 `contracts/design.toml`。列出各时钟、复位方式和时钟间的关系。逐条说明跨域传递的内容、能否丢失以及传递方式。写清事务的接收、完成和复位行为。每条 `[[requirements]]` 都要关联实际测试，例如 `tests = ["sim"]`。

```sh
fpga-flow ip inspect
fpga-flow ip review
fpga-flow ip review cdc
fpga-flow ip analyze fifo
fpga-flow knowledge recommend
fpga-flow knowledge search "async fifo"
fpga-flow knowledge show FIFO-003
fpga-flow knowledge audit
fpga-flow knowledge replay
```

`ip inspect` 汇总工程、工作流、交付内容及推荐条目。`ip review` 可用 `architecture`、`cdc`、`rtl` 或 `constraints` 标记审查重点，仍会检查完整契约。`ip analyze` 可选 `fifo`、`clocks`、`throughput`、`counters` 或 `timing`。这些命令检查声明并计算预算。实际 RTL、综合网表、CDC 路径、约束生效情况与布线后时序仍需分别核实。

例如，异步桥模板允许上游等待。若换成不可暂停的实时输入，就要计算输出端最长停顿、初始占用和时钟漂移。以每秒一亿拍为例，输出停顿 1 µs 就有 100 拍输入，即使 32 个位置全空也会溢出。仿真应复现这段停顿。若长期输入速率高于输出速率，还需控制速率或明确丢弃策略。

公共知识库只保存跨工程可复用的设计经验。工程日志、版本、实测值、专用例外与阈值归所属工程管理。每条经验说明原理（`principle`）、适用条件（`when`）、检查方法（`check`）和边界（`boundary`）。推荐先匹配特征，再检查 `requires` 列出的全部前提。例如，只有带帧语义且支持动态配置的流接口才会收到帧配置绑定建议。用户仍可用 `knowledge search` 查询其他条目。

`knowledge audit` 检查条目结构并按阶段统计。`knowledge replay` 用合成输入测试复位极性、帧配置绑定、队列守恒、最小事务间隔、形式验证空真、计数器回绕、综合结构和部署身份。每个模型覆盖正常、错误和不适用三种条件。模型自检不计入产品验收。

## 收集验收证据

```sh
fpga-flow ip acceptance plan
fpga-flow ip delivery plan
fpga-flow doctor
fpga-flow plan
fpga-flow validate --suite host
fpga-flow validate --suite sim
fpga-flow build --stage package --with-deps
fpga-flow ip acceptance status
fpga-flow ip acceptance audit
```

先核对计划覆盖的需求与交付内容。主机测试检查源码一致性，仿真使用 XSim。封装后，独立的 Vivado 进程在全新工程中导入解压后的 IP，生成目标文件。随后查看验收状态，按当前输入审计证据。即使需求关联的测试阶段已通过，也要核对断言能否发现实际错误。按产品要求加入反例、实现、板测或仪器测量。

三条验收命令均不执行工程阶段。若计划有效但结果缺失或已过期，`status` 会报告 `incomplete`，`audit` 则报告 `blocked`。此时应查看原因，重新执行受影响的阶段。

两个模板都在打包前执行 `route`，使用参考 BUFG 位置独立综合、布局和布线。检查内部端点、路由、建立、保持和脉宽。异步桥还核对两个 XPM 复位同步路径及两个 Gray 指针总线的偏斜。拓扑与报告格式按本例的 Vivado 版本核对，迁移时要重新审查。整机时钟、板级输入输出延迟仍由接入工程验证。

模板的 WNS、WHS 和 WPWS 下限均为 0 ns。按工程要求调整已有指标，例如将 WNS 下限改为 0.20 ns。自定义流程须在阶段的 `outputs` 中声明确切的 JSON 路径，并由脚本从报告提取实测值。

```toml
[[ip.acceptance.metrics]]
stage = "route"
report = "build/fpga-flow/ooc.json"
key = "wns_ns"
min = 0.20
```

取 JSON 顶层的有限数值字段。可用包含边界的 `min`、`max`，也可单独使用 `equals`。验收时核对记录中的输出哈希，字段缺失或数值越界会导致失败。需求所需的测试和生成指标的阶段都应纳入发布范围。另行核对提取脚本的单位和报告来源。

## 选择交付内容并核验

用户没有指定交付方式时使用默认的 `ip-standard`，包含 `README.md`、存在时的 `README.zh-CN.md`、已声明的契约及 bundle 产物。缺少 bundle 产物映射时，默认策略可从构建阶段的 ZIP 输出推断。用户有定制需求时，用下例替换模板的 `[delivery]` 表。路径相对于工程根目录，各文件名须唯一。每个产物都要对应发布范围内唯一一个阶段的逻辑输出。

```toml
[delivery]
preset = "custom"
documents = ["README.md", "contracts/design.toml"]

[delivery.artifacts]
vivado_ip = "build/fpga-flow/releases/MyBridge-1.0.0-vivado.zip"
```

```sh
fpga-flow ip delivery plan
fpga-flow release-plan --version 1.0.0
fpga-flow release-run --plan-id ID
fpga-flow ip delivery verify DIR
```

审阅计划后，将 `ID` 替换为返回的计划标识，`DIR` 替换为生成的本地交付目录。输入变化后重新规划。IP 交付自动附带 `acceptance.json`、`verify.py`、`delivery.json`、`SHA256SUMS`、`FPGAFlow-LICENSE.txt` 和 `FPGAFlow-NOTICES.txt`，不附加源码补丁。分发前仍应检查 IP 包本身包含的源码及许可范围。外部发布和板卡烧写需要单独执行。

智能体可使用只读 MCP 工具 `ip_design_review`、`ip_acceptance_status`、`ip_delivery_plan`、`knowledge_search` 和 `knowledge_recommend`。交接时分开列出用户要求、实测结果和尚未验证的部分。

## 解决问题后回填经验

每次修复实际问题并验证后，智能体须在交接前提炼可迁移的部分。先查重，已有条目可覆盖时记录引用。新知识须写入知识库并验证。根因未确认时记录待验证项，仅对当前工程成立的事实留在项目中。交接记录包含处置、知识 ID 和验证结果，可使用 `task-update --task-id ID --decision TEXT`。不能入库时说明阻碍和下一步。

安装版支持本机跨工程共享。以下为单条 `lesson.toml` 示例，仅在确有相应经验时使用。预览后人工或由智能体逐字段复核适用条件、合法例外和敏感信息，确认后再写入。工具可检查字段结构和完全相同的标题或原理，内容的通用性和语义重复仍需审查。

```toml
[QUEUE-101]
title = "核对取消后的队列容量"
kind = "pattern"
stage = "verification"
features = ["buffers", "cancellation"]
requires = ["buffers", "cancellation"]
principle = "取消操作只能归还仍由该事务持有的容量。"
when = "取消与正常完成可能并发。"
check = "让同一事务的完成和取消同拍抵达，核对可用容量只恢复一次。"
boundary = "允许延迟归还时在约定的完成边界核对，不能强制要求当拍恢复。"
```

```sh
fpga-flow knowledge search cancellation
fpga-flow knowledge contribute lesson.toml
fpga-flow knowledge contribute lesson.toml --apply
fpga-flow knowledge show QUEUE-101
fpga-flow knowledge audit
```

`knowledge audit` 显示本机库路径和条目数。使用相同状态目录的工程共享这些条目，设置 `FPGA_FLOW_STATE_ROOT` 可隔离存储。重复写入同一内容不会产生副本。修改本机条目时先查看旧条目，再预览修改并在写入时传入 `--replace OLD_SHA256`，取值来自预览的 `previous_sha256`。本机条目不覆盖内置条目。维护内置库时修改源码中的 `knowledge_data/cases.toml` 并补回归验证。命令不上传数据。
