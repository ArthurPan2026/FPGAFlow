# 2026-12-02 FPGAFlow 缓存与安装验证

## 问题与修改

Vivado 会规范化并写回 `.bd`、`.xci` 和 `.xpr`。FPGAFlow 现用 `mutable_inputs` 声明这些文件，只接受清单指定的元数据变化，并在阶段完成后按新内容保存指纹。其他输入变化仍使阶段失败。

缓存查找会检查最近 500 条成功运行记录，并逐项核对阶段指纹和产物 SHA-256。Vivado run 目录生成的 Tcl hook 不再计入设计输入；hook 模板和策略文件仍参与指纹。

相同 release 包再次导入时，导入器保留现有目录、依赖锁和文件身份。UART 命令回显解析去除启动 NUL 字节，并容许回显前的空格。QSPI provider 预检会先创建运行目录。

## 验证结果

环境为 Python 3.15.2、FPGAFlow 0.3.0。本轮代码提交为 `5533da8bc5ed74f5d6d7b4736c05783603c620a7`。全套 Python 测试运行 146 项通过，2 项 Windows 原生语义测试在 Linux 跳过。

wheel 已构建到 `build/package-delivery/fpga_flow-0.3.0-py3-none-any.whl`，SHA-256 为 `c86660d0760a72381a6ae754b01d5acef98989c569c7f7d035a5ebaade3854db`。隔离安装后，`fpga-flow --version` 和 `fpga-flow --help` 均正常，版本为 `0.3.0`。

FPGAFlow workspace run `20261202T031126Z-0b0a2c4a5d` 完成 canonical release、导入及消费工程构建。GBA hardware run `20261202T044916Z-6622ba2864` 和 platform run `20261202T044921Z-deaea03a63` 命中有效历史产物；app run `20261202T044926Z-4d70b91d95` 与 boot run `20261202T044952Z-6f572185cb` 重新构建。

QSPI doctor run `20261202T045722Z-7ba0360708` 识别到 Zybo `arm_dap` 目标。对应的 QSPI 写入由 GBA run `20261202T045748Z-fc7e10580f` 完成，日志显示 `blank_check` 开启且未启用读回验证。
