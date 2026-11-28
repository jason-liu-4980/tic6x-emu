#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 kojimako.
"""C6xVm, c6xdis, ISA filtering, and C-JIT unit tests (no TI toolchain needed)."""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from tic6x import (  # noqa: E402
    A0,
    A1,
    A2,
    A4,
    A15,
    B3,
    CR_CSR,
    C6xIsa,
    C6xTrapError,
    C6xVm,
    StopReason,
)

# 32-byte fetch-packet-aligned TI C64x+ machine code assembled with `cl6x -mv64+`:
#   uint32_t vm_sum_loop(uint32_t n [A4]) -> sum(1..n) in A4
VM_SUM_LOOP = struct.pack(
    "<8I",
    0x00900FD8,  # MV.L1          A4, A1
    0x0200A358,  # MVK.L1         0, A4
    0x82048079,  # [A1] ADD.L1    A4, A1, A4  ||
    0x8087E1A0,  # [A1] SUB.S1    A1, 1, A1
    0x80000112,  # [A1] B.S2      sum_lp (PCE1 + 8)
    0x00008000,  # NOP            5
    0x008CA362,  # BNOP.S2        B3, 5
    0x00000000,  # NOP
)

#   uint32_t vm_mem_rmw(uint32_t *ptr [A4], uint32_t delta [B4]) -> new *ptr in A4
VM_MEM_RMW = struct.pack(
    "<8I",
    0x03100264,  # LDW.D1T1       *+A4[0], A6
    0x00006000,  # NOP            4
    0x0310D078,  # ADD.L1X        A6, B4, A6
    0x03100274,  # STW.D1T1       A6, *+A4[0]
    0x02180FD8,  # MV.L1          A6, A4
    0x008CA362,  # BNOP.S2        B3, 5
    0x00000000,  # NOP
    0x00000000,  # NOP
)

# Single-instruction probes for ISA decode checks
WORD_SHFL3 = (1 << 28) | (2 << 23) | (1 << 18) | (0 << 13) | (0x36 << 5) | 0x18  # SHFL3 .L1 A0, A1, A3:A2
WORD_ADDSP = 0x01040218  # ADDSP .L1 A0, A1, A2
WORD_MPYSP = 0x01040E00  # MPYSP .M1 A0, A1, A2
WORD_FADCR = 0x024803E2  # MVC   .S2 FADCR, B4
WORD_SHL2 = (1 << 28) | (15 << 23) | (0 << 18) | (4 << 13) | (0x03 << 6) | (0x8 << 2)  # SHL2 .S1 A0, 4, A15
WORD_MFENCE = 0x10008000
WORD_NOP5 = 0x00008000
WORD_BNOP_B3_5 = 0x008CA362


class Suite:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    def check(self, cond: bool, name: str, detail: str = "") -> None:
        if cond:
            self.passed += 1
        else:
            self.failed += 1
            print(f"  FAIL [{name}] {detail}")

    def check_eq(self, got: object, want: object, name: str) -> None:
        if got == want:
            self.passed += 1
        else:
            self.check(False, name, f"got={got!r} want={want!r}")


def test_profiles_and_isa(s: Suite) -> None:
    expected = [
        ("c66x", C6xIsa.C66X, 0x15),
        ("awr2944", C6xIsa.C66X, 0x15),
        ("c674x", C6xIsa.C674X, 0x14),
        ("awr1843", C6xIsa.C674X, 0x14),
        ("c6748", C6xIsa.C674X, 0x14),
        ("c64x+", C6xIsa.C64XP, 0x10),
        ("c6455", C6xIsa.C64XP, 0x10),
    ]
    for prof, want_isa, want_id in expected:
        with C6xVm(profile=prof) as vm:
            s.check_eq(vm.get_isa(), want_isa, f"profile_{prof}_isa")
            s.check_eq(vm.get_creg(CR_CSR) >> 24, want_id, f"profile_{prof}_csr_id")
            vm.load_raw(0x00800000, VM_SUM_LOOP)
            res = vm.call(0x00800000, [100])
            s.check_eq(res.as_u32(), 5050, f"profile_{prof}_sum100")
    print("  [SoC profiles & CSR.CPU_ID]  7 profiles (C66x/C674x/C64x+) verified")


