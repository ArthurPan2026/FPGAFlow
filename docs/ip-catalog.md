# Install and integrate Vivado IP

**English** · [简体中文](ip-catalog.zh-CN.md)

## Catalog scope

FPGAFlow tracks only adapter metadata explicitly accepted by its maintainers in Git. Entries describe versions, source repositories, release filenames and SHA-256 digests, VLNVs, interfaces and parameters. Each IP project manages its own sources, manuals, test records and releases. Historical entries support verification of pinned dependencies.

User-developed IP stays outside this catalog. Creating a project, installing a custom manifest or syncing dependencies never registers an entry. Consumers manage private manifests and locks in their own repositories. Only general engineering methods belong in shared lessons.

## Install and pin

[EmbeddedAudioIP](https://github.com/ArthurPan2026/EmbeddedAudioIP) · [EmbeddedVideoIP](https://github.com/ArthurPan2026/EmbeddedVideoIP)

Omit either package for a standalone installation.

Alternatively, place the [dependency manifest](../examples/ip-catalog/fpga-ip.toml) in the project root and run `fpga-flow ip sync`. Existing locked versions and settings must agree.

```sh
fpga-flow ip list
fpga-flow ip info EmbeddedVideoIP
fpga-flow ip add EmbeddedAudioIP@0.3.0 EmbeddedVideoIP@2.1.0
fpga-flow ip validate
fpga-flow ip sync --offline
fpga-flow ip generate
```

Commit `fpga-flow.lock` and ignore `.fpga-flow-ip/`. Prime the cache online or from local archives before offline sync. Default releases use `ArthurPanFPGA`. To use a trusted local build in a fresh directory run `fpga-flow ip add EmbeddedAudioIP --manifest ../EmbeddedAudioIP/contracts/ip-manifest.toml --local /path/to/release --offline`. Provide paired ZIPs and SHA256SUMS.

## Parameters and connections

For video IP alone, run the following commands in an empty directory. Version 2.1.0 refers to EmbeddedVideoIP. The first install needs network access or available local packages.

```sh
fpga-flow ip add EmbeddedVideoIP@2.1.0 --set EmbeddedVideoIP.DIRECTION=0
fpga-flow ip validate
fpga-flow ip sync --offline
fpga-flow ip generate
```

| Instance direction | Video | PCM | Reference clock |
| --- | --- | --- | --- |
| TX · `DIRECTION=0` | Input `s_axis_video` | Input `s_axis_audio_pcm` | 50 MHz |
| RX · `DIRECTION=1` | Output `m_axis_video` | Output `m_axis_audio_pcm` | 200 MHz |

Choose the audio reference clock explicitly. The catalog defaults to `CLOCK_SOURCE=0` for an external 12.288 MHz reference. The Zybo Z7-20 example supplies 100 MHz to two PLLs. For that design append `--set EmbeddedAudioIP.CLOCK_SOURCE=1` to the add command or set `CLOCK_SOURCE = 1` in the audio parameters of the dependency manifest. Check the effective settings in the lock and the generated Tcl before wiring the design.

Override settings with `--set EmbeddedAudioIP.RATE=48000`. For video TX (DIRECTION=0), SUPPORTED_VICS defaults to 511 and must include bit 0. Match the monitor rate. For RX add `--set EmbeddedVideoIP.DIRECTION=1` to the install command. The incoming rate is measured. RX and monitor are independent sources and remain separate. Source `.fpga-flow-ip/integrate.tcl` in an empty block design and read the adjacent `drivers.json`. The joint TX template connects PCM and its clock. Supply board pins, reset, addresses and video externally. Run `examples/ip-catalog/check.tcl` in batch with the generated script and a fresh output directory.

Use `ip outdated` to compare catalog versions, `ip update` for compatible replacements and `ip rollback` to restore the prior selection. Regenerate after changes. MCP exposes read-only `ip_catalog` and `ip_validate`. Preview existing workspaces with `fpga-flow --workspace fpga-workspace.toml --reuse-installed plan` and use the same option with `run`. Reuse requires exact installed trees, versions and hashes.
