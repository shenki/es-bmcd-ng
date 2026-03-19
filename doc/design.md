# es-bmcd-ng

Rust reimplementation of `es-bmcd`, the BMC communication daemon for the
EIC7700X (HiFive Premier P550) SoC.

## Background

The HiFive Premier P550 has a dual-processor architecture: a quad-core
RISC-V SiFive P550 host SoC (Eswin EIC7700X) and an STM32F405 Cortex-M4
MCU acting as a Board Management Controller. The two communicate over a
dedicated UART link (SoC UART2 ↔ MCU UART4) using a fixed-size binary
protocol.

The original `es-bmcd` is a closed-source C daemon that runs on the SoC's
Linux userspace. It listens on `/dev/ttyS2` for requests from the MCU and
replies with sensor data, board info, or executes power management commands.
The MCU firmware sends a keepalive every ~6 seconds and expects a reply
within 5 seconds — if the SoC stops responding, the MCU can take corrective
action (power cycle).

This reimplementation was written from a complete reverse-engineered protocol
specification (see `es-bmcd-reimpl-plan.md` in the parent repo).

## Hardware context

```
 STM32F405 (BMC MCU)                    EIC7700X (RISC-V SoC)
 ┌─────────────────┐                    ┌─────────────────────┐
 │  FreeRTOS        │   UART 115200 8N1  │  Linux              │
 │  UART4 (PC10/11) │◄──────────────────►│  /dev/ttyS2 (UART2) │
 │                  │   267-byte frames  │  es-bmcd-ng         │
 │  USART3 (debug)  │                    │  /dev/ttyS0 (cons)  │
 └─────────────────┘                    └─────────────────────┘
```

- **UART**: 115200 baud, 8N1, no flow control, raw mode
- **Protocol**: Fixed 267-byte frames with header/tail magic, XOR checksum
- **Timing**: MCU sends keepalive every ~6s; expects any reply within 5s

## Protocol

### Frame format (267 bytes)

```
Offset   0-3:   Header magic   [0x55, 0xAA, 0x5A, 0xA5]
Offset   4-7:   xTaskToNotify  (FreeRTOS task handle — echo back unchanged)
Offset     8:   msg_type       0x01=REQUEST, 0x02=REPLY, 0x03=NOTIFY
Offset     9:   cmd_type       0x00-0x08
Offset    10:   cmd_result     0x00=success, 0x01=error (set in reply)
Offset    11:   data_len       Payload length (0-250)
Offset 12-261:  payload        250 bytes, zero-padded
Offset   262:   checksum       XOR of [8,9,11] + payload[0..data_len]
Offset 263-266: Tail magic     [0xBA, 0xBD, 0xBA, 0xBD]
```

Note: `cmd_result` (byte 10) is deliberately excluded from the checksum.

### Reply construction

1. Set `msg_type = 0x02` (REPLY)
2. Dispatch on `cmd_type` — handler writes response into payload
3. Set `cmd_result` to handler return (0=success, 1=error)
4. Leave header, xTaskToNotify, cmd_type, data_len, and tail unchanged
5. Recalculate checksum

On validation failure, still send a reply (with the corrupt fields echoed
back) so the MCU doesn't hang.

### Commands

| Code | Name | Direction | Payload | Behavior |
|------|------|-----------|---------|----------|
| 0x00 | Keepalive | MCU→SoC→MCU | none | Return success (original returned error, MCU ignores result) |
| 0x01 | PowerOff | MCU→SoC | none | Reply, then `poweroff` |
| 0x02 | RebootWarm | MCU→SoC | none | Reply, set `/sys/kernel/reboot/mode` to `warm`, then `reboot` |
| 0x03 | ReadBoardInfo | MCU→SoC→MCU | 33 bytes | Read 33 bytes from `/dev/mtd0` at offset 0xF80000 |
| 0x04 | ControlLed | MCU→SoC | — | Stub, returns error |
| 0x05 | PvtInfo | MCU→SoC→MCU | 12 bytes | CPU temp + NPU temp + fan RPM as 3× u32 LE |
| 0x06 | BoardStatus | MCU→SoC→MCU | none | No-op, returns success |
| 0x07 | PowerInfo | MCU→SoC→MCU | 12 bytes | Power + current + voltage from `sys_power` hwmon |
| 0x08 | RebootCold | MCU→SoC | none | Reply, set reboot mode `cold`, then `reboot` |

### hwmon sensor mapping

