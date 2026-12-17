# AXI4-Stream packet counter

Product guide · Interface example · Revision 1.0.0

## Scope

The single-clock `packet_counter` sink counts accepted end-of-packet markers. It assumes a correctly framed stream and discards the payload. The count gives no indication of downstream delivery. This example defines expected behavior for design review. It includes no measured performance or device qualification.

![Packet counter input, backpressure path and count output](counter.svg)

The source drives the payload and packet boundary. The counter drives `TREADY` back to the source. Solid arrows carry the stream and count. Dashed arrows show control, clock and reset. All three blocks share `ACLK`. Only the counter connections to clock and reset are shown.

## Interface

Directions are relative to the counter. Sample each signal on the rising edge of `ACLK`.

| Port | Direction | Width (bits) | Function |
|---|---|---:|---|
| `ACLK` | IN | 1 | Interface clock |
| `ARESETn` | IN | 1 | Active-low synchronous reset |
| `enable` | IN | 1 | Value loaded into the ready register |
| `TVALID` | IN | 1 | The source presents a valid beat |
| `TREADY` | OUT | 1 | The counter can accept a beat |
| `TDATA` | IN | 32 | Payload discarded after transfer |
| `TLAST` | IN | 1 | Final beat of the packet |
| `packet_count` | OUT | 32 | Unsigned count of accepted packets |

## Start and stop reception

1. Supply a running clock. Hold `ARESETn` and `enable` low for at least one rising edge. Reset clears both outputs and takes priority over transfer.
2. Drive `ARESETn` and `enable` high before a rising edge. The counter asserts `TREADY` after that edge. The first possible transfer occurs at the next rising edge.
3. To pause reception, drive `enable` low. The counter can still accept a beat at the edge that samples the change if `TREADY` and `TVALID` are high. Pausing preserves the count.

## Packet accounting

With reset inactive, the counter increments once at each rising edge where `TVALID`, `TREADY` and `TLAST` are all high. The result is visible after the edge. The next increment after `0xFFFFFFFF` wraps to `0x00000000`.

![Acceptance of the final beat after two stalled cycles](backpressure.svg)

The timing diagram illustrates sampled values. Transitions between samples carry no propagation delay guarantee. Reset is inactive throughout.

| Rising edge | Beat | TVALID | TREADY | TLAST | Count after edge |
|---|---|---:|---:|---:|---:|
| 1 | A | 1 | 0 | 1 | 0 |
| 2 | A | 1 | 0 | 1 | 0 |
| 3 | A | 1 | 1 | 1 | 1 |
| 4 | B | 1 | 1 | 0 | 1 |

## Integration check

Replay the four samples above. Expect two transfers and one completed packet. If the count increases before edge 3, check that the increment condition includes `TREADY`. If the count stays at zero, capture all three handshake and boundary signals at the counter input on the same edge.

For the wraparound check, initialize the count to `0xFFFFFFFF` in a simulation fixture and transfer one final beat. Expect zero. The hardware interface has no preload port. Neither scenario represents a recorded test result.
