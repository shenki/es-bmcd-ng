#!/usr/bin/env python3
"""
Test runner for es-bmcd equivalence testing via LD_PRELOAD shim.

Usage:
    # Run a single scenario against one binary
    python3 run_test.py --binary path/to/es-bmcd --scenario keepalive

    # Run via qemu-user (for riscv64 binaries on x86 host)
    python3 run_test.py --binary es-bmcd --scenario keepalive \
        --qemu-user qemu-riscv64 --sysroot /usr/riscv64-linux-gnu

    # Compare two binaries across all scenarios
    python3 run_test.py --compare-binaries \
        --original path/to/es-bmcd --reimpl path/to/es-bmcd-ng \
        --qemu-user qemu-riscv64

    # List available scenarios
    python3 run_test.py --list-scenarios
"""
import argparse
import os
import struct
import subprocess
import sys
import tempfile

HARNESS_DIR = os.path.dirname(os.path.abspath(__file__))
SHIM_SO = os.path.join(HARNESS_DIR, "es_bmcd_shim.so")

# Protocol constants (must match es_bmcd_shim.h)
FRAME_SIZE = 267
OFF_MSG_TYPE = 8
OFF_CMD_TYPE = 9
OFF_CMD_RESULT = 10
OFF_DATA_LEN = 11
PAYLOAD_OFFSET = 12
CHECKSUM_OFFSET = 262
TAIL_OFFSET = 263

MSG_REPLY = 0x02
RESULT_SUCCESS = 0x00
RESULT_ERROR = 0x01

SCENARIOS = [
    "keepalive",
    "board_info",
    "pvt_info",
    "power_info",
    "multi_cmd",
    "corrupt_frame",
]

# Known divergences: (scenario, frame_idx) -> description
KNOWN_DIVERGENCES = {
    ("keepalive", 0): "Original returns error (cmd falls through), es-bmcd-ng returns success",
    ("multi_cmd", 0): "Keepalive frame: original returns error, es-bmcd-ng returns success",
}


def frame_checksum(buf: bytes) -> int:
    """XOR checksum matching the es-bmcd protocol."""
    cksum = buf[OFF_MSG_TYPE] ^ buf[OFF_CMD_TYPE] ^ buf[OFF_DATA_LEN]
    data_len = min(buf[OFF_DATA_LEN], 250)
    for i in range(data_len):
        cksum ^= buf[PAYLOAD_OFFSET + i]
    return cksum & 0xFF


def parse_output_frames(path: str) -> list[bytes]:
    """Read captured output frames from the shim's output file."""
    frames = []
    try:
        with open(path, "rb") as f:
            while True:
                data = f.read(FRAME_SIZE)
                if len(data) < FRAME_SIZE:
                    break
                frames.append(data)
    except FileNotFoundError:
        pass
    return frames


def describe_frame(frame: bytes, idx: int) -> str:
    """Human-readable description of a reply frame."""
    msg_type = frame[OFF_MSG_TYPE]
    cmd_type = frame[OFF_CMD_TYPE]
    result = frame[OFF_CMD_RESULT]
    data_len = frame[OFF_DATA_LEN]

    cmd_names = {
        0x00: "keepalive", 0x01: "poweroff", 0x02: "reboot_warm",
        0x03: "board_info", 0x04: "led", 0x05: "pvt_info",
        0x06: "board_status", 0x07: "power_info", 0x08: "reboot_cold",
    }
    cmd_name = cmd_names.get(cmd_type, f"0x{cmd_type:02x}")
    result_str = "OK" if result == RESULT_SUCCESS else "ERR"
    return f"frame[{idx}] cmd={cmd_name} result={result_str} len={data_len}"


def validate_frame(frame: bytes) -> tuple[bool, str]:
    """Validate a reply frame's structure."""
    if len(frame) != FRAME_SIZE:
        return False, f"wrong size: {len(frame)}"
    if frame[OFF_MSG_TYPE] != MSG_REPLY:
        return False, f"not a reply: msg_type=0x{frame[OFF_MSG_TYPE]:02x}"
    expected_cksum = frame_checksum(frame)
    actual_cksum = frame[CHECKSUM_OFFSET]
    if expected_cksum != actual_cksum:
        return False, f"bad checksum: expected 0x{expected_cksum:02x}, got 0x{actual_cksum:02x}"
    return True, "valid"


