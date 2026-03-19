#!/usr/bin/env python3
"""
QEMU MCU integration test for es-bmcd-ng.

Starts the P550 MCU QEMU model, drives PGOOD + power-on via QMP and
console commands, then verifies the MCU firmware sends valid protocol
frames on UART4 (host link). Responds with replies and validates the
exchange.

Usage:
    python3 tests/qemu_mcu_integration.py [--qemu PATH] [--firmware PATH]

Requires: QEMU ARM build and MCU firmware ELF.
"""

import argparse
import fcntl
import json
import os
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time

FRAME_SIZE = 267
HEADER_MAGIC = bytes([0x55, 0xAA, 0x5A, 0xA5])
TAIL_MAGIC = bytes([0xBA, 0xBD, 0xBA, 0xBD])

MSG_REQUEST = 0x01
MSG_REPLY = 0x02

CMD_NAMES = {
    0x00: "Keepalive",
    0x01: "PowerOff",
    0x02: "RebootWarm",
    0x03: "ReadBoardInfo",
    0x04: "ControlLed",
    0x05: "PvtInfo",
    0x06: "BoardStatus",
    0x07: "PowerInfo",
    0x08: "RebootCold",
}


def compute_checksum(buf: bytearray) -> int:
    cksum = buf[8] ^ buf[9] ^ buf[11]
    data_len = buf[11]
    for i in range(min(data_len, 250)):
        cksum ^= buf[12 + i]
    return cksum & 0xFF


def validate_frame(data: bytes) -> dict:
    """Validate a 267-byte frame, return parsed fields."""
    if len(data) != FRAME_SIZE:
        raise ValueError(f"frame size {len(data)}, expected {FRAME_SIZE}")

    header = data[0:4]
    if header != HEADER_MAGIC:
        raise ValueError(f"bad header: {header.hex()}")

    tail = data[263:267]
    if tail != TAIL_MAGIC:
        raise ValueError(f"bad tail: {tail.hex()}")

    expected_cksum = compute_checksum(bytearray(data))
    if data[262] != expected_cksum:
        raise ValueError(
            f"checksum mismatch: got {data[262]:#04x}, expected {expected_cksum:#04x}"
        )

    return {
        "task_id": struct.unpack_from("<I", data, 4)[0],
        "msg_type": data[8],
        "cmd_type": data[9],
        "cmd_result": data[10],
        "data_len": data[11],
        "payload": data[12 : 12 + data[11]],
    }


def make_reply(request: bytes, cmd_result: int = 0, payload: bytes = b"") -> bytes:
    """Build a reply frame from a request."""
    buf = bytearray(request)
    buf[8] = MSG_REPLY
    buf[10] = cmd_result
    if payload:
        buf[12 : 12 + len(payload)] = payload
    buf[262] = compute_checksum(buf)
    return bytes(buf)


def read_frame(fd: int, timeout: float = 10.0) -> bytes:
    """Read exactly 267 bytes from a file descriptor with timeout."""
    buf = b""
    deadline = time.monotonic() + timeout
    while len(buf) < FRAME_SIZE:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                f"timeout reading frame (got {len(buf)}/{FRAME_SIZE} bytes)"
            )
        ready, _, _ = select.select([fd], [], [], min(remaining, 1.0))
        if ready:
            chunk = os.read(fd, FRAME_SIZE - len(buf))
            if not chunk:
                raise EOFError("PTY closed")
            buf += chunk
    return buf


# ── QMP helper ──────────────────────────────────────────────────


class QMP:
    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(3)
        self.sock.connect(path)
        self._recv()  # greeting
        self._cmd("qmp_capabilities")

    def _recv(self):
        chunks = []
        while True:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
            try:
                return json.loads(b"".join(chunks))
            except json.JSONDecodeError:
                continue
        return None

    def _cmd(self, execute, **arguments):
        msg = {"execute": execute}
        if arguments:
            msg["arguments"] = arguments
        self.sock.sendall(json.dumps(msg).encode() + b"\n")
        return self._recv()

    def qom_set(self, path, prop, value):
        return self._cmd("qom-set", path=path, property=prop, value=value)

    def qom_get(self, path, prop):
        resp = self._cmd("qom-get", path=path, property=prop)
        return resp.get("return") if resp else None

    def close(self):
        self.sock.close()


# ── Main test ───────────────────────────────────────────────────