def test_hooks_watch_trace_mmio_snapshot(s: Suite) -> None:
    mmio_regs = {0x50000000: 0x00001000}
    bus_events: List[Tuple[str, int, int, int]] = []

    def on_read(addr: int, size: int) -> int:
        val = mmio_regs.get(addr, 0)
        bus_events.append(("R", addr, val, size))
        return val

    def on_write(addr: int, val: int, size: int) -> None:
        mmio_regs[addr] = val
        bus_events.append(("W", addr, val, size))

    with C6xVm(profile="c64x+", bus_read=on_read, bus_write=on_write) as vm:
        code_sum = 0x00800000
        code_rmw = 0x00800020
        vm.load_raw(code_sum, VM_SUM_LOOP)
        vm.load_raw(code_rmw, VM_MEM_RMW)

        # 1. MMIO bus read-modify-write via unmapped peripheral address
        r_mmio = vm.call(code_rmw, [0x50000000, 0x234])
        s.check_eq(r_mmio.as_u32(), 0x1234, "mmio_rmw_return")
        s.check_eq(mmio_regs[0x50000000], 0x1234, "mmio_rmw_stored")
        s.check_eq(len(bus_events), 2, "mmio_bus_event_count")

        # 2. Write watchpoint on mapped RAM
        watched: List[Tuple[int, int, int]] = []
        target_addr = vm.io_base + 0x40
        vm.write_u32(target_addr, 40)
        vm.watch_writes(target_addr, target_addr + 3, lambda _v, a, val, sz: watched.append((a, val, sz)))
        r_ram = vm.call(code_rmw, [target_addr, 2])
        vm.watch_writes(0, 0, None)
        s.check_eq(r_ram.as_u32(), 42, "watch_rmw_return")
        s.check_eq(watched, [(target_addr, 42, 4)], "watch_callback_captured")

        # 3. Per-packet trace
        traced: List[int] = []
        vm.set_trace(lambda _v, pc: traced.append(pc))
        r_tr = vm.call(code_sum, [5])
        vm.set_trace(None)
        s.check_eq(r_tr.as_u32(), 15, "trace_sum5")
        s.check(code_sum in traced and (code_sum + 8) in traced, "trace_captured_loop_pcs", f"n={len(traced)}")

        # 4. PC hook replacement + unhook_pc
        hook_hits = [0]

        def override_sum(v: C6xVm, _pc: int) -> bool:
            hook_hits[0] += 1
            v.set_reg(A4, 0xCAFEBABE)
            v.set_pc(v.get_reg(B3))
            return False

        vm.hook_pc(code_sum, override_sum)
        r_hk = vm.call(code_sum, [10])
        s.check_eq(r_hk.as_u32(), 0xCAFEBABE, "hook_pc_override")
        s.check_eq(hook_hits[0], 1, "hook_pc_hit_count")
        vm.unhook_pc(code_sum)
        r_unhk = vm.call(code_sum, [10])
        s.check_eq(r_unhk.as_u32(), 55, "unhook_pc_restored")

        # 5. Snapshot & restore (CPU + RAM)
        vm.write_u32(target_addr, 0x11112222)
        snap = vm.snapshot()
        vm.write_u32(target_addr, 0x99998888)
        vm.call(code_sum, [20])
        vm.restore(snap)
        s.check_eq(vm.read_u32(target_addr), 0x11112222, "snapshot_restored_ram")
    print("  [Hooks/Watch/Trace/MMIO/Snap] all VM instrumentation checks passed")


def test_isa_decode_limits(s: Suite) -> None:
    def run_probe(vm: C6xVm, word: int) -> StopReason:
        pc = 0x00800100
        vm.load_raw(pc, struct.pack("<8I", word, WORD_NOP5, WORD_BNOP_B3_5, 0, 0, 0, 0, 0))
        try:
            vm.call(pc, [], max_cycles=200)
            return StopReason.HOOK
        except C6xTrapError as exc:
            return exc.stop

    with C6xVm(isa=C6xIsa.C66X) as vm:
        s.check_eq(run_probe(vm, WORD_SHFL3), StopReason.HOOK, "c66x_allows_shfl3")
        s.check_eq(run_probe(vm, WORD_ADDSP), StopReason.HOOK, "c66x_allows_addsp")
        s.check_eq(run_probe(vm, WORD_SHL2), StopReason.HOOK, "c66x_allows_shl2")
        s.check_eq(run_probe(vm, WORD_MFENCE), StopReason.HOOK, "c66x_allows_mfence")

        vm.set_isa("c674x")
        s.check_eq(run_probe(vm, WORD_SHFL3), StopReason.HOOK, "c674x_allows_shfl3")
        s.check_eq(run_probe(vm, WORD_ADDSP), StopReason.HOOK, "c674x_allows_addsp")
        s.check_eq(run_probe(vm, WORD_FADCR), StopReason.HOOK, "c674x_allows_fadcr")
        s.check_eq(run_probe(vm, WORD_SHL2), StopReason.UNDEF, "c674x_rejects_shl2")
        s.check_eq(run_probe(vm, WORD_MFENCE), StopReason.UNDEF, "c674x_rejects_mfence")

        vm.set_isa("c64x+")
        s.check_eq(run_probe(vm, WORD_SHFL3), StopReason.HOOK, "c64xp_allows_shfl3")
        s.check_eq(run_probe(vm, WORD_ADDSP), StopReason.UNDEF, "c64xp_rejects_addsp")
        s.check_eq(run_probe(vm, WORD_MPYSP), StopReason.UNDEF, "c64xp_rejects_mpysp")
        s.check_eq(run_probe(vm, WORD_FADCR), StopReason.UNDEF, "c64xp_rejects_fadcr")
        s.check_eq(run_probe(vm, WORD_SHL2), StopReason.UNDEF, "c64xp_rejects_shl2")
        s.check_eq(run_probe(vm, WORD_MFENCE), StopReason.UNDEF, "c64xp_rejects_mfence")
    print("  [ISA decode limits]          C66x / C674x / C64x+ boundaries ok")