PvtInfo reads from three separate hwmon devices (matched by `label` file):

| Label | Sensor file | Value |
|-------|------------|-------|
| `CPU Core Temperature` | `temp1_input` | millidegrees C |
| `npu_vdd` | `temp1_input` | millidegrees C |
| `FAN` | `fan1_input` | RPM |

PowerInfo reads three files from a single hwmon device with label `sys_power`:

| Sensor file | Value |
|------------|-------|
| `power1_input` | microwatts |
| `curr1_input` | milliamps |
| `in1_input` | millivolts |

If a sensor is not found, 0xFFFFFFFF is returned.

## Architecture

### Differences from the original

| Aspect | Original (C) | es-bmcd-ng (Rust) |
|--------|-------------|-------------------|
| Threading | 2 pthreads + ring buffer | Single-threaded tokio async |
| Daemonization | fork()/setsid() | systemd Type=notify |
| Auto-restart | SIGCHLD re-fork | systemd Restart=on-failure |
| Watchdog | None | WatchdogSec=30, fed by keepalive processing |
| Logging | syslog | tracing (structured, env-filter) |
| Keepalive | Falls through to "unknown cmd", returns error | Returns success |
| Transport | Hardcoded UART fd | Transport trait (MCTP future-proofing) |
| Sensor access | Direct sysfs reads | HwmonReader trait (testable) |

### Source layout

```
src/
├── main.rs                  # CLI (clap), tokio runtime, signal handling, sd-notify
├── lib.rs                   # Public module re-exports
├── error.rs                 # TransportError (thiserror)
├── protocol/
│   ├── types.rs             # MsgType, CmdType, CmdResult enums with TryFrom<u8>
│   └── frame.rs             # Frame struct, parse/serialize/checksum
├── transport/
│   ├── mod.rs               # Transport trait (async recv/send/shutdown)
│   └── uart.rs              # UartTransport (tokio-serial)
├── commands/
│   ├── mod.rs               # CommandHandler trait, Dispatcher
│   ├── keepalive.rs
│   ├── power.rs             # PowerOff, RebootWarm, RebootCold
│   ├── board_info.rs        # Read 33 bytes from /dev/mtd0
│   ├── led.rs               # Stub, returns error
│   ├── pvt_info.rs          # CPU temp, NPU temp, fan RPM
│   ├── board_status.rs      # No-op success
│   └── power_info.rs        # Power/current/voltage from sys_power
└── hwmon/
    └── mod.rs               # HwmonReader trait + SysfsHwmonReader
```

### Transport trait

The `Transport` trait abstracts at the message level:

```rust
#[async_trait]
pub trait Transport: Send + Sync {
    async fn recv(&mut self) -> Result<Option<Vec<u8>>>;
    async fn send(&mut self, data: &[u8]) -> Result<()>;
    async fn shutdown(&mut self) -> Result<()>;
}
```

The current `UartTransport` handles 267-byte frame reads internally. A
future MCTP transport would handle packet assembly/reassembly internally.
Command handlers never see transport framing.

### Main loop

```
loop {
    select! {
        frame = transport.recv() => {
            parse → dispatch → into_reply → transport.send()
            feed systemd watchdog
        }
        _ = SIGTERM/SIGINT => break
    }
}
```

No ring buffer needed — the MCU sends at most one message per ~6 seconds.

## Usage

```
es-bmcd-ng [OPTIONS]

Options:
    --device <DEVICE>        UART device path [default: /dev/ttyS2]
    --baud <BAUD>            UART baud rate [default: 115200]
    --hwmon-path <PATH>      hwmon sysfs base path [default: /sys/class/hwmon]
```

Debug logging:

```
RUST_LOG=es_bmcd_ng=debug es-bmcd-ng
```

## Cross-compilation

Target: `riscv64gc-unknown-linux-gnu`

```
cargo build --target riscv64gc-unknown-linux-gnu --release
```

Requires `riscv64-unknown-linux-gnu-gcc` in PATH (configured in
`.cargo/config.toml`).

## Testing

```
cargo test
```

Unit tests cover frame parsing, checksum validation, error replies, and
hwmon sysfs reading (using tempdir-based fake sysfs trees).

For integration testing without hardware, use a PTY pair:

```
socat -d -d pty,raw,echo=0 pty,raw,echo=0
# Then run es-bmcd-ng against one PTY, send frames from the other
```

For QEMU integration testing, connect to the MCU model's UART2 and verify
keepalive, board info, and sensor commands work end-to-end.