def wait_for_qmp(sock_path: str, timeout: float = 10.0) -> QMP:
    """Wait for QMP socket to become available."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return QMP(sock_path)
        except (FileNotFoundError, ConnectionRefusedError, OSError):
            time.sleep(0.2)
    raise TimeoutError(f"QMP socket {sock_path} not available within {timeout}s")


def main():
    parser = argparse.ArgumentParser(description="QEMU MCU integration test")
    parser.add_argument(
        "--qemu",
        default="qemu/build/qemu-system-arm",
        help="Path to QEMU ARM binary",
    )
    parser.add_argument(
        "--firmware",
        default="hifive-premier-p550-tools/mcu-firmware/STM32F407VET6_BMC.elf",
        help="Path to MCU firmware ELF",
    )
    parser.add_argument(
        "--num-frames",
        type=int,
        default=5,
        help="Number of frames to exchange before passing",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="Overall test timeout in seconds",
    )
    args = parser.parse_args()

    # Resolve paths relative to p550-qemu/ (grandparent of tests/)
    project_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    qemu_path = os.path.join(project_root, args.qemu)
    firmware_path = os.path.join(project_root, args.firmware)

    if not os.path.exists(qemu_path):
        qemu_path_unsigned = qemu_path + "-unsigned"
        if os.path.exists(qemu_path_unsigned):
            qemu_path = qemu_path_unsigned
        else:
            print(f"SKIP: QEMU binary not found at {qemu_path}", file=sys.stderr)
            sys.exit(77)

    if not os.path.exists(firmware_path):
        print(f"SKIP: firmware not found at {firmware_path}", file=sys.stderr)
        sys.exit(77)

    print(f"QEMU: {qemu_path}")
    print(f"Firmware: {firmware_path}")

    # Create temp directory for sockets
    tmpdir = tempfile.mkdtemp(prefix="es-bmcd-test-")
    qmp_sock = os.path.join(tmpdir, "qmp.sock")
    uart_sock = os.path.join(tmpdir, "uart4.sock")

    # Start QEMU MCU model:
    #   serial0 = USART3 (debug console) → pipe (we send "sompower-s 1" here)
    #   serial1 = UART4 (host protocol link) → unix socket (we read frames here)
    #   QMP for GPIO control (PGOOD)
    qemu_cmd = [
        qemu_path,
        "-M",
        "p550-mcu",
        "-kernel",
        firmware_path,
        "-nographic",
        "-serial",
        "mon:pipe:" + os.path.join(tmpdir, "console"),
        "-serial",
        "unix:" + uart_sock + ",server=on,wait=off",
        "-qmp",
        "unix:" + qmp_sock + ",server=on,wait=off",
        "-monitor",
        "none",
    ]

    # Create the pipe FIFOs that QEMU expects
    console_in = os.path.join(tmpdir, "console.in")
    console_out = os.path.join(tmpdir, "console.out")
    os.mkfifo(console_in)
    os.mkfifo(console_out)

    print(f"Starting QEMU: {' '.join(qemu_cmd)}")
    proc = subprocess.Popen(
        qemu_cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    uart_fd = None
    uart_sock_fd = None
    console_w = None
    console_r = None
    try:
        # Open console pipe (must open out first to unblock QEMU)
        console_r = os.open(console_out, os.O_RDONLY | os.O_NONBLOCK)
        console_w = os.open(console_in, os.O_WRONLY)

        # Wait for QMP to become available and connect
        print("Waiting for QMP...")
        qmp = wait_for_qmp(qmp_sock)
        print("QMP connected")

        # Connect to UART4 unix socket
        print("Connecting to UART4 socket...")
        uart_sock_fd = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        uart_sock_fd.settimeout(5)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                uart_sock_fd.connect(uart_sock)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.2)
        else:
            raise TimeoutError("UART4 socket not available")
        uart_fd = uart_sock_fd.fileno()
        print("UART4 connected")

        # Drive PGOOD high (PE5 = bit 5 of GPIO port E)
        print("Setting PGOOD (PE5) HIGH...")
        current = qmp.qom_get("/machine/soc/gpio[e]", "pin-state-in") or 0
        qmp.qom_set("/machine/soc/gpio[e]", "pin-state-in", current | 0x20)

        # Send "sompower-s 1" to MCU console to complete power-on sequence
        time.sleep(0.5)
        print("Sending 'sompower-s 1' to MCU console...")
        os.write(console_w, b"sompower-s 1\r")

        # Allow firmware time to initialise and start sending frames
        time.sleep(1)

        qmp.close()

        test_start = time.monotonic()
        frames_received = 0
        cmd_types_seen = set()

        print(f"\nWaiting for MCU frames (target: {args.num_frames})...\n")

        while frames_received < args.num_frames:
            elapsed = time.monotonic() - test_start
            if elapsed > args.timeout:
                print(f"FAIL: timeout after {elapsed:.1f}s", file=sys.stderr)
                sys.exit(1)

            try:
                data = read_frame(uart_fd, timeout=15.0)
            except TimeoutError as e:
                print(f"FAIL: {e}", file=sys.stderr)
                sys.exit(1)
            except EOFError as e:
                print(f"FAIL: {e}", file=sys.stderr)
                sys.exit(1)

            try:
                parsed = validate_frame(data)
            except ValueError as e:
                print(f"FAIL: invalid frame: {e}", file=sys.stderr)
                print(f"  raw: {data.hex()}", file=sys.stderr)
                sys.exit(1)

            frames_received += 1
            cmd_name = CMD_NAMES.get(
                parsed["cmd_type"], f"0x{parsed['cmd_type']:02x}"
            )
            cmd_types_seen.add(parsed["cmd_type"])

            print(
                f"  [{frames_received}] {cmd_name}: "
                f"msg_type={parsed['msg_type']:#04x} "
                f"data_len={parsed['data_len']} "
                f"task_id={parsed['task_id']:#010x}"
            )

            # Send a reply
            if parsed["msg_type"] == MSG_REQUEST:
                reply = make_reply(data, cmd_result=0)
                uart_sock_fd.sendall(reply)

        elapsed = time.monotonic() - test_start
        print(
            f"\nPASS: received and replied to {frames_received} frames "
            f"in {elapsed:.1f}s"
        )
        print(
            f"  Command types seen: "
            f"{', '.join(CMD_NAMES.get(c, hex(c)) for c in sorted(cmd_types_seen))}"
        )

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if uart_sock_fd is not None:
            uart_sock_fd.close()
        if console_w is not None:
            os.close(console_w)
        if console_r is not None:
            os.close(console_r)
        # Clean up tmpdir
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()
