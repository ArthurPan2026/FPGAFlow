# 更新日志

[English](CHANGELOG.md) · **简体中文**

## 1.5.0

内置目录由 FPGAFlow 项目维护。新建工程和 IP 交付包随附 FPGAFlow 相关材料的许可与署名文件。

[IP 开发指南](docs/ip-development.zh-CN.md) 涵盖 AXI4-Stream 与 AXI4-Lite 模板、前期契约检查、需求与测试映射、实测指标及本地交付核验。新 IP 默认在同级目录创建独立 Git 仓库并单独保存构建产物。安装包内置可安装到工程的智能体技能、跨项目通用工程经验、问题解决后的本机经验回填和 8 个合成回放模型。只读 MCP 工具支持查看审查结果、验收状态、交付计划及查询知识库。

## 1.4.1

FPGAFlow 内置目录更新至 EmbeddedVideoIP 2.1.0。生成的 Tcl 和驱动清单按方向区分视频与 PCM 接口。TX 只连接采样率匹配的音频监视流，RX 保留独立输出。DVI 配置先关闭音频。已移除旧视频目录项，请用新清单重新集成。

## 1.4.0

新增FPGAFlow 内置 IP 目录、硬件与驱动配套下载、SHA-256 校验、离线同步、版本锁与回退。使用 `fpga-flow ip generate` 生成 Vivado 集成脚本和驱动清单。音视频适配器会检查采样率并连接监听流。现有工作区可用 `--reuse-installed` 校验并复用已安装的正式包。

## 1.3.0

工作区现在可以从不同目录结构的发布包导入硬件 IP 和配套驱动。新增 `ip_metadata_path`、`ps_metadata_path` 和 `component_xml_path`，显式指定组件描述时会校验 XML 中的 VLNV。原有 EmbeddedVideoIP 布局继续适用，新增 EmbeddedAudioIP 双包导入验证。

## 1.2.0

FPGAFlow v1.2.0 增加 UART 数值验收能力。工程可以在项目清单中声明指标名称、提取规则和合格范围，并将实际测量值、比较条件及验收结果保存为结构化记录。

### 新增与改进

- 用 `metrics` 检查数值范围、开闭边界和精确相等。打开串口前检查配置，缺失、重复、格式错误及非有限数值均判定失败。
- 用 `start_regex` 和 `result_regex` 限定测量响应，避免将普通诊断行当成结果。运行目录中的 `metrics.json` 保存逐步判定。
- 用 `poll_until` 等待设备状态变化，用 `delay_before` 在发送前延时。仅对可安全重复执行的查询使用轮询。
- 阶段输入指纹包含验收配置。修改阈值后需重新验收。

### 安装与兼容性

使用 Python 3.15 或更高版本。下载附件并在同一目录执行以下命令。

```sh
sha256sum -c SHA256SUMS
python3.15 -m pip install 'fpga_flow-1.2.0-py3-none-any.whl[uart]'
fpga-flow --version
```

既有字符串和正则断言继续受支持。使用新增字段的工程需要升级至 v1.2.0。详见 [UART 验收指南](docs/uart-validation.zh-CN.md)。

## 1.1.0

- Zynq JTAG 部署统一采用 XSDB，移除旧版 XSCT 回退路径。
- 在 JTAG 分发流程中复用完整的 SHA-256 校验依赖快照，并在 XSDB 启动前复核选定的 bitstream、PS 初始化脚本与 ELF 哈希。
- 对仅声明 XSCT 的旧版 JTAG 阶段在工具探测前给出迁移报错。
- Vitis Python API 工程管理保持在项目自有的 `vitis -s` 脚本中执行。
- 新增完整的 Zynq7000（RTL/HLS + PS）示例，涵盖 Vitis 平台创建与 CMake/Ninja 增量应用构建。
- Flow 配置文件 Schema 保持向后兼容。

## 早期开发记录

- 0.3.1 引入定向发布，复核已有依赖后单独刷新指定构建阶段。支持用 mutable_inputs 约束 Vivado 对工程元数据的写回。
- 0.3.0 引入跨项目工作区、共享资源锁和带哈希校验的依赖导入。
