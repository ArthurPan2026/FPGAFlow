# FPGAFlow Agent 工作流

[English](agent-workflow.md) · **简体中文**

`fpga-project.toml` 声明工程边界、目标板、工具、阶段依赖、验收条件和交付规则。工程可以位于 Git 仓库的子目录。运行目录保存清单快照、计划、日志与产物，主机状态目录保存任务、检查点、审批与交接记录。

## 共享验证预算

在工程的 `verification.json` 中用 `dispatch.guard_stages` 指定需要成本检查的阶段。给各阶段设置 `cold_seconds` 和 `covers`。少于五个非缓存成功样本时采用最大耗时，样本充足时取 P90。历史预测用于启动前检查，实际耗时由执行账本扣除。

快速调试的 `focus_rules` 仅移除对应路径的附带建议，保留显式要求、强制套件及其他路径的需求。`separate_builds` 仅分离指定构建，仍需完成的工作列入 `remaining`。正式发布的必测集合保持不变。

同一任务在 `fast-plan` 与 `validate --suite NAME --budget-id ID` 中沿用同一编号。初始预算默认 300 秒，可用 `--budget-seconds` 指定。MCP 使用 `validate_bounded`。同一编号重复调用不会补充余额。需要完整回归时用 `--full-reason TEXT` 说明原因。该入口不改变部署权限。

FPGAFlow 作为外部 Agent 的工作流协调层，负责项目边界管理、决策记录、测试筛选、缓存校验、声明式命令执行、检查点回滚与稳定交付打包。

## 接手已有任务

在工程根目录按顺序运行以下只读查询。先确认当前工程和目标板，再决定是否需要执行新任务。

```sh
fpga-flow brief --json
fpga-flow status --json
fpga-flow plan --json
```

用 `brief` 查看近期结果与建议，按 `status` 找到运行记录，再用 `plan` 确认本次依赖和缓存判定。若快速计划返回 `blocked`，先处理 `blockers`，再重新规划。执行、审批和部署各有独立条件。

## 构建前核对目标与缓存

先运行 `fpga-flow plan --stage deploy_jtag --json`，将阶段名替换为工程实际使用的部署阶段。检查 `local_config` 的来源、加载状态与同目录配置是否被忽略。统一清单默认使用主机配置。需要选择其他文件时，先审查其中的工具路径和环境变量，再设置 `FPGA_FLOW_LOCAL_CONFIG`。相对路径以清单目录为基准。内置 JTAG 部署缺少连接参数时，计划列出 `missing_target_options`。离线构建仍可单独执行。

串口和调试服务器由部署或验证阶段使用。若生成硬件或固件时也要嵌入连接参数，请在构建阶段显式声明输入或环境变量。检查计划中的 `action` 和 `detail`，确认失效范围后再运行。旧指纹包含传输配置时可能首次失效。历史快照只用于解释差异，缓存复用仍须核对完整指纹与产物。阶段执行记录不能证明厂商工具重新执行了哪些内部步骤。

仅为可重复的只读查询设置 `poll_until`。异步日志打断回显且已返回提示符时，普通状态轮询可在原时限内丢弃这次响应，重新发送并检查完整回显。含拒绝条件、指标或起止标记的步骤保留严格检查。禁止用轮询重复写入、复位或启动命令。

## 只读检查已有的物理设计

先用 `physical list` 查已有索引。只有显式执行 `physical index` 才会在未命中缓存时调用工具。下面前两条是两种独立的输入方式。第一条使用已审查的恢复状态和槽名，第二条使用工程内相对路径和可信来源提供的 SHA-256。把示例变量换成期望的顶层、器件、摘要、索引 ID 和实例路径。状态声明只说明该快照的来源，不能证明当前 RTL 和约束未变。

