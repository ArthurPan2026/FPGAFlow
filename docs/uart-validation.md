# UART validation

**English** · [简体中文](uart-validation.zh-CN.md)

Install the UART extra and configure the port and baud rate locally. Add this step to an existing `amd.uart.commands` measure stage in a unified manifest. The default `console` protocol expects MEASURE_START, a separate result line and a prompt.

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

Combine regex `expect` and `reject` or literal `expect_text` and `reject_text` with metrics. Use `start_regex` and `result_regex` for a unique start followed by one result. In console mode, set `prompt_regex` and retain command echo checks. For devices with asynchronous output, use transaction framing when supported.

```toml
[[workflow.stages.measure.options.steps]]
send = "status"
delay_before = 1
timeout_seconds = 15
expect = ["state="]
poll_until = 'state=ready\b'
```

Poll only repeatable state queries. Allow normal intermediate responses in expect. Timeout fails the step. Never poll writes, resets or measurement triggers.

## Transaction framing

Set `protocol` in the stage options before declaring its steps. Use this mode only with matching firmware.

```toml
[workflow.stages.measure.options]
protocol = "transaction-v1"
timeout_seconds = 3

[[workflow.stages.measure.options.steps]]
send = "status"
expect_text = ["state=ready"]
```

The host sends one outstanding UTF-8 command per port, terminated by CR. Requests use distinct positive 31-bit IDs within the session. The device returns complete CRLF lines. The following exchange illustrates a handshake, one query, an asynchronous event and shutdown.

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

Only the matching DATA payloads enter the step assertions and metrics. Events, prompts, echoes and unrelated IDs cannot satisfy a check. A successful transaction requires one BEGIN and one successful END in order. Timeout, an error status, a nonzero code or invalid framing fails validation. Handshake failure stops the session without a console fallback. Each repeatable poll uses a fresh ID within the original step deadline. The provider attempts to exit transaction mode within the stage deadline.

## Evidence

In `metrics.json`, steps record commands, result text, values, limits, verdicts and errors. Check stage results and serial logs for timeouts. Threshold changes invalidate prior acceptance. Transaction runs preserve the transmitted and received bytes in `uart-tx.bin` and `uart-rx.bin`. Review these files for private data before sharing.
