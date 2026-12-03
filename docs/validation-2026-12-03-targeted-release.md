# 2026-12-03 FPGAFlow 0.3.1 定向发布阶段验证

## 实现

新增 `fpga-flow release --stage <stage>`，用于单独刷新项目配置中某个 `kind=build` 发布阶段。执行前检查该阶段依赖的仿真、IP catalog 或其他构建缓存；只执行被选择的发布阶段。未指定 `--stage` 时，`release` 保持完整发布流程。

workspace 的 release 节点可写 `stage = "release"`，并由 DAG 调用相同的单阶段路径。当前跨项目方案以此刷新 `source_commit` 并重新生成 ZIP，同时复用已经校验的 XSim 与 package/catalog 产物。

## 验证

- FPGAFlow 单元测试：152 项通过，2 项 Windows 原生语义测试在 Linux 跳过。
- wheel：`build/package-delivery/fpga_flow-0.3.1-py3-none-any.whl`，SHA-256 `b96f774ddc4a765403c50b354481da8799cded17814527ae5f91acc7ac34f2a6`。
- wheel 安装到独立虚拟环境后，`fpga-flow --version` 返回 `0.3.1`，`release --help` 显示 `--stage`。
- 工作站用户 CLI 更新后，`/home/pzy/.local/bin/fpga-flow --version` 返回 `0.3.1`。
- release selector、依赖缓存要求、非法阶段选择和 workspace 阶段转发均由测试覆盖。