def test_c6xdis_cli(s: Suite) -> None:
    c6xdis = Path(os.environ.get("TIC6X_DIS", str(ROOT / "build" / "c6xdis")))
    with tempfile.TemporaryDirectory(prefix="c6xdis_vm_") as tdir:
        # Fetch packet containing SHFL3, ADDSP, MFENCE, plus 5 NOPs
        pkt = Path(tdir) / "probe.bin"
        pkt.write_bytes(struct.pack("<8I", WORD_SHFL3, WORD_ADDSP, WORD_MFENCE, 0, 0, 0, 0, 0))

        r66 = subprocess.run([str(c6xdis), "--stats", "--isa", "c66x", str(pkt), "0x00800000"],
                             capture_output=True, text=True)
        r674 = subprocess.run([str(c6xdis), "--stats", "--isa", "c674x", str(pkt), "0x00800000"],
                              capture_output=True, text=True)
        r64p = subprocess.run([str(c6xdis), "--stats", "--isa", "c64x+", str(pkt), "0x00800000"],
                              capture_output=True, text=True)

        s.check_eq(r66.returncode, 0, "c6xdis_c66x_rc0")
        s.check("unknown=0" in r66.stdout, "c6xdis_c66x_unk0", r66.stdout.strip())
        s.check_eq(r674.returncode, 2, "c6xdis_c674x_rc2")
        s.check("unknown=1" in r674.stdout, "c6xdis_c674x_unk1", r674.stdout.strip())
        s.check_eq(r64p.returncode, 2, "c6xdis_c64xp_rc2")
        s.check("unknown=2" in r64p.stdout, "c6xdis_c64xp_unk2", r64p.stdout.strip())
    print("  [c6xdis --isa CLI]           c66x(unk=0), c674x(unk=1), c64x+(unk=2) verified")


def test_synthetic_jit_parity(s: Suite) -> None:
    for isa in (C6xIsa.C66X, C6xIsa.C674X, C6xIsa.C64XP):
        with C6xVm(isa=isa) as vm:
            vm.load_raw(0x00800000, VM_SUM_LOOP)
            ref = vm.call(0x00800000, [500])
            s.check_eq(ref.as_u32(), 500 * 501 // 2, f"jit_ref_{isa.name}")

            vm.jit_profile_start()
            vm.call(0x00800000, [500])
            with tempfile.TemporaryDirectory(prefix=f"c6x_jit_{isa.name}_") as jdir:
                try:
                    vm.jit_compile_hot(jdir, min_hits=10, cold=2, kmin=10, lmin=10)
                except RuntimeError as exc:
                    if "USE_GLIB=1" in str(exc):
                        print("  [Synthetic C-JIT parity]     SKIP (built with USE_GLIB=0)")
                        return
                    raise
                jit = vm.call(0x00800000, [500])
                s.check_eq(jit.a4, ref.a4, f"jit_val_{isa.name}")
                s.check_eq(jit.cycles, ref.cycles, f"jit_cycles_{isa.name}")
                s.check(vm.jit_cycles() > 0, f"jit_ran_{isa.name}", vm.jit_report())
    print("  [Synthetic C-JIT parity]     0-cycle exact across C66x, C674x, and C64x+")


def main() -> int:
    print("=== C6xVm / Disassembler / ISA / C-JIT Tests ===")
    s = Suite()
    test_profiles_and_isa(s)
    test_hooks_watch_trace_mmio_snapshot(s)
    test_isa_decode_limits(s)
    test_c6xdis_cli(s)
    test_synthetic_jit_parity(s)
    print(f"=== VM Result: {s.passed} passed, {s.failed} failed ===")
    return 0 if s.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
