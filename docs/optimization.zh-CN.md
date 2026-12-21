# 从验证目标到本地 RTL 变更包

[English](optimization.md) · [智能体工作流](agent-workflow.zh-CN.md) · [仿真契约](simulation.zh-CN.md) · [架构导读](walkthrough.zh-CN.md)

先确定要回答的工程问题，再决定是否消耗一次新的物理实现预算。

| 工程问题 | 从哪里开始 | 何时继续 |
| --- | --- | --- |
| 这次改动影响哪些检查？ | `brief`、`fast-plan` | 核对输入、受影响的套件和执行范围 |
| 哪个设计值得进入实现？ | `candidate`、`staged` | 确认候选满足前置验证条件，且预算允许 |
| 哪些结果可以直接比较？ | `timing-review`、`timing-recheck` | 对齐器件、时钟约束和场景，单独列出缺失证据 |
| 是否采纳优化？ | `optimize plan`、`verify-optimization` | 按目标与硬限制复核测量值、补丁和收据 |


## 准备

在源码目录执行安装命令。在已配置的可信工程根目录执行其他命令。示例来自不同工程，按实际套件、路径和模式替换。每个 ID 使用对应 plan 命令返回的 plan_id。先读计划再执行。EDA 工具、模型库和求解器由主机提供。运行项目脚本或 HDL 前确认来源。动作声明与内存预留不能替代操作系统级隔离。

```bash
python -m pip install '.[simulation,optimization,mcp]'
fpga-flow fast-plan --goal quick-validation --changed tests/tb.sv --sim-suite smoke --no-xsim --budget-seconds 60 --json
fpga-flow fast-run --plan-id "$FAST_ID" --json
fpga-flow plan-status --plan-id "$FAST_ID" --json
```

## 决策复核与任务恢复

### 工程摘要与跨入口限额

参阅[实现预算规范](../src/fpga_flow/schema/implementation-budget-v1.schema.json)。XC7 的 physical summary 在具备对应位置数据时，将成对 RAMB18 半位置归入同一物理块，分列等效 BRAM 和实际占用块数。位置缺失或重叠时保留未知。半占用也不保证另一半能满足目标设计的布线和打包要求。

brief 与 MCP project_brief 汇总近期运行、锁状态和剩余实现次数。changed_paths 对应显式变更，仅读取快速计划预览，不保存执行计划。plan_id 支持快速计划和优化计划。未完成的优化目录只展示已记录的预留，先确认原执行者已停止再规划。摘要不触发恢复。

```sh
fpga-flow brief --changed rtl/top.v --limit 5 --json
fpga-flow brief --plan-id "$PLAN_ID" --json
fpga-flow design-review search observations.json --json
```

```json
{"account":"lab","ceiling":3,"stages":["hardware"]}
```

```json
{"baseline":"base","attempts":2,"seconds":45,"direction":"minimize",
 "observations":[
  {"id":"base","context":"A","value":60,"feasible":true,"seconds":20},
  {"id":"x","context":"A","value":45,"feasible":true,"seconds":19},
  {"id":"y","context":"A","value":40,"feasible":false,"seconds":18}],
 "orders":{"first":["x","y"],"reverse":["y","x"]}}
```

上面的第一个 JSON 为项目根目录可选的 implementation-budget.json。将 hardware 替换为真实阶段。可信同级工程使用相同 account 和 ceiling 时共享父目录中的 .fpga-flow-implementations.sqlite3。阶段列表可按工程不同。第一次有成本派发固定上限。普通构建、快速执行或发布流程中列出的阶段每次实际派发扣一次，study 每次物理试验扣一次，staged 和 optimize 统一在有成本的分段实现入口扣一次。仅读报告和完整缓存命中不扣。异常和中断不返还预留。它与既有快速计划的时间及次数账本同时生效，不替代正式审批。配置和账本须在会话间保留，删除、更换账户或迁移目录会丢失连续性。未声明的动作、外部直接调用工具、适配脚本内部的多次重试不在计数范围。仅使用本地磁盘。

