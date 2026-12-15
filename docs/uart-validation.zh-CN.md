# UART 验收

[English](uart-validation.md) · **简体中文**

安装 uart 扩展并在本机配置串口和波特率。项目的 `amd.uart.commands` 阶段以步骤为单位发送命令。以下片段放在已有 measure 阶段中，设备收到 measure 10 后应先输出 MEASURE_START，再输出独立结果行和提示符。

```toml
[[validation.stages.measure.options.steps]]
send = "measure 10"
timeout_seconds = 20
start_regex = '^MEASURE_START\b'
result_regex = '^MEASURE_RESULT [^\r\n]+\r?$'
metrics = [
  { name = "throughput", min = 100 },
  { name = "error_rate", max_exclusive = 0.01 },
  { name = "errors", equals = 0 },
]
```

例如 `MEASURE_RESULT throughput=101.5 error_rate=0.009 errors=0` 通过。error_rate 等于 0.01 时失败。

## 提取与比较

默认提取完整的 name=value 字段。自定义 pattern 只能有一个捕获组，必须命名为 value，例如 `pattern = 'rate: (?P<value>[0-9.]+) Hz'`。每项只允许匹配一次。使用十进制整数或小数，不接受指数、NaN、Inf、单位后缀及空值。多个指标必须全部成立。

| 条件 | 含义 |
|---|---|
| min、max | 包含边界 |
| min_exclusive、max_exclusive | 排除边界 |
| equals | 精确相等，单独使用 |

同侧上下限不能重复指定。空范围、缺少比较条件、重复名称及非法字段在打开串口前报错。响应按 Decimal 比较，配置阈值先由 TOML 解析。需要极高精度时建议使用整数计量单位。

## 响应与等待

expect、reject 使用正则，expect_text、reject_text 使用字面文本，可与 metrics 组合。指定 start_regex 和 result_regex 时，要求本次响应中存在唯一的开始标记及其后的唯一结果。配置与设备一致的 prompt_regex，保留命令回显检查。回显易被异步日志打断时，可为该步关闭 require_command_echo，并使用明确的开始和结果标记。

```toml
[[validation.stages.measure.options.steps]]
send = "status"
delay_before = 1
timeout_seconds = 15
expect = ["state="]
poll_until = 'state=ready\b'
```

仅轮询可重复的状态查询。expect 要兼容等待中的正常响应。达到时限仍未满足条件则失败。不要轮询复位、写入或启动测量等有副作用的命令。

## 证据

检查运行目录中的 metrics.json。steps 包含命令、结果文本、指标值、限制、判定和错误信息。排查超时时同时查看阶段结果和串口日志。配置属于阶段输入，变更阈值后重新验证。原有纯文本步骤可继续使用，新增字段要求 FPGAFlow v1.2.0。
