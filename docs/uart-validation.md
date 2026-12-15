# UART validation

**English** · [简体中文](uart-validation.zh-CN.md)

Install the uart extra and configure port and baud locally. Add this step to an existing `amd.uart.commands` measure stage. Expect MEASURE_START, a separate result line and a prompt.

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

`MEASURE_RESULT throughput=101.5 error_rate=0.009 errors=0` passes. An error_rate of exactly 0.01 fails.

## Extraction and comparison

Each metric must match exactly once. The default matches a complete name=value field. Custom patterns require one capture named value, for example `pattern = 'rate: (?P<value>[0-9.]+) Hz'`. Use decimal integers or fractions. Empty values, units, exponents, NaN and Inf fail.

| Key | Rule |
|---|---|
| min, max | Inclusive |
| min_exclusive, max_exclusive | Exclusive |
| equals | Exact, used alone |

Duplicate bounds on one side, empty ranges, missing comparisons, duplicate names and unknown fields fail before opening the port. Responses use Decimal. TOML parses limits first, so prefer integer units for high precision.

## Response boundaries and polling

Combine regex `expect` and `reject` or literal `expect_text` and `reject_text` with metrics. Use `start_regex` and `result_regex` for a unique start followed by one result. Set `prompt_regex` and retain command echo checks. If asynchronous logs interrupt echoes, disable `require_command_echo` only for that step and use explicit markers.

```toml
[[validation.stages.measure.options.steps]]
send = "status"
delay_before = 1
timeout_seconds = 15
expect = ["state="]
poll_until = 'state=ready\b'
```

Poll only repeatable state queries. Allow normal intermediate responses in expect. Timeout fails the step. Never poll writes, resets or measurement triggers.

## Evidence

In `metrics.json`, steps record commands, result text, values, limits, verdicts and errors. Check stage results and serial logs for timeouts. Threshold changes invalidate prior acceptance. Text-only steps remain compatible. New fields require v1.2.0.
