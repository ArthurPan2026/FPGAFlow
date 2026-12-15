# 验证与发布检查

[English](verification.md) · **简体中文**

## 本地回归

在仓库根目录使用独立的 Python 3.15 虚拟环境。测试会读取用户配置，复核默认值时应隔离 HOME、XDG_CONFIG_HOME 和 XDG_STATE_HOME，取消 FPGA_FLOW_LOCAL_CONFIG 和 FPGA_FLOW_OUTPUT_DIR 覆盖。

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
python -m pip install build
python -m build
```

在另一个空环境安装 wheel，核对 `fpga-flow --version`、命令帮助和已有清单的 plan。串口功能另装 uart 扩展。模拟串口覆盖正常结果、越界值、重复字段、旧提示符和超时，硬件验收还需在目标工程执行。

## 发布核对

标签去掉 v 后必须等于 pyproject.toml 中的版本和 CHANGELOG 的唯一二级标题。发布任务检查版本、运行测试、构建 wheel 和源码包、验证安装并生成 SHA256SUMS。下载三个附件后在同一目录执行 `sha256sum -c SHA256SUMS`。

## 需要持续复核的行为

- 两次导入同一依赖包时，锁文件内容应稳定。篡改包内容必须使校验失败。
- 对 Vivado 会写回的工程文件，仅允许清单声明的元数据变化。其他输入变化应使阶段失败。
- 定向发布只运行选择的构建阶段。前置仿真或 IP Catalog 证据不完整时不得绕过依赖。
- 新增或修改串口阈值后检查阶段指纹，确保旧结果没有被当成新条件下的验收。
