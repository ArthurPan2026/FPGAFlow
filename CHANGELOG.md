# 更新日志

## 1.1.0

- Zynq JTAG 部署统一采用 XSDB，移除旧版 XSCT 回退路径。
- 在 JTAG 分发流程中复用完整的 SHA-256 校验依赖快照，并在 XSDB 启动前复核选定的 bitstream、PS 初始化脚本与 ELF 哈希。
- 对仅声明 XSCT 的旧版 JTAG 阶段在工具探测前给出迁移报错。
- Vitis Python API 工程管理保持在项目自有的 `vitis -s` 脚本中执行。
- 新增完整的 Zynq7000（RTL/HLS + PS）示例，涵盖 Vitis 平台创建与 CMake/Ninja 增量应用构建。
- Flow 配置文件 Schema 保持向后兼容。
