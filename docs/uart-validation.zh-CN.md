# UART 验收

[English](uart-validation.md) · **简体中文**

安装 UART 扩展并在本机配置串口和波特率。以下片段放在统一清单中已有的 `amd.uart.commands` 类型的 measure 阶段中。默认使用 `console` 协议。设备收到 measure 10 后应先输出 MEASURE_START，再输出独立结果行和提示符。

```toml
[[workflow.stages.measure.options.steps]]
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

expect、reject 使用正则，expect_text、reject_text 使用字面文本，可与 metrics 组合。指定 start_regex 和 result_regex 时，要求本次响应中存在唯一的开始标记及其后的唯一结果。控制台模式下配置与设备一致的 prompt_regex，保留命令回显检查。异步日志频繁时，建议在固件支持的情况下使用事务模式。

```toml
[[workflow.stages.measure.options.steps]]
send = "status"
delay_before = 1
timeout_seconds = 15
expect = ["state="]
poll_until = 'state=ready\b'
```

仅轮询可重复的状态查询。expect 要兼容等待中的正常响应。达到时限仍未满足条件则失败。不要轮询复位、写入或启动测量等有副作用的命令。

## 事务模式

确认固件支持协议后，在步骤列表前设置阶段选项 `protocol`。

```toml
[workflow.stages.measure.options]
protocol = "transaction-v1"
timeout_seconds = 3

[[workflow.stages.measure.options.steps]]
send = "status"
expect_text = ["state=ready"]
```

主机在同一串口上逐条发送 UTF-8 命令，以 CR 结尾。每次请求使用会话内唯一的 31 位正整数标识。设备按完整行响应，以 CRLF 结尾。下例展示握手、状态查询、异步事件和退出过程。

```text
@41 protocol info
@41 BEGIN
@41 DATA protocol=1
@41 END status=OK code=0
@42 status
@42 BEGIN
!EVENT module=storage type=connected
@42 DATA state=ready
@42 END status=OK code=0
@43 protocol exit
@43 BEGIN
@43 END status=OK code=0
```

步骤断言和指标只读取本次请求的 DATA 内容。异步事件、提示符、回显和其他事务的内容不能使检查通过。每次成功事务必须依次包含唯一的 BEGIN 和成功的 END。超时、错误状态、非零结果码或帧格式异常均导致验收失败。握手失败后停止会话，禁止自动退回控制台模式。可重复查询的每次轮询都使用新的标识并沿用原步骤的截止时间。结束时，提供器在阶段时限内尝试退出事务模式。

## 证据

检查运行目录中的 metrics.json。steps 包含命令、结果文本、指标值、限制、判定和错误信息。排查超时时同时查看阶段结果和串口日志。配置属于阶段输入，变更阈值后重新验证。事务模式的 `uart-tx.bin` 与 `uart-rx.bin` 分别保存发送和接收的原始字节。对外分享前检查是否含有私有信息。
