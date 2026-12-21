# 仿真规划与失败重放

[English](simulation.md) · [智能体工作流](agent-workflow.zh-CN.md) · [可编辑架构图](figures/simulation.zh-CN.drawio)

![从输入规划到仿真结果重放](figures/simulation.zh-CN.svg)

**先区分运行、比较和重放。** `sim run` 检查单个后端的结果，`sim compare` 对照不同后端的采样轨迹，`sim replay` 按历史编号核对输入身份后重新执行。只想查记录时使用 `sim history`。

例如，若契约写明 `valid_when = {"data": "valid"}`，则 `valid=0` 时两个后端的数据可以不同。先核对激励与控制位，再查看有效周期内的首个差异。保留原始差异有助于排查初始化行为。

## 首次运行

第一条命令在 FPGAFlow 源码目录执行，其他命令在包含工程描述符的可信工程中运行。仿真器需单独安装并加入 PATH。simulation 扩展提供 JSON Schema 校验，只有参数探索需要 optimization。最后一条命令中的 RUN_ID 取自历史记录中的仿真或比较编号。

```bash
python -m pip install '.[simulation,optimization,mcp]'
fpga-flow sim providers --json
fpga-flow sim plan --suite smoke --json
fpga-flow sim run --suite smoke --backend iverilog --json
fpga-flow sim benchmark --suite smoke --repeat 2 --jobs 2 --memory-mib 4096 --json
fpga-flow sim compare --suite smoke --jobs 2 --json
fpga-flow sim history --suite smoke --limit 10 --json
fpga-flow sim replay --run-id "$RUN_ID" --json
```

MCP 提供只读的 `simulation_providers`、`simulation_plan` 和 `simulation_history`。仿真执行需显式调用 CLI。独立测试返回 `signoff=false`，工程交付继续沿用既有发布套件、厂商检查和实板验收流程。

## 契约与工具范围

按[版本化契约](../src/fpga_flow/schema/simulation-v1.schema.json)编写 `simulation.json`，也可通过 `--manifest` 指定相对工程根目录的路径。请根据工程修改下例的文件路径，在测试台实现通过标记及采样约定。

```json
{
  "version": 1,
  "suites": {
    "smoke": {
      "sources": ["rtl/dut.sv", "tests/tb.sv"],
      "top": "tb",
      "pass": "SIM_PASS",
      "backends": ["iverilog", "verilator", "xsim"],
      "four_state": false,
      "vendor": false,
      "seed_port": "SEED",
      "timeout": 120,
      "trace": {
        "fields": ["input", "valid", "data"],
        "valid_when": {"data": "valid"}
      }
    }
  }
}
```

| 后端 | 输入与执行阶段 | 预留 MiB |
|---|---|---:|
| iverilog | Verilog/SV 合并编译与展开，使用 vvp 运行 | 256 |
| verilator | Verilog/SV 带时序的 C++ 转换，单任务 make，运行本机程序 | 1536 |
| ghdl | VHDL-2008 分析、展开为本机可执行程序、运行 | 512 |
| xsim | xvlog 或 xvhdl 编译，xelab 生成快照，xsim 运行 | 2048 |

同一语言内按声明顺序编译。混合语言与识别出的厂商模型交给 XSim。原语扫描只覆盖部分名称，有厂商依赖时要主动声明。需要四态语义时排除 Verilator。外部包含文件、ROM 加载、特殊库与生成型 IP 继续使用工程适配器。GHDL 需要能生成可执行程序的后端。本轮验证的 Linux LLVM 套件自带链接器和运行库，满足探测条件时仅在该套件内使用。仅在 PATH 检出命令无法证明语义兼容。

SV 测试台读取 `+SEED=N` 和按序编号的向量文件参数，如 `+VECTOR0=vector0.dat`。GHDL 用同名整数泛型传递种子，暂不接收向量文件。固定测试可省略 seed_port。确定性激励生成器必须实际使用种子。避免读取未登记文件或依赖系统时间。子进程没有沙箱隔离，只在可信的 HDL、工具和缓存上执行。

## 成本与失败处理

规划先排除语义不兼容和内存预算不足的后端，再按各阶段未命中的次数估计命令耗时。每个阶段使用同一身份最近至多 100 条成功记录中的实测中位数，缺样本时标明使用初值。估算不含调度、复制与并发竞争。基准测试对每个选中后端的首个种子强制冷编译，后续种子和重复测量复用模型。自动基准和差异检查要求全部声明的工具可用。只需测量一种工具时可显式指定基准后端。

并发上限取任务数设置（1 至 16）、可用 CPU 数和按最大后端预留量算出的工作进程数三者最小值。内存预算用于调度，操作系统不会强制限制峰值。每条命令单独计时和超时。单批允许至多 128 个互异的 31 位非负种子、20 轮重复、合计 256 次运行。首批失败后不再提交后续种子。

工程输出目录的 `simulation-v1` 存放独立运行目录和带哈希的缓存清单。编译身份包含有序源文件、工具、适配器与选定环境变量。展开包含顶层，运行包含种子、向量、通过标记和采样契约。缓存命中不会增加耗时样本。重放先核对身份，再复用可用模型并强制运行。失败时保留日志和测试台生成的 VCD。重试前先看首个失败阶段。身份变化导致拒绝重放时，恢复原输入或发起新实验。

每周期在稳定采样点按字段顺序输出一行，如 `SAMPLE 0010 1 1010`。首个后端为参照，逐一比较其余后端。分别报告原始差异与功能差异。只有双方有效位同时为零且位宽一致时，相应载荷才可不同。有效信号出现 X/Z、控制位未知、位宽变化或样本缺失均会失败。周期从 1 开始计数。建议将输入激励也纳入采样。自检和差异检查的结论仅覆盖已观察的行为。

```bash
fpga-flow sim run --suite smoke --seed 11 --seed 42 --jobs 2 --fresh --json
fpga-flow study --campaign experiments/study.json --mode show --min-trials 4 --patience 2 --json
```

工程数据库 `lab/implementation.sqlite3` 保存执行身份、各阶段耗时、比较编号和重放关系。study 的 run 还会归档已复核的证明及实现记录。show 和 MCP 的 `study_report` 只做审阅。patience 默认为零，表示关闭早停。启用后，须先让所有变体至少通过一次，并满足最少合格次数。当最后连续 N 次合格目标向量均与先前某次一致时，停止下一次候选执行。拒绝会中断连续计数。目标向量相同不能证明网表相同。消耗实现预算前先审阅早停判据。