```bash
fpga-flow physical index --checkpoint routed --state build/fpga-flow/state/hardware_design_resume.json --provider rapidwright --top "$TOP" --part "$PART" --json
fpga-flow physical index --checkpoint build/design.dcp --sha256 "$EXPECTED_SHA256" --json
fpga-flow physical list --limit 20 --json
fpga-flow physical summary --id "$ID" --json
fpga-flow physical hierarchy --id "$ID" --depth 4 --sort bram --limit 8 --json
fpga-flow physical cells --id "$ID" --prefix "$INSTANCE" --json
fpga-flow physical leaves --id "$ID" --prefix "$INSTANCE" --json
fpga-flow physical memory --id "$ID" --limit 6 --json
fpga-flow physical fanout --id "$ID" --limit 10 --json
fpga-flow physical paths --id "$ID" --json
fpga-flow physical regions --id "$ID" --json
fpga-flow physical map --id "$ID" > build/regions.html
fpga-flow physical risk --id "$ID" --json
fpga-flow physical compare --id "$ID" --other-id "$OTHER_ID" --json
```

只打开可信的 7 系列 DCP。设置 `FPGA_FLOW_VIVADO` 或在 PATH 中提供与检查点版本相同的 Vivado，使用真实可执行文件路径。默认后端用 Vivado 在临时目录中打开副本，读取利用率、原语和逻辑网络，有位置数据时生成时序摘要。它不执行综合、布局、布线或回写原 DCP。单次工具调用超时为 240 秒。临时可读网表和副本在正常退出时移除。缓存内的网络名称、报告和日志仍属设计资料，请保留在工程内部。