第二个 JSON 是 design-review search 输入，MCP 使用 design_review 的 search 类型。每条顺序完整列举非基线项，基线也占预算。按顺序累计时间，不跳过超时项寻找便宜的替代。observed_regret 表示当前可行最优值与完整观测中最佳可行值之间的差距。顺序由调用方提供，回放不验证输入的真实性或决策时刻，不用于证明某种算法更优。

### 双口 RAM 访问窗口

单时钟无复位窗口中逐拍记录读写地址，关闭的端口使用 null。din 和 dout 为等宽的 01xz 字符串。consume 在取用读数据的时钟沿有效。latency 为正整数。MCP design_review 使用 memory 类型。

```sh
fpga-flow design-review memory trace.json --json
```

```json
{"width":2,"latency":1,"policy":"forward","samples":[
  {"cycle":17,"read":0,"write":0,"din":"11","dout":"00","consume":false},
  {"cycle":18,"read":1,"write":null,"din":"00","dout":"11","consume":true}
]}
```

observe 仅报告，forbid 禁止有效消费碰撞，forward 要求消费的是同拍写入值。末尾缺采样或有效数据未知保留未决，forward 未覆盖消费碰撞时也不判通过。结果仅针对所给窗口，不验证字节掩码、跨时钟、变延迟或器件的实际碰撞行为。

### 多文件候选与路径分组

在 physical closure 中用 --limit 设定返回的组数，默认 12，最多 100。至少两个名额时优先各保留一组 setup 和 hold。by_kind 汇总不受显示上限影响。

对于 2 到 32 个可信、无预处理指令且适合单一编译单元的 Verilog 或 SystemVerilog 模块，按顺序将每个成员原始字节和一个 LF 拼接为独立的 .sv 文件，总计不超过 4 MiB。以下为本地 Bash 示例，输出到新的非成员路径。MCP source_unit 只返回清单及核对结果。

```sh
fpga-flow source-unit rtl/child.sv rtl/top.sv --json
fpga-flow source-unit rtl/child.sv rtl/top.sv --emit > joined.sv
fpga-flow source-unit rtl/child.sv rtl/top.sv --check joined.sv --json
```

```json
{"source_units":{"baseline":["rtl/child.sv","rtl/top.sv"]}}
```

把示例字段加入 optimization.json。为每个多文件变体分别提供有序成员列表。仿真 design_sources、证明和实现清单都引用该变体唯一的合并文件。规划和离线复算核对顺序、成员内容和最终字节。交付的差异针对合并文件，不回写原始成员。此方式不承诺与任意分离编译、宏、外部文件或多语言工程等价。已有单文件流程保持不变。

physical closure 按检查类型、路径组、发送和接收层级统计报告内的路径记录、不同终点、布线延迟占优的数量及最差裕量。优先显示违例记录多的组。记录数受原报告选择范围限制，不可替代 STA 全局失败端点统计。

### 资源置换与独立诊断

同一本地磁盘、同一父目录下的受信任工程可用 --budget-id workspace.lab 共享快速计划预算，MCP 对应 limits.budget_id。第一次派发确定时间和实现次数上限，同一时刻只允许一个执行者消费。将父目录的 .fpga-flow-budgets.sqlite3 与各工程账本一起保留。计划状态的 brief 汇总审阅范围和已记录的进度。移动工程、改用其他 ID 或丢失数据库将破坏连续性。普通 ID 仍限于本工程。独立 study 与 optimize 入口仍使用各自预算。

