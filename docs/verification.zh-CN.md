# 验证与发布检查

[English](verification.md) · **简体中文**

## 如何判断一次检查是否足够

| 想确认的问题 | 核对的证据 | 仍需单独确认 |
| --- | --- | --- |
| 结果是否来自本次设计？ | 输入指纹、工具版本、运行编号和产物摘要 | 设计功能是否符合需求 |
| 接口行为是否一致？ | 相同激励、有效条件、首个差异和采样范围 | 未覆盖的输入与时序场景 |
| 实现是否满足约束？ | 布线后的建立、保持、脉宽检查，失败端点与 DRC 报告 | 约束完整性、其他工作模式与实板表现 |
| 交付包能否复核？ | 独立保存的收据摘要、原始报告、候选排序与补丁 | 当前环境下的采纳决策和部署授权 |

例如，若建立和保持裕量均为正，脉宽检查仍有失败端点，该场景仍应判为失败。应保留场景名称和原始报告，分别记录全局与分场景结果，避免重复统计端点。

对 IP 工程，`ip acceptance status` 查询现有记录，`ip acceptance audit` 核对当前验收条件。查询成功时结果仍可能是 `incomplete`。复核优化包的不同检查级别见[优化手册](optimization.zh-CN.md)。

## 本地回归

在仓库根目录使用独立的 Python 3.15 虚拟环境。测试会读取用户配置，复核默认值时应隔离 HOME、XDG_CONFIG_HOME 和 XDG_STATE_HOME，取消 FPGA_FLOW_LOCAL_CONFIG 和 FPGA_FLOW_OUTPUT_DIR 覆盖。

```sh
python -m pip install build ".[simulation]"
python scripts/check_docs.py
PYTHONPATH=src python -m unittest discover -s tests -v
python -m build
python scripts/check_distribution.py dist
```

从不含旧构建产物的干净检出目录开始。逐项核对跳过的用例及其平台、工具和依赖要求。在另一空环境安装 wheel，从仓库外检查版本、命令帮助和[离线示例](walkthrough.zh-CN.md)。再对可信工程运行 `plan`。串口功能另装 `uart` 扩展，目标板的实际响应仍需在板上验证。

## 发布核对

标签去掉 v 后必须等于 pyproject.toml 中的版本和 CHANGELOG 的唯一二级标题。发布任务检查版本、运行测试、构建 wheel 和源码包、验证安装并生成 SHA256SUMS。下载三个附件后在同一目录执行 `sha256sum -c SHA256SUMS`。

## 需要持续复核的行为

- 两次导入同一依赖包时，锁文件内容应稳定。篡改包内容必须使校验失败。
- 对 Vivado 会写回的工程文件，仅允许清单声明的元数据变化。其他输入变化应使阶段失败。
- 定向发布只运行选择的构建阶段。前置仿真或 IP Catalog 证据不完整时不得绕过依赖。
- 新增或修改串口阈值后检查阶段指纹，确保旧结果没有被当成新条件下的验收。