def hex_diff(a: bytes, b: bytes, label_a: str = "A", label_b: str = "B") -> str:
    """Show hex diff between two frames."""
    lines = []
    for i in range(0, max(len(a), len(b)), 16):
        chunk_a = a[i:i+16] if i < len(a) else b""
        chunk_b = b[i:i+16] if i < len(b) else b""
        if chunk_a != chunk_b:
            hex_a = " ".join(f"{x:02x}" for x in chunk_a)
            hex_b = " ".join(f"{x:02x}" for x in chunk_b)
            lines.append(f"  @0x{i:03x} {label_a}: {hex_a}")
            lines.append(f"  @0x{i:03x} {label_b}: {hex_b}")
            # Mark differing bytes
            marks = []
            for j in range(max(len(chunk_a), len(chunk_b))):
                ba = chunk_a[j] if j < len(chunk_a) else None
                bb = chunk_b[j] if j < len(chunk_b) else None
                marks.append("^^" if ba != bb else "  ")
            lines.append(f"         {'  ' * 0} {' '.join(marks)}")
    return "\n".join(lines)


def run_scenario(binary: str, scenario: str, qemu_user: str | None = None,
                 sysroot: str | None = None, timeout: int = 30) -> list[bytes]:
    """Run a binary under the shim with a given scenario, return output frames."""
    if not os.path.exists(SHIM_SO):
        print(f"ERROR: {SHIM_SO} not found. Run 'make' in {HARNESS_DIR} first.",
              file=sys.stderr)
        sys.exit(1)

    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as out_f:
        output_path = out_f.name
    with tempfile.NamedTemporaryFile(suffix=".log", delete=False) as log_f:
        log_path = log_f.name

    env = os.environ.copy()
    env["ES_BMCD_SHIM_SCENARIO"] = scenario
    env["ES_BMCD_SHIM_OUTPUT"] = output_path
    env["ES_BMCD_SHIM_LOG"] = log_path

    cmd = []
    if qemu_user:
        cmd.extend([qemu_user])
        if sysroot:
            cmd.extend(["-L", sysroot])
        cmd.extend(["-E", f"LD_PRELOAD={SHIM_SO}"])
        cmd.extend(["-E", f"ES_BMCD_SHIM_SCENARIO={scenario}"])
        cmd.extend(["-E", f"ES_BMCD_SHIM_OUTPUT={output_path}"])
        cmd.extend(["-E", f"ES_BMCD_SHIM_LOG={log_path}"])
        cmd.append(binary)
    else:
        env["LD_PRELOAD"] = SHIM_SO
        cmd.append(binary)

    try:
        result = subprocess.run(
            cmd, env=env, timeout=timeout,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except subprocess.TimeoutExpired:
        print(f"  TIMEOUT after {timeout}s", file=sys.stderr)
        # Still try to read output — shim destructor may have written frames
    except FileNotFoundError:
        print(f"  ERROR: binary not found: {binary}", file=sys.stderr)
        return []

    frames = parse_output_frames(output_path)

    # Clean up
    try:
        os.unlink(output_path)
    except OSError:
        pass

    # Print shim log on failure or verbose
    if not frames:
        print(f"  No output frames captured. Shim log:", file=sys.stderr)
        try:
            with open(log_path) as f:
                for line in f:
                    print(f"    {line.rstrip()}", file=sys.stderr)
        except FileNotFoundError:
            print("    (no log file)", file=sys.stderr)

    try:
        os.unlink(log_path)
    except OSError:
        pass

    return frames


def test_scenario(binary: str, scenario: str, binary_label: str = "binary",
                  qemu_user: str | None = None, sysroot: str | None = None) -> bool:
    """Run a scenario and validate output frames."""
    print(f"\n--- {scenario} [{binary_label}] ---")
    frames = run_scenario(binary, scenario, qemu_user, sysroot)

    if not frames:
        print(f"  FAIL: no output frames")
        return False

    all_pass = True
    for i, frame in enumerate(frames):
        valid, msg = validate_frame(frame)
        desc = describe_frame(frame, i)
        if valid:
            print(f"  {desc}: PASS ({msg})")
        else:
            print(f"  {desc}: FAIL ({msg})")
            all_pass = False

    return all_pass


def compare_binaries(original: str, reimpl: str,
                     qemu_user: str | None = None,
                     sysroot: str | None = None) -> bool:
    """Run all scenarios against both binaries and compare output."""
    print("=" * 60)
    print("Equivalence comparison")
    print(f"  Original: {original}")
    print(f"  Reimpl:   {reimpl}")
    print("=" * 60)

    all_equiv = True
    results = []

    for scenario in SCENARIOS:
        print(f"\n{'='*40}")
        print(f"Scenario: {scenario}")
        print(f"{'='*40}")

        frames_orig = run_scenario(original, scenario, qemu_user, sysroot)
        frames_reimpl = run_scenario(reimpl, scenario, qemu_user, sysroot)

        if len(frames_orig) != len(frames_reimpl):
            print(f"  MISMATCH: original produced {len(frames_orig)} frames, "
                  f"reimpl produced {len(frames_reimpl)} frames")
            results.append((scenario, "MISMATCH", "different frame count"))
            all_equiv = False
            continue

        if not frames_orig:
            print(f"  SKIP: no output from either binary")
            results.append((scenario, "SKIP", "no output"))
            continue

        scenario_pass = True
        for i in range(len(frames_orig)):
            if frames_orig[i] == frames_reimpl[i]:
                desc = describe_frame(frames_orig[i], i)
                print(f"  {desc}: MATCH")
            else:
                key = (scenario, i)
                if key in KNOWN_DIVERGENCES:
                    desc_orig = describe_frame(frames_orig[i], i)
                    desc_reimpl = describe_frame(frames_reimpl[i], i)
                    print(f"  frame[{i}]: KNOWN DIVERGENCE")
                    print(f"    Original: {desc_orig}")
                    print(f"    Reimpl:   {desc_reimpl}")
                    print(f"    Note: {KNOWN_DIVERGENCES[key]}")
                else:
                    print(f"  frame[{i}]: MISMATCH")
                    print(hex_diff(frames_orig[i], frames_reimpl[i],
                                   "orig", "reimpl"))
                    scenario_pass = False
                    all_equiv = False

        status = "PASS" if scenario_pass else "FAIL"
        results.append((scenario, status, ""))

    # Summary
    print(f"\n{'='*60}")
    print("Summary")
    print(f"{'='*60}")
    for scenario, status, note in results:
        extra = f" ({note})" if note else ""
        print(f"  {scenario:20s} {status}{extra}")

    return all_equiv


def main():
    parser = argparse.ArgumentParser(description="es-bmcd equivalence test runner")
    parser.add_argument("--binary", help="Path to es-bmcd binary")
    parser.add_argument("--scenario", help="Scenario name to run")
    parser.add_argument("--qemu-user", help="Path to qemu-riscv64 (for cross-testing)")
    parser.add_argument("--sysroot", help="Sysroot for qemu-user -L option")
    parser.add_argument("--timeout", type=int, default=30, help="Timeout in seconds")
    parser.add_argument("--list-scenarios", action="store_true",
                        help="List available scenarios")
    parser.add_argument("--compare-binaries", action="store_true",
                        help="Compare original and reimpl across all scenarios")
    parser.add_argument("--original", help="Original es-bmcd binary (for --compare-binaries)")
    parser.add_argument("--reimpl", help="es-bmcd-ng binary (for --compare-binaries)")
    args = parser.parse_args()

    if args.list_scenarios:
        print("Available scenarios:")
        for s in SCENARIOS:
            print(f"  {s}")
        return

    if args.compare_binaries:
        if not args.original or not args.reimpl:
            parser.error("--compare-binaries requires --original and --reimpl")
        ok = compare_binaries(args.original, args.reimpl,
                              args.qemu_user, args.sysroot)
        sys.exit(0 if ok else 1)

    if not args.binary:
        parser.error("--binary is required (or use --list-scenarios / --compare-binaries)")
    if not args.scenario:
        # Run all scenarios
        all_pass = True
        for scenario in SCENARIOS:
            if not test_scenario(args.binary, scenario, qemu_user=args.qemu_user,
                                 sysroot=args.sysroot):
                all_pass = False
        sys.exit(0 if all_pass else 1)
    else:
        ok = test_scenario(args.binary, args.scenario,
                           qemu_user=args.qemu_user, sysroot=args.sysroot)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