优化清单的 policy 默认 strict-improvement。bounded-tradeoff 只允许 allowed_increase 列出的 lut、ff、bram 和 dsp 相对基线增加指定值，单位与原始指标相同。绝对 limits、主目标最低收益和三个时序裕量不退化仍需在每对测量上满足。pareto-exploration 按七项最差收益列出非支配解，仅审阅，不生成采纳补丁。optimize recommend 的 brief 说明当前分段默认场景内的覆盖、决策和预算，不能代替正式执行。physical summary 给出实际占用的 SLICEM、SLICEL、控制集和分布式 RAM，缺项保留未知。compare 附两份报告的最差路径，不能据此推断因果。

```json
{"policy":"bounded-tradeoff","allowed_increase":{"lut":80,"ff":16}}
```

以下为独立只读诊断。MCP design_review 使用相同的 kind 和 inputs，packing 传入含 report 文本的对象。文件上限 16 MiB。结果仅针对输入，不能授权、签核或替代原始测量。

```sh
fpga-flow design-review packing utilization.rpt --json
fpga-flow design-review width range.json --json
fpga-flow design-review stream samples.json --json
fpga-flow design-review budget experiments.json --json
```

下面依次是后三种输入。位宽判断不证明上下游值域。事务从同一周期开始，单时钟无复位，每拍记录一次，payload 使用包含全部边带的规范字符串，仅比较成功握手。延迟为两侧握手的周期差，允许非负区间，候选需采到最后一拍加最大延迟。空参考、截断或悬挂请求不能通过。预算仅计算仍缺的测量集合，ID 必须绑定实现环境、约束、策略和设计身份，不会修改执行账本。

```json
{"lower":0,"upper":16384,"bits":14,"signed":false}
```
```json
{"reference":[{"valid":true,"ready":true,"payload":"A"}],"candidate":[{"valid":true,"ready":true,"payload":"B"}],"min_delay":0,"max_delay":0}
```
```json
{"ceiling":2,"spent":0,"reserved":0,"experiments":{"left":["base","A"],"right":["base","B"]}}
```

```bash
fpga-flow fast-plan --changed src/module.vhd --diagnostic-only --budget-id sprint1 --json
fpga-flow capability-draft --stage rtl_cpu --json
fpga-flow study --campaign experiments/study.json --mode plan --intent verify --json
fpga-flow study --campaign experiments/study.json --mode verify --plan-id "$STUDY_ID" --approval-id "$APPROVAL_ID" --json
fpga-flow staged --campaign experiments/study.json --variant original --session fused --split-after place --json
fpga-flow optimize recommend --json
fpga-flow verify-optimization "$BUNDLE" --receipt-sha256 "$RECEIPT_SHA256" --level decision --json
fpga-flow --workspace fpga-workspace.toml plan --producer embedded_audio_ip --change-kind driver --json
fpga-flow state-review inventory.json --json
```

--diagnostic-only 显式创建只包含独立仿真的子计划。若还有未完成义务，局部通过后仍返回 incomplete 和非零退出码。派发前先读 required、runnable_now、minimum_budget、timing 和 telemetry。估时仅供调度。每次只读请求结束即释放摘要快照。分别登记 explicit_suites 与 negative_suites。capability-draft 只列待审内容，不能替代对脚本、命令摘要和嵌套动作的审阅。

等价请求以执行身份共享进度。多个任务共享额度时使用同一 budget ID。派发前先持久化预留，执行者崩溃时不会自动退还次数。通过 plan-status 检查尝试编号、子进程组和未执行动作。独立确认所有进程已停止后，使用 plan-reconcile 并指定 --plan-id、--attempt-id 和 --confirm-stopped。已登记的进程组仍在运行或无法核验时拒绝核销。核销不会自动发起新任务。恢复前须复查剩余预算与输入。

严格模式下的 study 需要相同的计划和一次性批准。MCP 使用 study_plan 和 mode 为 study 的 execute_plan。show 不启动实验。形式化超时、工具故障或覆盖不足时保留未决。只有经过核验的有效反例才能拒绝候选。冷缓存证明至少需要 361 秒，含调度余量。