可选后端在同一次 Vivado 会话中导出 EDIF，并用 Java 读取。已验证 Linux、Vivado 2025.2.1、JDK 21 和 [RapidWright 2025.2.2-beta](https://github.com/Xilinx/RapidWright/releases/tag/v2025.2.2-beta) 独立 JAR。将 `FPGA_FLOW_JAVA` 指向支持源码启动的 java，将 `FPGA_FLOW_RW_JAR` 指向本地 JAR，并设置 `RAPIDWRIGHT_PATH` 为含 data/parts.db、data/unisim_data.dat 和目标器件数据库的目录。工具包不分发这些文件。适配器关闭自动生成 EDIF 和自动下载。未布局时只读 EDIF，不推断布线。缺少依赖时显式选择默认后端或补齐本地文件。

索引键包含检查点身份、提取程序和工具文件摘要。查询按 ID 检查原 DCP、索引及所读数据文件的 SHA-256，不启动 Vivado 或 Java。摘要用于检出变化，不能认证来源。MCP `physical_query` 只读已有索引，先传 `view=list`，再传 `index_id` 和视图名。深度为 1 到 64，列表上限为 1 到 100。实例前缀按完整路径分量匹配。HTML 用 CLI 导出。

- `cells` 查询 Vivado 原语，`leaves` 查询 RapidWright EDIF 叶实例，两种统计口径可能不同。层级查询把超过深度的部分合计到该层，较浅节点只列本层直属资源。共享 LUT 按站点和槽位去重，跨层共享归最近公共父级。用同一 DCP 的 `resource_check` 检查总数。没有布局时不要把缺少物理计数解释成零。
- 存储视图列出直接占用最多的层级和端口配置，半块 BRAM 计 0.5。判断浪费还要核对逻辑深度、端口并发和字节写入。`regions` 按区域列出占用 BRAM 最多的直属层级。报告含已占用 Slice 时，`summary` 和 `risk` 将其与 LUT 用量分列。区域图显示资源占用，不测量布线拥塞。
- 物理扇出按站点引脚计数，逻辑回退按扁平引脚数排序。跨度是端点所在瓦片包围盒的半周长。关键路径仅对报告中最差的详细路径按完整网络名关联，最多展示 64 段。未匹配的物理属性留空。
- 比较方向为第二份减第一份，要求器件、顶层和工具版本相同。设计来源不明时不得推断优化收益。`risk` 提示需检查的基线异常和后续步骤。另查输入差异、受影响模块和历史成本。结果不代表时序签核、增量成功概率或复用授权，也不会自动重跑。

## 从源文件追到物理资源

```bash
fpga-flow physical trace --id "$ID" --stage hardware --source "$FILE" --line "$LINE" --json
fpga-flow physical trace --id "$ID" --stage hardware --prefix "$CELL" --json
fpga-flow physical capacity --id "$ID" --stage hardware --limit 30 --json
fpga-flow physical closure --id "$ID" --json
fpga-flow impl-history --stage hardware --refresh --json
fpga-flow impl-history --stage hardware --limit 10 --json
```

`trace` 以成功运行记录为范围。用 `--run-id` 选定旧运行。源码路径相对工程根目录，行号取实例声明或目标模块定义起始行。反向输入是完整实例名或原语名。MCP 的 `physical_query` 使用 `rtl_source`、`line` 和 `prefix`。层级用量包含子树，多个祖先不能相加。

核对 `provenance` 中的运行 ID、输入摘要、跳过的文件、`snapshot_verified` 及 `dcp_bound`。仅在记录输出摘要直接匹配 DCP 或核验过的恢复记录指向该 DCP 时标为已绑定。任一已扫描 HDL 与运行摘要不同都会阻止关联。匹配依赖层级名和源文件内的实例标签，未执行语言展开，不能证明网表等价。父级不明的通用名称、同名冲突、优化后消失的层级可能没有结果。混合语言库、宏与条件生成须人工复核。

`capacity` 支持部分命名参数、常量整数表达式、XPM MEMORY_SIZE 和显式指定块 RAM 的零起点 VHDL 向量数组。按 36 Kib 等效块统计原始位数。填充率仅为声明容量估算。取整下界未考虑端口宽深比、双时钟、字节写、并发或冲突模式。未知值和矛盾值不报节省量。`closure` 将时钟原语限制与数据路径分列，给出逻辑、布线和保持风险的检查顺序。不会自动调整约束。

`impl-history --refresh` 向工程输出目录下的 lab/implementation.sqlite3 导入最近的非缓存执行。重复导入按运行 ID 去重，记录摘要冲突时中止。只有经摘要核对的日志用于判定实现模式。无法归类的运行保留为 unknown。组合重试单列，不能据总耗时推算第一次失败的代价。盈亏平衡计算需要分开的全量成功、增量成功和增量失败样本。MCP `implementation_history` 仅查询历史快照。

## 单时钟小模块的形式验证和多目标实验

使用可信的独立 Verilog 或 SystemVerilog 源文件和 OOC 约束。配置相对路径从工程根目录解析。当前实现限定 Linux 上的 7 系列单时钟实验，安装 optimization 可选依赖，并在 PATH 中提供 sby、eqy、yosys、yosys-smtbmc、bitwuzla 和 vivado。属性文件定义 contract 顶层，直接实例化被测模块，包含有意义的断言和覆盖。每个版本使用一个无需外部 include 或存储初始化文件的源文件。以下是配置示例，需替换对应的工程文件。

```json
{
  "top": "dut", "part": "xc7z020clg400-1",
  "reference": "rtl/dut.v", "properties": "experiments/contract.sv",
  "constraints": "constraints/ooc.xdc",
  "variants": {"base": "rtl/dut.v", "candidate": "experiments/candidate.v"},
  "space": {"place": ["Default", "Explore"], "route": ["Default", "Explore"]},
  "objectives": {"lut": "minimize", "ff": "minimize", "wns_ns": "maximize"},
  "limits": {"wns_ns": {"min": 0}, "whs_ns": {"min": 0}, "wpws_ns": {"min": 0}},
  "seed": 17, "budget": 6
}
```

```bash
fpga-flow study --campaign experiments/study.json --mode verify --json
fpga-flow study --campaign experiments/study.json --mode show --json
fpga-flow study --campaign experiments/study.json --mode run --steps 1 --json
```

verify 先运行 SBY 归纳证明和可达性覆盖，再调用 EQY 与参考 RTL 比较。SBY 深度 12，EQY SAT 策略深度 8。检查实际证明日志、覆盖轨迹及反例。证明失败不能自动归因于设计错误。先核对复位、建模和分区切点。未验证的外部行为、板级时序与活性不在此证明内。

show 只读已有实验并建议下一组参数。MCP `study_report` 也只读。run 最多按 steps 和剩余预算执行新实验，默认一次。检查证明、综合、布局布线和报告后才纳入 Pareto 前沿。单次形式工具限时 120 秒，Vivado 限时 240 秒。失败和被拒候选留档，遇执行错误停止。中断后若发现 pending，先检查目录和证据，不自动重试。对比时用相同策略，区分参数组合与不同的目标向量。工具入口、脚本或输入变化可能产生新实验身份。lab 中的证据属于工程内部资料，不能代替交付签核。

后端选择、逐周期检查和重复结果早停策略见[仿真规划与失败重放](simulation.zh-CN.md)。

## 分层比较输入和追踪 RTL 变更

```sh
fpga-flow impact --stage hardware --checks --json
fpga-flow impact --stage hardware --run-id RUN_ID --changed rtl/bridge.sv --timing --checks --json
```

将阶段、运行编号和路径换成工程实际值。第一条比较指定构建或测试阶段与同目标最近一次成功运行的输入。第二条聚焦一次计划中的编辑。可重复传入 `--changed`，指定的关注范围与实测的 `input_changes` 分开显示，适合在动手前评估影响。MCP 接口 `change_impact` 接受 `stage`、`target`、`run_id`、`changed_paths`、`timing` 和 `checks`。

1. 先看 `baseline_run`、`issues`、`layers` 和 `contract_changes`。分析器核对历史快照与阶段指纹，快照缺失时不推断相等。分层按工程声明的测试目录及文件类型归类，供定位差异使用。Tcl 也可能改变设计。完整缓存仍由原引擎核验，包括上游产物。需要调用 Git 的外部依赖保留为未知。命令不探测工具版本，不执行测试或实现，不写缓存。
2. 从 `scope` 查看直接命中和下游阶段。`--checks` 区分工程规则要求的套件与候选套件。候选可来自测试台、套件与输入文件的联合匹配或测试阶段输入。先看各套件是否缺少前置产物。必测套件已完整覆盖的候选会移到 `covered_candidates` 并注明覆盖来源。命中缓存不会把必测项目从计划中删除。
3. 从 `rtl.files` 查看一条引用链、边沿信号、疑似复位名和可能的实例标签。索引扫描本阶段与已登记测试台，按忽略大小写的标识符和字面量包含关系保守匹配。单文件限 2 MiB，总量限 32 MiB。宏、生成逻辑、已删除的定义、库绑定和综合改名都可能导致误报或漏报。此分析没有展开完整设计，也不判定实际时钟域。
4. `--timing` 在已核验摘要的历史报告里匹配完整层级段名。按报告、段名、路径类型及起止端分别保留裕量最小的路径，最多展示 20 条。上层引用者匹配到的路径可能属于同级其他电路。命中和未命中都不能证明时序影响，签核仍需核对实际实现及约束。

快速计划识别已暂存、未暂存、未跟踪及重命名前后的路径。[第 4 版计划](optimization.zh-CN.md)把共享依赖合并到同一张图。计划锁定所选阶段的本地输入集合和契约。执行前若有变化须重新规划，独立测试结束后还会复核构建输入。旧版计划需要重新生成。

## 控制实现成本

先查环境、计划和既有证据。阶段名、运行编号和源码路径需换成工程实际值。最后一条会在本机启动解析器，仅对当前目录内可信的源码使用。

```sh
fpga-flow providers
fpga-flow advise --stage hardware --limit 100 --inspect-logs --json
fpga-flow timing-review --run-id RUN_ID --json
fpga-flow rtl-check rtl/core.sv rtl/bridge.vhd
```

`providers` 只检查路径和包版本，不验证授权。默认读取最近 100 条阶段记录，`--limit` 可选 1 到 500，再按目标筛选。`advise` 单列缓存命中，按实际尝试统计失败耗时、成功耗时中位数和 P90。相同指纹重复运行可能是有意的对照，失败耗时也不能直接计为浪费。加上 `--inspect-logs` 后按 SHA-256 核对日志，区分检查点恢复、全量实现、增量实现、增量转全量和未知。若成功增量、失败增量和成功全量都有独立耗时，就用中位数估算失败后再跑一次全量时需要的最低成功率。合并记录不拆分估算，跨版本历史不用于预测成功率。

`timing-review` 核验运行记录登记的时序报告，列出建立、保持、脉宽违例及详细路径中裕量最小的端点。辅助报告提供利用率和 CDC 统计，日志提供分阶段耗时、拥塞和复用率。缺失信息保留为未知。找不到时序汇总或核验失败时命令失败。报告完整但含违例时仍返回 `report-only`，必须另行检查项目验收规则。MCP 对应接口为 `build_advice` 和 `timing_review`。

只允许编译应用且要求硬件和平台都复用时，运行 `fpga-flow build --stage app --with-deps --reuse-only hardware --reuse-only platform`。只保护点名的阶段，允许探测工具版本。缓存失效报 `FLOW-REUSE-REQUIRED`，拒绝强制重跑和范围外的阶段。快速计划绑定已审阅动作和构建缓存，先派发独立短测，再安排需要实现预算的节点。旧计划需重新生成。请在迭代规则里选择耗时短、能发现问题的测试。可将 `rtl-check` 声明为测试命令，调用 slang 解析和 GHDL 导入，每个工具限时 30 秒。头文件、宏、库依赖、功能仿真和签核仍由工程覆盖。

### 可选的离线探索

在独立环境安装 `optimization` 可选依赖，在仓库内运行 `fpga-flow explore --campaign examples/exploration.json`。示例使用合成数据。MCP 的 `suggest_experiment` 接受同样的 JSON 对象。设计基线应包含约束和工具版本，另需给出离散参数、目标方向、硬限制和尝试次数预算。待执行、失败和拒绝的记录都消耗预算。只有通过且满足限制的观测进入 Optuna 和帕累托集合。调用方须先保存返回的待执行候选再请求下一组。接口不会启动实现、修改约束或批准发布。

## 架构与范围

- 每个工程由单一清单文件 `fpga-project.toml` 描述项目身份、目标板、工具链要求、阶段 DAG、迭代规则、发布门禁与交付策略。
- 盘点报告、执行计划、运行日志与构建产物保存在运行目录；任务日志、检查点、审批记录与交接包保存在本机状态目录。
- 工程目录可嵌套在更大的 Git 仓库内，Flow 以工程根目录作为输入指纹与交付边界，并保持原有目录结构。

## 项目盘点与配置迁移

快速计划受阻时，MCP 的 `execute_plan` 返回 `status=blocked`、计划编号、阻塞原因 `blockers` 和 `commands_launched=false`。先处理阻塞原因，再重新规划和执行。

`migrate-hardware` 用于导入历史硬件证据，适用于输入均在本地的独立硬件阶段。核对目标、工具版本与输入摘要。输入发生变化时，在 `equivalent_inputs` 中说明新摘要、理由以及未变动的来源文件。每项输出须对应独立的历史文件。导入时用 `timing_summary.rpt` 和 `drc.rpt` 复核 `qor_gate.tsv`，并在记录成功前重新核验输入。报告缺失或数值矛盾会阻止导入。成功导入只说明历史证据通过上述核验，未重新综合或验证实板。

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
