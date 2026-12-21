# FPGAFlow 架构

[English](architecture.md) · **简体中文**

## 模块分工

![执行架构](figures/flow-overview.zh-CN.svg)

[Draw.io 图源](figures/flow-overview.zh-CN.drawio)

图 1 展示一次工程任务如何执行。应用工程声明源码、测试和板级行为。引擎负责依赖排序、缓存复核、资源加锁与运行记录。

| 环节 | 引擎做什么 | 工程师应核对什么 |
| --- | --- | --- |
| 读取清单 | 解析 `--project`、`--config` 或 `--workspace` 指定的输入，盘点 XPR、BD、IP-XACT 和源码引用 | 工程根目录、目标板和实际参与构建的文件 |
| 调度阶段 | 按依赖顺序执行命令或调用工具适配器，将标准输出与错误输出写入运行目录 | 阶段顺序、缓存依据和工具版本 |
| 访问设备 | AMD 适配器处理 JTAG、QSPI 操作，串口适配器执行声明的命令及断言 | 设备身份、授权范围和实测响应 |

Zynq JTAG 适配器使用 XSDB Tcl 命令行。仅配置 XSCT 的 JTAG 阶段会在工具探测前收到迁移提示。应用工程可通过 `vitis -s` 创建平台和软件域，让 Vitis Python API 在厂商工具环境中运行，与 FPGAFlow 的 Python 3.15 环境分开。


## 跨项目 DAG

![跨项目产物流程](figures/workspace-dag.zh-CN.svg)

[Draw.io 图源](figures/workspace-dag.zh-CN.drawio)

图 2 从左上角开始，沿箭头读取共享 IP 的打包、导入、应用构建和部署流程。虚线指向工作区记录。图中的回归节点为可选项，实际依赖关系由工作区清单决定。

workspace 节点有 `flow` 和 `artifact_import` 两类。前者调用项目阶段，后者消费成功 release 的 IP 与 PS ZIP。导入核对 `SHA256SUMS`、包成员、版本、VLNV、revision 和来源提交，保存替换前后目录树哈希。替换失败时恢复已有目录。

`resources` 指定共享工具和设备。主机状态目录中的资源锁协调多个 workspace。节点失败后，下游节点记录为 blocked。`optional = true` 的节点默认记录为 skipped，`--include-optional` 将其纳入运行。配置示例见 [workspace 使用说明](workspaces.zh-CN.md)。

## 指纹、缓存与运行记录

命令阶段默认设置 `PYTHONDONTWRITEBYTECODE=1`，避免 Python 导入模块时改动源码目录。单个阶段可以显式覆盖该设置。生成的缓存应放在输入目录之外。需要交付的字节码应声明为输出。

发布操作支持完整流程和单阶段刷新。指定 `release --stage release` 后，FPGAFlow 只重跑该发布阶段，并要求其前置阶段已有有效缓存。这样可在源码提交变化后更新发布包来源信息，同时沿用已验证的仿真和 IP catalog 产物。

阶段指纹由输入哈希、依赖产物、argv、工具版本、provider 参数和目标身份组成。缓存命中前重新计算指纹并验证输出哈希。失败尝试与上一次成功产物分别记录。

每次运行保存于 `build/fpga-flow/runs/<run-id>/`，包含 `run.json`、日志和 `work/`。仓库外索引保存阶段摘要与输入锁。`status`、`history`、`resume` 和 `watch` 提供状态、恢复建议与日志查询。

## 工程与设备操作

本地主机 overlay 提供工具路径、连接地址和串口。项目清单保存目标身份、阶段图、输入和产物规则。`doctor` 按所选阶段检查工具及连接配置。

`--allow-destructive` 授权破坏性部署，`--allow-side-effects` 授权清单声明的外部副作用。UART 的 `require_command_echo` 支持全阶段和单步骤设置，响应断言从当前命令回显之后开始匹配。

核心使用 Python 标准库，串口支持由可选依赖 PySerial 提供。CI 覆盖 Linux 与 Windows。复核方法见[验证与发布检查](verification.zh-CN.md)。
