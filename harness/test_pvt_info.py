#!/usr/bin/env python3
"""
QEMU MCU integration test: verify pvt_info (temp-g) frame exchange.

Starts QEMU MCU, launches a BMC daemon binary (es-bmcd-ng or original
es-bmcd via qemu-user) against the MCU's UART4 via socat PTY bridge,
sends `temp-g` on the MCU console, and validates the MCU printed the
expected sensor values from the synthetic hwmon tree.

Works on macOS (es-bmcd-ng with --pty) and Linux (either binary).

Usage:
    # Test es-bmcd-ng (default)
    python3 harness/test_pvt_info.py

    # Test original es-bmcd via qemu-user (Linux only)
    python3 harness/test_pvt_info.py \
        --binary es-bmcd/es-bmcd-1.0/usr/bin/es-bmcd \
        --qemu-user qemu-riscv64 --sysroot /usr/riscv64-linux-gnu
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time


# ── Synthetic hwmon values ────────────────────────────────────
# These are the values es-bmcd / es-bmcd-ng will return to the MCU.
# The MCU firmware converts them and prints to console.

HWMON_SENSORS = [
    {
        "dir": "hwmon0",
        "label": "CPU Core Temperature",
        "files": {"temp1_input": "45000"},   # 45.0 C
    },
    {
        "dir": "hwmon1",
        "label": "npu_vdd",
        "files": {"temp1_input": "52000"},   # 52.0 C
    },
    {
        "dir": "hwmon2",
        "label": "FAN",
        "files": {"fan1_input": "3200"},     # 3200 RPM
    },
    {
        "dir": "hwmon3",
        "label": "sys_power",
        "files": {
            "power1_input": "25000000",
            "curr1_input": "2083333",
            "in1_input": "12000",
        },
    },
]

# Expected MCU console output after "temp" with above values:
#   cpu_temp(Celsius):45.0  npu_temp(Celsius):52.0  fan_speed(rpm):3200
# The firmware command is "temp" (not "temp-g" as the spec says).
EXPECTED_CPU_TEMP = 45.0
EXPECTED_NPU_TEMP = 52.0
EXPECTED_FAN_RPM = 3200


# ── QMP helper ────────────────────────────────────────────────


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


def wait_for_qmp(sock_path, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return QMP(sock_path)
        except (FileNotFoundError, ConnectionRefusedError, OSError):
            time.sleep(0.2)
    raise TimeoutError(f"QMP socket {sock_path} not available within {timeout}s")


# ── Helpers ───────────────────────────────────────────────────


def find_project_root():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(here))


def resolve_path(path, project_root):
    if os.path.isabs(path):
        return path
    return os.path.join(project_root, path)


def create_hwmon_tree(base_dir):
    """Create synthetic hwmon sysfs tree with label files."""
    for sensor in HWMON_SENSORS:
        d = os.path.join(base_dir, sensor["dir"])
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "label"), "w") as f:
            f.write(sensor["label"] + "\n")
        for fname, content in sensor["files"].items():
            with open(os.path.join(d, fname), "w") as f:
                f.write(content + "\n")


def read_console_nonblocking(fd, timeout=10.0):
    """Read all available data from a non-blocking fd until timeout."""
    buf = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            chunk = os.read(fd, 4096)
            if chunk:
                buf += chunk
            else:
                break
        except BlockingIOError:
            time.sleep(0.2)
    return buf.decode(errors="replace")


def parse_temp_output(text):
    """Parse MCU console output for temp-g response.

    Expected format:
        cpu_temp(Celsius):45.0  npu_temp(Celsius):52.0  fan_speed(rpm):3200
    """
    cpu = re.search(r"cpu_temp\(Celsius\):\s*([\d.]+)", text)
    npu = re.search(r"npu_temp\(Celsius\):\s*([\d.]+)", text)
    fan = re.search(r"fan_speed\(rpm\):\s*(\d+)", text)
    return {
        "cpu_temp": float(cpu.group(1)) if cpu else None,
        "npu_temp": float(npu.group(1)) if npu else None,
        "fan_rpm": int(fan.group(1)) if fan else None,
    }


# ── Main test ─────────────────────────────────────────────────


def run_test(args):
    project_root = find_project_root()

    qemu_path = resolve_path(args.qemu, project_root)
    firmware_path = resolve_path(args.firmware, project_root)
    binary_path = resolve_path(args.binary, project_root)

    # Try -unsigned variant for QEMU
    if not os.path.exists(qemu_path):
        alt = qemu_path + "-unsigned"
        if os.path.exists(alt):
            qemu_path = alt

    # Prerequisite checks
    for label, path in [("QEMU", qemu_path), ("Firmware", firmware_path),
                        ("Binary", binary_path)]:
        if not os.path.exists(path):
            print(f"SKIP: {label} not found at {path}", file=sys.stderr)
            sys.exit(77)

    # Detect if binary is cross-arch and needs qemu-user
    use_qemu_user = False
    if args.qemu_user:
        use_qemu_user = True
    else:
        # Auto-detect: check if binary is RISC-V
        try:
            file_output = subprocess.check_output(
                ["file", binary_path], text=True)
            if "RISC-V" in file_output:
                print("SKIP: RISC-V binary requires --qemu-user on this platform",
                      file=sys.stderr)
                sys.exit(77)
        except subprocess.CalledProcessError:
            pass

    # Detect if binary is es-bmcd-ng (supports --pty) or original es-bmcd
    is_es_bmcd_ng = "es-bmcd-ng" in os.path.basename(binary_path) or args.pty

    tmpdir = tempfile.mkdtemp(prefix="pvt-info-test-")
    qmp_sock = os.path.join(tmpdir, "qmp.sock")
    uart_sock = os.path.join(tmpdir, "uart4.sock")
    console_in = os.path.join(tmpdir, "console.in")
    console_out = os.path.join(tmpdir, "console.out")
    pty_link = os.path.join(tmpdir, "uart-pty")
    hwmon_dir = os.path.join(tmpdir, "hwmon")

    procs = []

    try:
        # Create console FIFOs and hwmon tree
        os.mkfifo(console_in)
        os.mkfifo(console_out)
        create_hwmon_tree(hwmon_dir)

        # Start QEMU MCU
        qemu_cmd = [
            qemu_path, "-M", "p550-mcu",
            "-kernel", firmware_path,
            "-nographic",
            "-serial", f"mon:pipe:{os.path.join(tmpdir, 'console')}",
            "-serial", f"unix:{uart_sock},server=on,wait=off",
            "-qmp", f"unix:{qmp_sock},server=on,wait=off",
            "-monitor", "none",
        ]
        print("Starting QEMU MCU...")
        qemu_proc = subprocess.Popen(
            qemu_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.append(("qemu", qemu_proc))

        # Open console pipe (out first to unblock QEMU)
        console_r = os.open(console_out, os.O_RDONLY | os.O_NONBLOCK)
        console_w = os.open(console_in, os.O_WRONLY)

        # QMP: connect, set PGOOD (PE5)
        print("QMP connected, setting PGOOD...")
        qmp = wait_for_qmp(qmp_sock)
        current = qmp.qom_get("/machine/soc/gpio[e]", "pin-state-in") or 0
        qmp.qom_set("/machine/soc/gpio[e]", "pin-state-in", current | 0x20)
        qmp.close()

        # Power-on sequence
        time.sleep(0.5)
        os.write(console_w, b"sompower-s 1\r")
        print("Power-on sequence sent")
        time.sleep(1)

        # Determine device path for the daemon.
        # es-bmcd-ng with --pty can connect directly to the unix socket
        # (auto-detected). For other binaries, use socat to create a PTY.
        need_socat = use_qemu_user or not is_es_bmcd_ng
        device_path = uart_sock

        if need_socat:
            if not shutil.which("socat"):
                print("SKIP: socat required for this binary but not found",
                      file=sys.stderr)
                sys.exit(77)

            print("Starting socat PTY bridge...")
            socat_proc = subprocess.Popen(
                ["socat",
                 f"UNIX-CONNECT:{uart_sock}",
                 f"PTY,link={pty_link},raw,echo=0"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            procs.append(("socat", socat_proc))

            deadline = time.monotonic() + 5
            while not os.path.exists(pty_link):
                if time.monotonic() > deadline:
                    print("FAIL: socat PTY link did not appear", file=sys.stderr)
                    sys.exit(1)
                if socat_proc.poll() is not None:
                    err = socat_proc.stderr.read().decode(errors="replace")
                    print(f"FAIL: socat exited early: {err}", file=sys.stderr)
                    sys.exit(1)
                time.sleep(0.1)

            device_path = os.path.realpath(pty_link)
            print(f"PTY ready: {device_path}")

        # Build binary command
        bmcd_cmd = []
        bmcd_env = os.environ.copy()

        if use_qemu_user:
            bmcd_cmd.append(args.qemu_user)
            if args.sysroot:
                bmcd_cmd.extend(["-L", args.sysroot])
            bmcd_cmd.append(binary_path)
            bmcd_cmd.extend(["-d", device_path])
        else:
            bmcd_cmd.append(binary_path)
            if is_es_bmcd_ng:
                bmcd_cmd.extend([
                    "--device", device_path,
                    "--hwmon-path", hwmon_dir,
                    "--pty",
                ])
                bmcd_env["RUST_LOG"] = "es_bmcd_ng=info"
            else:
                bmcd_cmd.extend(["-d", device_path])

        binary_label = os.path.basename(binary_path)
        print(f"Starting {binary_label}...")
        bmcd_proc = subprocess.Popen(
            bmcd_cmd,
            env=bmcd_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        procs.append((binary_label, bmcd_proc))

        # Set stdout/stderr non-blocking for monitoring
        for stream in [bmcd_proc.stdout, bmcd_proc.stderr]:
            fl = fcntl.fcntl(stream.fileno(), fcntl.F_GETFL)
            fcntl.fcntl(stream.fileno(), fcntl.F_SETFL, fl | os.O_NONBLOCK)

        # Wait for the daemon to start and the MCU to reach POWERON state.
        # The MCU power-on sequence (ATX_PS_ON → DC_PWR_ON → DC_PWR_GOOD →
        # POWERON) takes several seconds. We need POWERON before "temp" works.
        print("Waiting for daemon + MCU power-on...")
        boot_text = ""
        deadline = time.monotonic() + args.timeout
        poweron_seen = False
        while time.monotonic() < deadline:
            # Check the daemon is still alive
            if bmcd_proc.poll() is not None:
                out = bmcd_proc.stdout.read() or b""
                err = bmcd_proc.stderr.read() or b""
                print(f"FAIL: {binary_label} exited prematurely (rc={bmcd_proc.returncode})",
                      file=sys.stderr)
                for data in [out, err]:
                    if data:
                        print(f"  {data.decode(errors='replace').strip()}", file=sys.stderr)
                sys.exit(1)

            try:
                chunk = os.read(console_r, 4096)
                if chunk:
                    text = chunk.decode(errors="replace")
                    boot_text += text
                    if "POWERON" in text or "POWERON" in boot_text[-200:]:
                        poweron_seen = True
            except BlockingIOError:
                pass

            if poweron_seen:
                # Give the MCU a moment to stabilize after POWERON
                time.sleep(1)
                break
            time.sleep(0.3)

        if not poweron_seen:
            print("FAIL: MCU did not reach POWERON state", file=sys.stderr)
            if args.verbose:
                print(f"--- boot output ---\n{boot_text}\n--- end ---")
            sys.exit(1)
        print("  MCU reached POWERON state")

        # Wait for at least one keepalive cycle (~6s) to confirm the
        # UART4 link is working before sending temp. The MCU's pvt_info
        # request has a timeout, so we need the daemon to already be
        # actively handling frames.
        print("  Waiting for first keepalive cycle...")
        time.sleep(8)

        # Drain any boot/keepalive output
        try:
            os.read(console_r, 65536)
        except BlockingIOError:
            pass

        # Check daemon is still alive after keepalive
        if bmcd_proc.poll() is not None:
            out = bmcd_proc.stdout.read() or b""
            err = bmcd_proc.stderr.read() or b""
            print(f"FAIL: {binary_label} exited during keepalive wait (rc={bmcd_proc.returncode})",
                  file=sys.stderr)
            for data in [out, err]:
                if data:
                    print(f"  {data.decode(errors='replace').strip()}", file=sys.stderr)
            sys.exit(1)

        # ── Send temp command ─────────────────────────────────
        print("Sending 'temp' to MCU console...")
        os.write(console_w, b"temp\r")

        # Wait for MCU to send pvt_info request, daemon to reply, MCU to print
        # The MCU needs time to: receive command → send UART4 frame → wait for
        # reply → parse reply → print to console
        console_output = read_console_nonblocking(console_r, timeout=15)

        if args.verbose:
            print(f"--- MCU console output ---")
            print(console_output)
            print(f"--- end ---")

        # Also drain daemon output for verbose/debugging
        daemon_output = ""
        for stream in [bmcd_proc.stdout, bmcd_proc.stderr]:
            try:
                data = os.read(stream.fileno(), 65536)
                if data:
                    daemon_output += data.decode(errors="replace")
            except BlockingIOError:
                pass

        if args.verbose and daemon_output:
            print(f"--- daemon output ---")
            print(daemon_output.strip())
            print(f"--- end ---")

        # ── Validate results ──────────────────────────────────
        parsed = parse_temp_output(console_output)
        print(f"\nResults:")

        pass_count = 0
        fail_count = 0

        # Check cpu_temp
        if parsed["cpu_temp"] is not None:
            if abs(parsed["cpu_temp"] - EXPECTED_CPU_TEMP) < 0.1:
                print(f"  cpu_temp:  {parsed['cpu_temp']} C  (expected {EXPECTED_CPU_TEMP})  PASS")
                pass_count += 1
            else:
                print(f"  cpu_temp:  {parsed['cpu_temp']} C  (expected {EXPECTED_CPU_TEMP})  FAIL")
                fail_count += 1
        else:
            print(f"  cpu_temp:  not found in console output  FAIL")
            fail_count += 1

        # Check npu_temp
        if parsed["npu_temp"] is not None:
            if abs(parsed["npu_temp"] - EXPECTED_NPU_TEMP) < 0.1:
                print(f"  npu_temp:  {parsed['npu_temp']} C  (expected {EXPECTED_NPU_TEMP})  PASS")
                pass_count += 1
            else:
                print(f"  npu_temp:  {parsed['npu_temp']} C  (expected {EXPECTED_NPU_TEMP})  FAIL")
                fail_count += 1
        else:
            print(f"  npu_temp:  not found in console output  FAIL")
            fail_count += 1

        # Check fan_rpm
        if parsed["fan_rpm"] is not None:
            if parsed["fan_rpm"] == EXPECTED_FAN_RPM:
                print(f"  fan_rpm:   {parsed['fan_rpm']}    (expected {EXPECTED_FAN_RPM})  PASS")
                pass_count += 1
            else:
                print(f"  fan_rpm:   {parsed['fan_rpm']}    (expected {EXPECTED_FAN_RPM})  FAIL")
                fail_count += 1
        else:
            print(f"  fan_rpm:   not found in console output  FAIL")
            fail_count += 1

        # Clean shutdown
        print(f"\nShutting down {binary_label}...", end=" ")
        bmcd_proc.send_signal(signal.SIGTERM)
        try:
            rc = bmcd_proc.wait(timeout=5)
            print(f"exit {rc}")
        except subprocess.TimeoutExpired:
            bmcd_proc.kill()
            bmcd_proc.wait()
            print("killed (timeout)")

        os.close(console_w)
        os.close(console_r)

        # Final verdict
        if fail_count == 0 and pass_count == 3:
            print(f"\nPASS: all {pass_count} sensor values match")
            return True
        else:
            print(f"\nFAIL: {pass_count} passed, {fail_count} failed",
                  file=sys.stderr)
            if not parsed["cpu_temp"] and not parsed["npu_temp"] and not parsed["fan_rpm"]:
                print("  (MCU may not have received a valid reply — check daemon output with -v)",
                      file=sys.stderr)
            return False

    finally:
        for name, proc in reversed(procs):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

        shutil.rmtree(tmpdir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(
        description="Test pvt_info frame exchange via QEMU MCU + socat bridge",
    )
    parser.add_argument(
        "--qemu", default="qemu/build/qemu-system-arm",
        help="Path to QEMU ARM binary",
    )
    parser.add_argument(
        "--firmware",
        default="hifive-premier-p550-tools/mcu-firmware/STM32F407VET6_BMC.elf",
        help="Path to MCU firmware ELF",
    )
    parser.add_argument(
        "--binary", default="es-bmcd-ng/target/debug/es-bmcd-ng",
        help="Path to BMC daemon binary (es-bmcd-ng or original es-bmcd)",
    )
    parser.add_argument(
        "--pty", action="store_true",
        help="Force --pty flag (for es-bmcd-ng on macOS PTYs)",
    )
    parser.add_argument(
        "--qemu-user",
        help="Path to qemu-riscv64 (for running RISC-V binaries on non-RISC-V host)",
    )
    parser.add_argument(
        "--sysroot",
        help="Sysroot for qemu-user -L option",
    )
    parser.add_argument(
        "--timeout", type=float, default=30.0,
        help="Timeout for temp-g response (default: 30)",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Print MCU console and daemon output",
    )
    args = parser.parse_args()

    ok = run_test(args)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