默认会话为 separate。显式指定 fused 可在已审范围内合并连续阶段。--split-after 增加会话边界。archive 只读旧结果。用 --placed-sha256 指定的归档布局检查点只用于独立实验，不能视作当前工具环境的完整匹配。以 fused 会话、仅报告范围和 --audit-reopen 重新打开布线检查点独立复核。评估时计入必要复核的总开销，不能仅凭一次对照更改默认策略。

使用 next_experiment 或 optimize recommend 查询缺失的可比场景。禁止用历史领先项代替未测量的新基线。交付复核的 integrity 级别只校验文件。decision 级别还核对补丁、输入摘要、证据和当时的排名。旧包必要时指定可信的 --evidence-root 工程目录。behavior 只列复验缺口，不隐式启动工具。单独保存收据摘要。

工作区影响报告依据指定生产者和变更类型得出，须另行核对共享依赖锁，不授权导入、部署和缓存复用。state-review 输入 JSON 包含 before、proposed、allowed 和可选的 restored。各状态以键值快照或摘要表示，allowed 指定可变更键。此命令只检查传入记录，不连接或恢复实际设备。

## 统一验证

快速计划默认采用第 4 版格式，旧计划需要重新生成。quick-validation 先按变更路径选择独立仿真。diagnose 适用于有限范围排错，使用相同的快速停止机制。compare-candidates 显式绑定两个及以上设计。regression 保留项目规则和受影响套件。正式交付继续走独立发布入口。

项目使用 [verification.json 规范](../src/fpga_flow/schema/verification-v1.schema.json) 申报普通工程阶段。首次规划遇到未审阅的阶段会阻止执行。复核计划内 reviewed_inputs 对应的 contract 与实际命令，声明 action、reserve_mib、workers，scripts 保存适配脚本的相对路径和 SHA-256。将故意损坏的负例加入 explicit_suites，避免自动选择。任何未知动作、必需输入漂移、未覆盖的功能文件、超预算的实现请求均需处理后重新规划。单独仿真使用 simulation.json 的 design_sources 和有序 sources。只改变测试种子可以保留编译和展开产物。

同一计划内独立仿真与证明共享工作槽，项目阶段独占执行窗口。未缓存的形式化流程为三个各限 120 秒的命令预留 360 秒。默认实现次数为零。时间为派发与命令预算，文件校验及清理可能带来额外时间。启动后使用 plan-status 查询。锁仍由同一请求持有时只返回当前任务。若失联时仍有未确认的工具动作，检查原任务和预算记录后再另行规划。不要删除锁或覆盖原始证据来强制继续。

```bash
fpga-flow fast-plan --goal compare-candidates --changed experiments/compact.v --sim-suite baseline --sim-suite compact --seed 17 --backend iverilog --jobs 2 --proof-campaign experiments/study.json --proof-variant compact --json
fpga-flow candidate --json
fpga-flow timing-recheck --run-id "$RUN_ID" --scenario 720p60 --min-setup 0.5 --min-hold 0.2 --json
fpga-flow impl-history --stage hardware --max-attempts 2 --json
```

## 分段恢复与多场景时序

独立单时钟模块使用[分段实验规范](../src/fpga_flow/schema/staged-v1.schema.json)。先通过 SBY 和 EQY。synth、opt、place、route 和 report 各有独立收据，记录工具、源文件、约束、上游 DCP 和输出摘要。start 是允许开始的最早动作。缺少前置检查点时阻止执行。相同命令的 run 还需附上最新计划编号。恢复期间不重新运行有效上游。实际脚本只支持受限单时钟 XDC。严格项目单独 staged 入口只做规划，执行须在已批准的优化流程内。

timing-recheck 默认只重判已有报告。显式 --generate、--checkpoint 和 --dcp-sha256 允许针对缺失场景使用已核验 DCP 补报告。需要工程 timing-scenes.json 和匹配的原始输入。保留原始脉宽违例。独立分析不授予当前设计正式通过，也不会自动修复或写出位流。impl-history 的 --max-attempts 2 仅分析组合成本。缺少条件一致的样本就保留未知。

