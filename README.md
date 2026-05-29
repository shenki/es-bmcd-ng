## P550 host-side BMC daemon

This is an alternative implementation of the P550's has a binary-only userspace
tool that communicates with the STM32 based BMC over a UART.

### QEMU MCU integration test 

A test harness allowing the daemon to be run against a QEMU model of the BMC
over a socket. The daemon in this mode connects to the socket instead of the
real UART.

### Shim test harness

A test harness that allows running the original BMC daemon on your laptop,
using `LD_PRELOAD` to mock the UART and other interfaces, and qemu-user to
allow the riscv64 binary to run.

This allows running the original daemon against the BMC QEMU model.
