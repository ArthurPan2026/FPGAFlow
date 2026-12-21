# Four FPGA engineering cases

[简体中文](cases.zh-CN.md) · [Home](../README.md)

[User guide](index.md) · [Validation scope](validation.md)

These cases distinguish new runs, archived measurements and deliberate negative controls. The summaries support arithmetic checks. Full designs, stimuli, vendor reports and board settings remain with their projects. Rerunning hardware experiments requires those inputs and tools.

## Case 1

### Three implementation slots for an LED controller

The goal was to reduce LUTs while preserving the interface and behavior. Archived plan `23665790148def504e2320d6` used seed 17 and required Icarus, Verilator and XSim. The known-bad control was rejected with no paired physical measurement. The two remaining comparisons shared Original, leaving one run each for Original, Compact and the two-file Factored design.

All three routed reports used Vivado 2025.2.1, an XC7Z020-CLG400-1 and a 10 ns `s_axi_aclk` period. Each design has one matched OOC observation. Each column starts at zero with its own scale. Bold values indicate the best result per metric.

![Factored leads on LUTs and setup slack. Compact leads on hold slack.](plots/led.svg)

| Design | LUTs | FFs | WNS (ns) | WHS (ns) |
| --- | ---: | ---: | ---: | ---: |
| Original | 264 | 160 | 2.767 | 0.128 |
| Compact | 253 | 160 | 3.222 | **0.160** |
| Factored | **223** | 160 | **3.988** | 0.145 |

All used zero BRAM and DSP with 4.500 ns pulse-width slack. Limits allowed at most 160 FFs, at least 2.767 ns WNS and 0.128 ns WHS, and nonnegative pulse-width slack. Both candidates qualified. Factored saved 41 LUTs, or 41 ÷ 264 ≈ 15.5%. Compact had 0.015 ns more hold margin than Factored. Neither dominated the other. The historical priority order of LUTs, WNS and WHS selected Factored.

**What if the requirement changes?** At a hypothetical WHS floor of 0.150 ns, only Compact’s recorded measurement clears it. Even the baseline misses the new threshold. This exercise changes the feasible set. Replan under the revised goal and preserve the original decision.

The [plot script](../scripts/plot_led.py) draws the published summary. Run the following check from the repository root to verify the SVG without invoking Vivado.

```sh
python scripts/plot_led.py --check
```

## Case 2

### Two raw differences in an audio stream

Over 4,096 cycles of `stream`, Icarus and Verilator differed on `head` twice. Icarus and XSim agreed. The contract samples `head` only while `valid` is asserted. Both differences occurred in inactive cycles, leaving zero functional mismatches.

Align stimuli and control signals before comparing data. A cycle with `valid=1` and `ready=0` is a stall. Check payload stability through the handshake when required. See the [simulation contract](simulation.md).

## Case 3

### Why check pixels after comparing frames?

A fresh `frames` comparison matched two frame records between Verilator and XSim. A separate archival replay covered 256 pixels in each of three video modes. For an 8-bit channel `v`, the case used `16 + (219 * v + 127) // 255` as its reference. All 768 samples matched.

Swapping two output channels at index 256 deliberately introduced an error. The checker reported transaction 256 as the first mismatch. These experiments cover frame observations and a specific pixel mapping. HDMI link behavior and compliance require separate tests.

## Case 4

### Passing setup and hold with failing pulse width

One archived 1080p60 scenario from a Zynq GBA project had +0.500 ns WNS and +0.227 ns WHS. Setup and hold checks passed. Clock pulses also have minimum widths. WPWS denotes worst pulse-width slack and TPWS aggregates negative pulse-width slack.

| Scenario | Failing endpoints | WPWS (ns) | TPWS (ns) |
| --- | ---: | ---: | ---: |
| 480p60 | 0 | +0.833 | 0.000 |
| 720p60 | 0 | +0.833 | 0.000 |
| 1080p30 | 0 | +0.833 | 0.000 |
| 1080p60 | 9 | −0.320 | −2.880 |
| Global | 8 | −0.320 | −2.562 |

Nine endpoints failed at 1080p60. Global and per-scenario reports count separately. Adding 8 and 9 would be misleading. Inspect the clock definitions and per-endpoint reports before assigning a cause. This review read archived records without rerouting or testing the current board.