```bash
fpga-flow staged --campaign experiments/study.json --variant original --start route --stop report --max-implementations 1 --json
fpga-flow staged --campaign experiments/study.json --variant original --start route --stop report --max-implementations 1 --mode run --plan-id "$STAGE_ID" --json
fpga-flow transform plan --seconds 150 --json
fpga-flow transform run --seconds 150 --plan-id "$TRANSFORM_ID" --json
fpga-flow transform show --seconds 150 --json
```

## 受约束的结构变换

[transforms.json](../src/fpga_flow/schema/transforms-v1.schema.json) 生成隔离的无符号算术、流水或单写单读内核。用相同向量比较参考和候选，并确认注入的错误会被捕获。算术还执行有界 SAT 检查。Yosys 映射用于局部筛选，LUTRAM 原语与组合 LUT 分栏。实现时序、系统接口和真实碰撞行为均需独立核验。工程候选通过 [candidates.json](../src/fpga_flow/schema/candidates-v1.schema.json) 登记。候选间只允许 DUT 身份不同，使用同一测试台、激励、验证契约与相同指令的物理实测对照。

## 跨设计实验

[transfer.json](../src/fpga_flow/schema/transfer-v1.schema.json) 和[合成示例](../examples/transfer.json) 描述可移植经验。按设备、工具、目标时钟与设计特征过滤。按设计和时间隔离回测。单一设计的重复实验不能形成独立设计样本。推荐要求至少三个能按时间复核的独立留出设计。在最近至多八个留出设计中，任一指标的归一化平均绝对误差高于直接沿用基线时，停止推荐。耗时预留在历史上沿基础上加上窗口中最严重的低估值。首次分布突变仍可能超出估算，实际执行仍受独立预算约束。推荐仅供排序，不作为交付证据。运行仓库中的 scripts/audit_iterations.py 可独立回放[历史判定样例](../examples/iteration-audit.json)。

```bash
fpga-flow transfer --manifest experiments/study.json --mode export --json
fpga-flow transfer --manifest transfer.json --mode backtest --json
fpga-flow transfer --manifest transfer.json --mode recommend --json
fpga-flow optimize plan --manifest optimization.json --budget-seconds 600 --max-implementations 0 --json
fpga-flow optimize run --plan-id "$GOAL_ID" --json
fpga-flow optimize show --plan-id "$GOAL_ID" --json
fpga-flow optimize verify --plan-id "$GOAL_ID" --json
fpga-flow verify-optimization "$BUNDLE" --receipt-sha256 "$RECEIPT_SHA256" --json
```

## 自动选择和交付

[optimization.json](../src/fpga_flow/schema/optimization-v1.schema.json) 以项目候选清单为入口。bindings 将套件映射到实际证明与实现的 campaign 和 variant。负例可使用 null，不得晋级。priority 按顺序定义目标，minimum_gain 是第一个目标要求的最小改善量。limits 定义硬限制。实际实现上限不得超过项目 implementation_ceiling。优化器优先读取有效观测，必要时执行短测、证明和预算允许的新分段 OOC。对配对结果取各项最差改善量，禁止其他资源或时序退化。优先顺序在 Pareto 候选中作最终选择。

本地交付包含源文件、候选、统一差异文件、计划、证据、决策及收据。保存输出中的 receipt_sha256 到独立记录，用于离线校验。show 和 verify 只反映归档。再次 run 还要核对当前资格。incomplete 或 conflict 不产生采纳补丁。没有优势时保留原版。程序不会替换生产 RTL，不签发整机时序、板测或发布通过结论。

MCP 复用 plan、execute_plan、plan_status。optimization_plan 持久化本地计划，execute_plan 的 mode 选 optimization。严格模式使用原有一次性审批。candidate_review、timing_recheck、staged_plan、design_transfer、transform_review、optimization_evidence 只做审阅。
