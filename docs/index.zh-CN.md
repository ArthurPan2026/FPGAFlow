# FPGAFlow 2.0.1 用户手册

[English](index.md) · [中文首页](../README.zh-CN.md)

本手册按任务组织。第一次接触平台，先运行[离线示例](../README.zh-CN.md#快速开始)，再选择一个入口。下文使用 POSIX shell。命令中的路径、阶段、套件与编号均需替换成自己工程里的值。

| 我的任务 | 从这里开始 | 完成标志 |
| --- | --- | --- |
| 没有 FPGA 工程，想试用 | [新建独立 IP](#新建独立-ip) | 能区分契约审查与验收缺口 |
| 有 Vivado 或 RTL 工程 | [盘点并接入](#盘点并接入) | 目标、输入、工具和依赖经过复核 |
| 让智能体接手工作 | [连接与交接](#连接与交接) | 能查询工程且知道哪些操作需要批准 |
| 评估一个 RTL 修改 | [从改动到结果](#从改动到结果) | 能从计划找到对应运行和证据 |

## 安装与主机配置

基础安装和 Python 版本见[快速开始](../README.zh-CN.md#快速开始)。在源码目录内按需安装扩展，切换到工程目录后再运行工程命令。

```sh
python -m pip install '.[simulation,optimization,mcp]'
fpga-flow sim providers --json
```

`simulation` 提供模式校验，`optimization` 提供实验搜索依赖，`mcp` 提供智能体服务。串口与手册渲染分别使用 `uart` 和 `docs`。仿真器、求解器及厂商工具需另装。参照[主机配置示例](fpga-flow.local.toml.example)配置工具路径和设备；共享工程只声明可移植的规则。使用 `FPGA_FLOW_LOCAL_CONFIG` 时先核实文件来源。

## 新建独立 IP

在可写且不属于任何已有工程仓库的父目录执行。第一条只预览，核对目标后再使用第二条，后者会创建独立 Git 工程。

```sh
fpga-flow ip init MyBridge --template axis-async-bridge
fpga-flow ip init MyBridge --template axis-async-bridge --apply
cd MyBridge
fpga-flow ip review
fpga-flow ip acceptance plan
fpga-flow ip acceptance status
fpga-flow ip acceptance audit
```

新工程可能通过契约审查，同时缺少实测证据。此时 `status` 可返回 `incomplete`，最后的审计会以非零退出码结束。先把需求映射到测试，确认必测套件、时钟、复位和背压约定，再按[IP 开发手册](ip-development.zh-CN.md)补齐证据。使用已发布 IP 则从[安装、锁定与生成集成脚本](ip-catalog.zh-CN.md)开始。

## 盘点并接入

已有清单的工程可直接跳到下方三条查询。对没有清单的工程，先运行第一条命令。将返回的 TOML 草案单独保存为 `draft.toml`，核对顶层、源文件顺序、约束、输出路径与板卡，再预览差异。

```sh
fpga-flow inspect /path/to/project --make-manifest --json
fpga-flow manifest-preview --project-root /path/to/project --manifest draft.toml --json
```

盘点用于发现文件和缺口。涉及 Vivado 实际编译顺序时，按[工程工作流](agent-workflow.zh-CN.md)进行只读 XPR 查询。写入前检查备份和当前文件摘要。已有清单发生变化就重新预览。切换到含 `fpga-project.toml` 的根目录。

```sh
fpga-flow brief --json
fpga-flow doctor --json
fpga-flow plan --json
```

如果工具缺失，先修正主机路径并重新执行 `doctor`。若发现不属于目标工程的文件，先修正工程边界。确认 `plan` 中的阶段和复用理由，再进入下一步。

## 连接与交接

按照[首页 MCP 步骤](../README.zh-CN.md#快速开始)，在客户端的标准输入输出服务配置里填入虚拟环境中 `fpga-flow` 的绝对路径。参数依次为 `--project`、清单绝对路径和 `mcp`。远程客户端可由 SSH 启动同一命令，路径按构建主机解析。不要把登录横幅写入协议标准输出。

1. 用 `project_brief`、`project_status` 和 `run_history` 确认工程、历史与缺口。
2. 用 `start_task` 记录目标，修改前以 `begin_checkpoint` 指明受影响路径。用 `plan` 审阅动作，只有在条件满足时才调用 `execute_plan`。
3. 中断后先用 `plan_status` 核对原计划。确认任务是否仍在运行，避免重复分配预算。用 `update_task` 记录决定，`export_handoff` 导出交接。
4. 回滚前核对路径和后续人工修改。检查点不能撤销烧录或硬件副作用。详见[计划恢复与审批](agent-workflow.zh-CN.md)。

## 从改动到结果

假设工程配置了按路径选择测试的规则，改动的是 `rtl/top.sv`。以下命令生成快速计划。

```sh
fpga-flow fast-plan --changed rtl/top.sv --json
```

查看 `status`、`plan_id` 和 `blockers`。若受阻，先解决缺口，再生成计划。将已审核的就绪计划编号赋给 `FAST_ID`。以下第一条会实际执行任务，严格审批模式还需提供对应批准。

```sh
fpga-flow fast-run --plan-id "$FAST_ID" --json
fpga-flow plan-status --plan-id "$FAST_ID" --json
fpga-flow history --limit 5 --json
```

复核输出时先确认是否启动工具，再核对运行编号、当前输入和日志。若源码在审批后发生变化，不沿用旧计划。通常可从工程输出目录下的 `runs/<run-id>/` 查看阶段记录。仿真、实验和物理索引另有自己的记录位置。

## 专题手册

[接口速查](reference.zh-CN.md)列出 CLI、MCP 和物理分析子命令，以及常见返回状态。

| 目标 | 手册和关键检查 |
| --- | --- |
| 仿真与重放 | [仿真契约](simulation.zh-CN.md) · 种子、有效条件、首个差异、缓存和强制执行 |
| 形式验证与物理分析 | [工程工作流](agent-workflow.zh-CN.md) · 单时钟假设、证明反例、DCP 身份和资源定位 |
| 调整 RTL 与实现预算 | [优化手册](optimization.zh-CN.md) · 候选、阶段恢复、场景、预算和独立复核 |
| 共享 IP 和软件 | [跨工程工作区](workspaces.zh-CN.md) · 发布包校验、依赖锁、可选回归和资源锁 |
| 实板与交付 | [串口验证](uart-validation.zh-CN.md) · [IP 发布](ip-development.zh-CN.md) · [验收依据](verification.zh-CN.md) |
| 阅读实现 | [系统架构](architecture.zh-CN.md) · [设计原理](principles.zh-CN.md) · [源码导读](walkthrough.zh-CN.md) |
| 核对结果 | [四个案例](cases.zh-CN.md) · [版本验证记录](validation.zh-CN.md) · [支持与许可](rights.zh-CN.md) |

## 排错顺序

工具无法启动时先看主机配置和首条错误。缓存未命中时依次比较源码、约束、依赖产物和工具版本。若仿真失败，保留种子和原始日志，再区分编译失败、工具超时和设计反例。验收被拒时先核对缺失的证据，不通过删除测试或降低门槛消除错误。
