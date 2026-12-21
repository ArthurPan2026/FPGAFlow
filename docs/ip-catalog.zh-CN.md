# 安装与集成 Vivado IP

[English](ip-catalog.md) · **简体中文**

## 目录收录范围

FPGAFlow 在 Git 中只记录维护者明确收录的适配信息，包括版本、来源、发布包名称和 SHA-256、VLNV、接口与参数。IP 源码、手册、测试记录和发布包由各独立 IP 工程及其发布渠道管理。保留的历史条目用于核对已锁定的依赖。

用户自研 IP 不收录。使用自定义清单安装、同步依赖或创建独立工程都不会将信息写入内置目录。私有清单和依赖锁由使用方自行管理。对工程问题的经验回填只提炼通用方法。

## 安装与锁定

[EmbeddedAudioIP](https://github.com/ArthurPan2026/EmbeddedAudioIP) · [EmbeddedVideoIP](https://github.com/ArthurPan2026/EmbeddedVideoIP)

两个 IP 均可独立使用，移除其中一个参数即可单独安装。

也可以将[依赖声明示例](../examples/ip-catalog/fpga-ip.toml)放在工程根目录，运行 `fpga-flow ip sync`。版本和参数必须与现有锁一致。

```sh
fpga-flow ip list
fpga-flow ip info EmbeddedVideoIP
fpga-flow ip add EmbeddedAudioIP@0.3.0 EmbeddedVideoIP@2.1.0
fpga-flow ip validate
fpga-flow ip sync --offline
fpga-flow ip generate
```

在工程根目录提交 `fpga-flow.lock` 并忽略 `.fpga-flow-ip/`。首次运行需要网络或本地包，随后可从缓存离线恢复。默认版本使用 `ArthurPanFPGA`。从本地构建接入时，在新目录运行 `fpga-flow ip add EmbeddedAudioIP --manifest ../EmbeddedAudioIP/contracts/ip-manifest.toml --local /path/to/release --offline`。该目录应有配套硬件、驱动 ZIP 和 SHA256SUMS。自行核实本地来源。

## 参数与连接

单独安装视频 IP 时，在空目录执行以下命令。2.1.0 是 EmbeddedVideoIP 的版本。首次下载需要网络或可用的本地包。

```sh
fpga-flow ip add EmbeddedVideoIP@2.1.0 --set EmbeddedVideoIP.DIRECTION=0
fpga-flow ip validate
fpga-flow ip sync --offline
fpga-flow ip generate
```

| 单实例方向 | 视频接口 | PCM 接口 | 参考时钟 |
| --- | --- | --- | --- |
| TX · `DIRECTION=0` | 输入 `s_axis_video` | 输入 `s_axis_audio_pcm` | 50 MHz |
| RX · `DIRECTION=1` | 输出 `m_axis_video` | 输出 `m_axis_audio_pcm` | 200 MHz |

请按板卡明确选择音频参考时钟。目录默认采用 `CLOCK_SOURCE=0`，需要外部 12.288 MHz 时钟。Zybo Z7-20 示例使用 100 MHz 输入和两级 PLL，应在安装命令末尾加 `--set EmbeddedAudioIP.CLOCK_SOURCE=1`，或在依赖清单的音频参数中指定 `CLOCK_SOURCE = 1`。接线前核对锁文件与生成的 Tcl 中实际生效的参数。

使用 `--set EmbeddedAudioIP.RATE=48000` 覆盖参数。视频 TX（DIRECTION=0）的 SUPPORTED_VICS 默认值为 511，位 0 必选，采样率需与监视输出相同。接收端安装时加 `--set EmbeddedVideoIP.DIRECTION=1`。RX 采样率取决于输入，RX 与监视端都是信号源，各自独立引出。生成的 `.fpga-flow-ip/integrate.tcl` 在空白 Block Design 中执行，驱动清单为同目录下的 `drivers.json`。TX 联合模板连接 PCM 和时钟，板级引脚、复位、地址及视频源由接入工程提供。用 `examples/ip-catalog/check.tcl` 对生成脚本做 Vivado 批处理检查。

`ip outdated` 比较内置目录，`ip update` 要求接口身份一致，`ip rollback` 恢复上一次选择。每次更换后重新生成脚本。MCP 提供只读的 `ip_catalog` 和 `ip_validate`。已有工作区可用 `fpga-flow --workspace fpga-workspace.toml --reuse-installed plan` 预览，再以相同选项运行 `run`。只复用已安装且目录树、版本、哈希均匹配的依赖。
