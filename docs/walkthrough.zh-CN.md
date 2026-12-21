# 从一次请求读懂 FPGAFlow

[English](walkthrough.md) · **简体中文** · [返回首页](../README.zh-CN.md)

## 先复现三个判断

在干净的 Python 3.15 环境中，从仓库根目录运行。示例不调用 EDA 工具，也不连接板卡。

```sh
python -m pip install .
python examples/offline_review.py
```

[示例](../examples/offline_review.py)先给出一次地址 0 的同拍读写。下一拍消费者拿到未知值，检查返回 incomplete。把读结果改成写入值，forward 约定通过。最后给出两组共用基线的实验，基线与两个候选合计需要三次实现，额度只有两次，结果为 blocked。任一预期不成立时，程序以异常结束。

## 谁做决定，谁执行

![架构](figures/platform.zh-CN.svg)

工程师和智能体通过[命令行](../src/fpga_flow/cli.py)与 [MCP](../src/fpga_flow/mcp_server.py)使用同一执行引擎。横向阅读四项工程任务，向下看执行引擎如何依据工程声明检查身份、权限与预算。外部工具、工程记录与板卡各有独立的使用条件。参阅[设计原理](principles.zh-CN.md)。

| 阅读顺序 | 要解释的问题 | 源码入口与练习 |
|---|---|---|
| 1 | 工程现在知道什么？ | 读 [brief](../src/fpga_flow/experiment_budget.py)，分辨最近记录、实际锁、预览和正式计划。改变一个文件，看 preview 如何变化 |
| 2 | 哪些任务必须执行？ | 从 [prepare](../src/fpga_flow/decision.py) 追到 [summarize](../src/fpga_flow/planning_view.py)。将工作槽限制为一个，保留未完成的验证义务 |
| 3 | 历史结果还能用吗？ | 读 [文件指纹](../src/fpga_flow/fingerprint.py)和 [阶段执行](../src/fpga_flow/engine.py)。用损坏输出与恢复源文件时间的测试检查复用边界 |
| 4 | 崩溃后如何继续？ | 对照 [任务账本](../src/fpga_flow/execution_book.py)和 [分段实现](../src/fpga_flow/staged.py)。找到持久化预留、存活检查和 DCP 身份复验的位置 |
| 5 | 为什么不能直接宣布赢家？ | 从 [场景比较](../src/fpga_flow/comparison.py) 读到 [候选排名](../src/fpga_flow/optimization.py)。区分缺测、硬条件否决、归档领先和当前采纳 |
| 6 | 另一台机器可以复核什么？ | 读 [交付审计](../src/fpga_flow/delivery_audit.py)。尝试解释为何文件没变、历史决策正确、当前行为验证充分是三个不同问题 |

## 常见误判

- 相同版本号可能对应不同开发快照。复现实验时同时保留提交、源码清单、安装包摘要、配置和工具版本。
- 旁路对照要分别检查设置和颜色的写使能。无有效消费的轨迹不能证明转发正确。
- 少一个 RAMB18 只说明减少半块等效容量。要判断是否空出一个完整位置，必须比较两个已布线设计的放置坐标。
- 共享实现额度、项目自身的审批与一次计划的时间限制独立生效。直接在外部启动的工具不会自动扣费。详见[优化手册](optimization.zh-CN.md)。

## 维护者如何验收

从新的检出目录执行，确保 dist 中没有先前构建。测试会按可用平台、工具与可选依赖跳过个别用例，应单独核对跳过原因。源码分发包和 wheel 都必须包含所需运行资源。

```sh
python -m pip install build ".[simulation]"
python scripts/check_docs.py
python -m unittest discover -s tests -v
python -m build
python scripts/check_distribution.py dist
```

最后在另一独立环境安装 wheel，从仓库外读取版本并运行示例。已安装的 Python 包不附带 Vivado、板卡或第三方 IP 实现。
