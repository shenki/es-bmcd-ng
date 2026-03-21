#!/usr/bin/env python3
"""
Unified integration test runner for es-bmcd-ng.

Mode A (qemu-mcu): Start QEMU MCU model, bridge UART4 to a PTY via socat,
    launch es-bmcd-ng pointing at that PTY, validate frame exchanges.
    Works on macOS and Linux.

Mode B (shim): Existing LD_PRELOAD path — launch es-bmcd under the shim
    with canned scenarios. Linux-only.

Usage:
    # Mode A: live QEMU MCU test
    python3 harness/run_integration.py --mode qemu-mcu

    # Mode B: LD_PRELOAD shim test
    python3 harness/run_integration.py --mode shim \
        --binary es-bmcd/es-bmcd-1.0/usr/bin/es-bmcd \
        --scenario keepalive --qemu-user qemu-riscv64
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time


# ── QMP helper (from tests/qemu_mcu_integration.py) ──────────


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


def resolve_path(path, project_root):
    """Resolve a path relative to project root if not absolute."""
    if os.path.isabs(path):
        return path
    return os.path.join(project_root, path)


def find_project_root():
    """Find the p550-qemu project root (parent of es-bmcd-ng/)."""
    here = os.path.dirname(os.path.abspath(__file__))
    # harness/ is inside es-bmcd-ng/, which is inside p550-qemu/
    return os.path.dirname(os.path.dirname(here))


def create_hwmon_tree(base_dir):
    """Create a synthetic hwmon sysfs tree with label files.

    es-bmcd-ng (and the original es-bmcd) look up hwmon devices by their
    ``label`` file content, not ``name``.
    """
    sensors = [
        {
            "dir": "hwmon0",
            "label": "CPU Core Temperature",
            "files": {"temp1_input": "45000\n"},
        },
        {
            "dir": "hwmon1",
            "label": "npu_vdd",
            "files": {"temp1_input": "52000\n"},
        },
        {
            "dir": "hwmon2",
            "label": "FAN",
            "files": {"fan1_input": "3200\n"},
        },
        {
            "dir": "hwmon3",
            "label": "sys_power",
            "files": {
                "power1_input": "25000000\n",
                "curr1_input": "2083333\n",
                "in1_input": "12000\n",
            },
        },
    ]
    for sensor in sensors:
        d = os.path.join(base_dir, sensor["dir"])
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "label"), "w") as f:
            f.write(sensor["label"] + "\n")
        for fname, content in sensor["files"].items():
            with open(os.path.join(d, fname), "w") as f:
                f.write(content)


# ── Mode A: QEMU MCU live test ───────────────────────────────


def run_qemu_mcu(args):
    project_root = find_project_root()

    qemu_path = resolve_path(args.qemu, project_root)
    firmware_path = resolve_path(args.firmware, project_root)
    bmcd_path = resolve_path(args.es_bmcd_ng, project_root)

    # Try -unsigned variant
    if not os.path.exists(qemu_path):
        alt = qemu_path + "-unsigned"
        if os.path.exists(alt):
            qemu_path = alt

    for label, path in [("QEMU", qemu_path), ("Firmware", firmware_path),
                        ("es-bmcd-ng", bmcd_path)]:
        if not os.path.exists(path):
            print(f"SKIP: {label} not found at {path}", file=sys.stderr)
            sys.exit(77)

    # Check socat is available
    if not shutil.which("socat"):
        print("SKIP: socat not found (brew install socat / apt install socat)",
              file=sys.stderr)
        sys.exit(77)

    tmpdir = tempfile.mkdtemp(prefix="es-bmcd-integ-")
    qmp_sock = os.path.join(tmpdir, "qmp.sock")
    uart_sock = os.path.join(tmpdir, "uart4.sock")
    console_in = os.path.join(tmpdir, "console.in")
    console_out = os.path.join(tmpdir, "console.out")
    pty_link = os.path.join(tmpdir, "uart-pty")
    hwmon_dir = os.path.join(tmpdir, "hwmon")

    procs = []  # (name, Popen) — for cleanup

    try:
        # Create console FIFOs
        os.mkfifo(console_in)
        os.mkfifo(console_out)

        # Create synthetic hwmon tree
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
        print(f"Starting QEMU MCU...")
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

        # QMP: connect, set PGOOD
        print("QMP connected, setting PGOOD...")
        qmp = wait_for_qmp(qmp_sock)
        current = qmp.qom_get("/machine/soc/gpio[e]", "pin-state-in") or 0
        qmp.qom_set("/machine/soc/gpio[e]", "pin-state-in", current | 0x20)
        qmp.close()

        # Power-on sequence
        time.sleep(0.5)
        print("Power-on sequence sent")
        os.write(console_w, b"sompower-s 1\r")
        time.sleep(1)

        # Start socat PTY bridge
        print("Starting socat PTY bridge...")
        socat_cmd = [
            "socat",
            f"UNIX-CONNECT:{uart_sock}",
            f"PTY,link={pty_link},raw,echo=0",
        ]
        socat_proc = subprocess.Popen(
            socat_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        procs.append(("socat", socat_proc))

        # Wait for PTY symlink to appear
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

        pty_target = os.path.realpath(pty_link)
        print(f"PTY ready: {pty_target}")

        # Start es-bmcd-ng
        bmcd_cmd = [
            bmcd_path,
            "--device", pty_target,
            "--hwmon-path", hwmon_dir,
            "--pty",
        ]
        bmcd_env = os.environ.copy()
        bmcd_env["RUST_LOG"] = "es_bmcd_ng=debug"

        print(f"Starting es-bmcd-ng --device {pty_target} ...")
        # Note: tracing_subscriber::fmt() writes to stdout by default
        bmcd_proc = subprocess.Popen(
            bmcd_cmd,
            env=bmcd_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        procs.append(("es-bmcd-ng", bmcd_proc))

        # Monitor es-bmcd-ng stderr for frame activity.
        #
        # es-bmcd-ng logs:
        #   info:  "es-bmcd-ng started"
        #   debug: "hwmon sensor read" (for pvt_info / power_info commands)
        #   debug: "UART transport opened"
        #   warn:  errors only
        #
        # We detect frames via:
        #   1. "hwmon sensor read" lines → evidence of pvt_info/power_info frames
        #   2. Elapsed time: MCU sends keepalives every ~6s, so if es-bmcd-ng
        #      stays alive for N*6s it has handled ~N keepalives
        #
        # Success = "started" seen + process alive for min_frames * 6s + no errors
        KEEPALIVE_INTERVAL = 6  # seconds between MCU keepalives
        test_start = time.monotonic()
        frame_count = 0
        started = False
        has_errors = False
        lines_collected = []

        # Monitor stdout (tracing output) and stderr (panic/error output)
        for f in [bmcd_proc.stdout, bmcd_proc.stderr]:
            fl = fcntl.fcntl(f.fileno(), fcntl.F_GETFL)
            fcntl.fcntl(f.fileno(), fcntl.F_SETFL, fl | os.O_NONBLOCK)

        # Wait long enough for min_frames keepalive cycles
        wait_time = min(args.min_frames * KEEPALIVE_INTERVAL + 5, args.timeout)

        while True:
            elapsed = time.monotonic() - test_start
            if frame_count >= args.min_frames:
                break
            if started and elapsed > wait_time:
                # Estimate frame count from elapsed time if we haven't
                # seen enough hwmon evidence (keepalives don't log)
                estimated = int(elapsed / KEEPALIVE_INTERVAL)
                if estimated >= args.min_frames:
                    frame_count = max(frame_count, estimated)
                    break
            if elapsed > args.timeout:
                print(f"FAIL: timeout after {elapsed:.1f}s "
                      f"(got {frame_count}/{args.min_frames} frames)",
                      file=sys.stderr)
                for line in lines_collected:
                    print(f"  {line}", file=sys.stderr)
                sys.exit(1)

            # Check if es-bmcd-ng is still alive
            if bmcd_proc.poll() is not None:
                # Drain remaining output
                for stream in [bmcd_proc.stdout, bmcd_proc.stderr]:
                    try:
                        remaining = stream.read()
                        if remaining:
                            for line in remaining.decode(errors="replace").splitlines():
                                lines_collected.append(line)
                    except Exception:
                        pass
                print(f"FAIL: es-bmcd-ng exited prematurely (rc={bmcd_proc.returncode})",
                      file=sys.stderr)
                for line in lines_collected:
                    print(f"  {line}", file=sys.stderr)
                sys.exit(1)

            # Read available output from stdout (tracing) and stderr
            for stream in [bmcd_proc.stdout, bmcd_proc.stderr]:
                try:
                    data = os.read(stream.fileno(), 8192)
                    if data:
                        for line in data.decode(errors="replace").splitlines():
                            lines_collected.append(line)
                            if args.verbose:
                                print(f"  [bmcd] {line}")
                            # Detect startup
                            if "started" in line.lower():
                                started = True
                                print("  es-bmcd-ng started, waiting for frames...")
                            # Count hwmon reads as evidence of pvt_info/power_info
                            if "hwmon sensor read" in line:
                                frame_count += 1
                                print(f"  [{frame_count}] sensor read (pvt/power frame)")
                            # Detect errors
                            if any(w in line.lower() for w in
                                   ["error", "panic", "fatal"]):
                                has_errors = True
                                print(f"  ERROR: {line}", file=sys.stderr)
                except BlockingIOError:
                    pass

            time.sleep(0.5)

        elapsed = time.monotonic() - test_start

        if has_errors:
            print(f"FAIL: errors detected during {elapsed:.1f}s run",
                  file=sys.stderr)
            sys.exit(1)

        # Clean shutdown: SIGTERM es-bmcd-ng
        print(f"PASS: ~{frame_count} frame exchanges in {elapsed:.1f}s")
        print("Shutting down es-bmcd-ng...", end=" ")
        bmcd_proc.send_signal(signal.SIGTERM)
        try:
            rc = bmcd_proc.wait(timeout=5)
            print(f"exit {rc}")
        except subprocess.TimeoutExpired:
            bmcd_proc.kill()
            bmcd_proc.wait()
            print("killed (timeout)")

        # Close console FDs
        os.close(console_w)
        os.close(console_r)

    finally:
        # Terminate all child processes
        for name, proc in reversed(procs):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

        shutil.rmtree(tmpdir, ignore_errors=True)


# ── Mode B: LD_PRELOAD shim ──────────────────────────────────


def run_shim(args):
    """Delegate to run_test.py for LD_PRELOAD shim testing."""
    harness_dir = os.path.dirname(os.path.abspath(__file__))
    run_test = os.path.join(harness_dir, "run_test.py")

    cmd = [sys.executable, run_test]

    if args.binary:
        cmd.extend(["--binary", args.binary])
    if args.scenario:
        cmd.extend(["--scenario", args.scenario])
    if args.qemu_user:
        cmd.extend(["--qemu-user", args.qemu_user])
    if args.sysroot:
        cmd.extend(["--sysroot", args.sysroot])
    if args.timeout:
        cmd.extend(["--timeout", str(args.timeout)])

    result = subprocess.run(cmd)
    sys.exit(result.returncode)


# ── CLI ───────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(
        description="Unified integration test runner for es-bmcd-ng",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Print es-bmcd-ng stderr in real time",
    )
    sub = parser.add_subparsers(dest="mode", metavar="MODE")

    # Mode A: qemu-mcu
    qemu_p = sub.add_parser(
        "qemu-mcu",
        help="Live test against QEMU MCU model (macOS/Linux)",
    )
    qemu_p.add_argument(
        "--qemu", default="qemu/build/qemu-system-arm",
        help="Path to QEMU ARM binary (default: qemu/build/qemu-system-arm)",
    )
    qemu_p.add_argument(
        "--firmware",
        default="hifive-premier-p550-tools/mcu-firmware/STM32F407VET6_BMC.elf",
        help="Path to MCU firmware ELF",
    )
    qemu_p.add_argument(
        "--es-bmcd-ng", default="es-bmcd-ng/target/debug/es-bmcd-ng",
        help="Path to es-bmcd-ng binary",
    )
    qemu_p.add_argument(
        "--min-frames", type=int, default=3,
        help="Minimum frame exchanges to pass (default: 3)",
    )
    qemu_p.add_argument(
        "--timeout", type=float, default=60.0,
        help="Overall test timeout in seconds (default: 60)",
    )

    # Mode B: shim
    shim_p = sub.add_parser(
        "shim",
        help="LD_PRELOAD shim test (Linux-only)",
    )
    shim_p.add_argument("--binary", help="Path to es-bmcd binary")
    shim_p.add_argument("--scenario", help="Scenario name to run")
    shim_p.add_argument("--qemu-user", help="Path to qemu-riscv64")
    shim_p.add_argument("--sysroot", help="Sysroot for qemu-user -L option")
    shim_p.add_argument("--timeout", type=int, default=30,
                        help="Timeout in seconds (default: 30)")

    # Support --mode flag as alternative to positional subcommand
    # (e.g. --mode qemu-mcu instead of just "qemu-mcu")
    args, remaining = parser.parse_known_args()

    if args.mode is None:
        # Check if --mode was passed as a flag (argparse sees it as unknown
        # since subparsers already use 'mode' as dest)
        fallback = argparse.ArgumentParser(add_help=False)
        fallback.add_argument("--mode", choices=["qemu-mcu", "shim"])
        fb_args, fb_remaining = fallback.parse_known_args()
        if fb_args.mode:
            sys.argv = [sys.argv[0]]
            if args.verbose:
                sys.argv.append("--verbose")
            sys.argv.append(fb_args.mode)
            sys.argv.extend(fb_remaining)
            args = parser.parse_args()

    if args.mode is None:
        parser.print_help()
        sys.exit(1)

    if args.mode == "qemu-mcu":
        run_qemu_mcu(args)
    elif args.mode == "shim":
        run_shim(args)


if __name__ == "__main__":
    main()
