#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 kojimako.
"""TMS320C64x+ fixed-point ISA, SPLOOP reload, and C-JIT tests.

Requires TI_CGT_C6000=/path/to/ti-cgt-c6000_8.3.x; skips if unset.
"""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "tests"))

from tic6x import (  # noqa: E402
    C6xIsa,
    C6xTrapError,
    C6xVm,
    StopReason,
    u64,
)
from run_c674x_tests import Suite, verify_reload_suite  # noqa: E402

BUILD_DIR = ROOT / "build" / "tests" / "c64xp"
ELF_C64XP = BUILD_DIR / "test_c64xp.xe64P"


def _run(cmd: List[str], label: str) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"{label} failed (rc={res.returncode}):\n{' '.join(cmd)}\n{res.stdout}\n{res.stderr}")
    return res


def build_elf(cgt: Path) -> None:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    cl6x = str(cgt / "bin" / "cl6x")
    inc = str(cgt / "include")
    lib = str(cgt / "lib")

    _run(
        [
            cl6x, "-mv64+", "--abi=eabi", "--c99", "-O3", "-mf3",
            f"-I{inc}",
            f"--obj_directory={BUILD_DIR}",
            str(ROOT / "tests" / "test_c64xp_isa.c"),
            str(ROOT / "tests" / "test_sploop_reload.asm"),
            "-z", "--ram_model", f"-i{lib}",
            "-l", "rts64plus_elf.lib",
            str(ROOT / "tests" / "c64xp_bare.cmd"),
            "-o", str(ELF_C64XP),
            f"-m{BUILD_DIR / 'test_c64xp.map'}",
        ],
        "build test_c64xp.xe64P (-mv64+)",
    )


def _s16(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if v >= 0x8000 else v


def _s8(v: int) -> int:
    v &= 0xFF
    return v - 0x100 if v >= 0x80 else v


def _sat16(v: int) -> int:
    return max(-32768, min(32767, v))


def _bitr32(v: int) -> int:
    out = 0
    for i in range(32):
        if (v >> i) & 1:
            out |= 1 << (31 - i)
    return out


def _shfl32(v: int) -> int:
    out = 0
    for i in range(16):
        out |= ((v >> i) & 1) << (2 * i)
        out |= ((v >> (16 + i)) & 1) << (2 * i + 1)
    return out


def _deal32(v: int) -> int:
    out = 0
    for i in range(16):
        out |= ((v >> (2 * i)) & 1) << i
        out |= ((v >> (2 * i + 1)) & 1) << (16 + i)
    return out


def verify_c64xp_suite(s: Suite) -> None:
    # 1. Auto-ISA detection from ELF .c6xabi.attributes (Tag_ISA = 7 -> C64XP)
    with C6xVm(
        regions=[
            (0x00800000, 0x00200000, "L2"),
            (0xE0000000, 0x01000000, "DDR"),
            (0xF0000000, 0x00400000, "ARENA"),
        ],
        arena_base=0xF0000000,
    ) as vm_auto:
        vm_auto.load_elf(ELF_C64XP)
        s.check_eq(vm_auto.get_isa(), C6xIsa.C64XP, "elf_auto_isa_c64xp")
        csr = vm_auto.call("asm_read_csr", []).as_u32()
        s.check_eq(csr >> 24, 0x10, "c64xp_csr_cpu_id_0x10")

    # 2. Built-in c64x+ profile
    with C6xVm(profile="c64x+") as vm:
        s.check_eq(vm.get_isa(), C6xIsa.C64XP, "c64xp_profile_isa")
        vm.load_elf(ELF_C64XP)
        vm.run_c_init()

        g_res = vm.call("c64xp_check_globals", [0x12345678]).as_u32()
        s.check_eq(g_res, ((0x6455CAFE ^ 0x12345678) - 12345) & 0xFFFFFFFF, "c64xp_globals")

        # SHFL3 via ASM & C intrinsic _shfl3()
        r_asm = vm.call("asm_shfl3_test", [0x87654321, 0x12345678]).as_u64()
        r_c = vm.call("c64xp_intrinsic_shfl3", [0x87654321, 0x12345678]).as_u64()
        s.check_eq(r_asm, 0x00008C117E179306, "c64xp_shfl3_asm")
        s.check_eq(r_c, 0x00008C117E179306, "c64xp_shfl3_intrinsic")

        # Fixed-point SIMD intrinsic suite
        io = vm.io_base
        a, b = 0x7F00F123, 0x04001234
        vm.call("c64xp_simd_suite", [a, b, io])
        got_simd = list(vm.read_array(io, "I", 16))
        a_lo, a_hi = _s16(a), _s16(a >> 16)
        b_lo, b_hi = _s16(b), _s16(b >> 16)
        dotp2 = (a_lo * b_lo + a_hi * b_hi) & 0xFFFFFFFF
        dotpsu4 = sum(_s8(a >> (8 * k)) * ((b >> (8 * k)) & 0xFF) for k in range(4)) & 0xFFFFFFFF
        add2 = (((a_hi + b_hi) & 0xFFFF) << 16) | ((a_lo + b_lo) & 0xFFFF)
        add4 = 0
        for k in range(4):
            add4 |= (((a >> (8 * k)) + (b >> (8 * k))) & 0xFF) << (8 * k)
        sadd2 = ((_sat16(a_hi + b_hi) & 0xFFFF) << 16) | (_sat16(a_lo + b_lo) & 0xFFFF)
        avg2 = ((((a_hi + b_hi + 1) >> 1) & 0xFFFF) << 16) | (((a_lo + b_lo + 1) >> 1) & 0xFFFF)
        avgu4 = 0
        for k in range(4):
            avgu4 |= ((((a >> (8 * k)) & 0xFF) + ((b >> (8 * k)) & 0xFF) + 1) >> 1) << (8 * k)
        # CMPYR1: hi = sat16((a_hi*b_hi - a_lo*b_lo + 0x4000) >> 15), lo = sat16((a_hi*b_lo + a_lo*b_hi + 0x4000) >> 15)
        cr_re = _sat16((a_hi * b_hi - a_lo * b_lo + 0x4000) >> 15)
        cr_im = _sat16((a_hi * b_lo + a_lo * b_hi + 0x4000) >> 15)
        cmpyr1 = ((cr_re & 0xFFFF) << 16) | (cr_im & 0xFFFF)
        mpy32 = (a * b) & 0xFFFFFFFF
        bitc4 = 0
        for k in range(4):
            bitc4 |= bin((a >> (8 * k)) & 0xFF).count("1") << (8 * k)
        swap2 = ((a & 0xFFFF) << 16) | ((a >> 16) & 0xFFFF)
        swap4 = (
            (((a >> 16) & 0xFF) << 24)
            | (((a >> 24) & 0xFF) << 16)
            | ((a & 0xFF) << 8)
            | ((a >> 8) & 0xFF)
        )
        rotl7 = ((a << 7) | (a >> 25)) & 0xFFFFFFFF
        want_simd = [
            dotp2, dotpsu4, add2, add4, sadd2, avg2, avgu4, cmpyr1,
            mpy32, _bitr32(a), bitc4, _shfl32(a), _deal32(a), swap2, swap4, rotl7,
        ]
        for idx, (g, w) in enumerate(zip(got_simd, want_simd)):
            s.check_eq(g, w, f"c64xp_simd[{idx}]")
        print("  [C64x+ SIMD intrinsics]      16/16 fixed-point SIMD ops bit-exact")

        # SPLOOP int16 dot product & FIR
        a16 = [((i * 19 - 7) % 101) - 50 for i in range(64)]
        b16 = [((i * 11 + 5) % 67) - 33 for i in range(64)]
        vm.write_array(io + 0x200, "h", a16)
        vm.write_array(io + 0x300, "h", b16)
        dot = vm.call("c64xp_sploop_dot_i16", [io + 0x200, io + 0x300, 64])
        s.check_eq(dot.as_i32(), sum(x * y for x, y in zip(a16, b16)), "c64xp_sploop_dot_i16")
        s.check(dot.sploops >= 1, "c64xp_sploop_dot_used_sploop", f"sploops={dot.sploops}")

        x16 = [((i * 13) % 101) - 50 for i in range(48)]
        h16 = [((i * 7) % 31) - 15 for i in range(16)]
        vm.write_array(io + 0x400, "h", x16)
        vm.write_array(io + 0x500, "h", h16)
        vm.call("c64xp_sploop_fir_i16", [io + 0x400, io + 0x500, io + 0x600, 32, 16])
        got_fir = list(vm.read_array(io + 0x600, "i", 32))
        want_fir = [sum(x16[i + k] * h16[k] for k in range(16)) for i in range(32)]
        s.check_eq(got_fir, want_fir, "c64xp_sploop_fir_i16")

        # 64-bit integer ops (rts64plus_elf.lib) & 12-arg EABI stack passing
        i64_a, i64_b, sh = 0x0000123456789ABC, 0x0000000000012345, 5
        got64 = vm.call("c64xp_i64_ops", [u64(i64_a), u64(i64_b), sh]).as_u64()
        p = (i64_a * i64_b) & 0xFFFFFFFFFFFFFFFF
        q = i64_a // i64_b
        want64 = (((p >> sh) ^ ((q << sh) & 0xFFFFFFFFFFFFFFFF)) + (i64_a - i64_b)) & 0xFFFFFFFFFFFFFFFF
        s.check_eq(got64, want64, "c64xp_i64_ops")

        args12 = [3, -5, 7, 11, -13, 17, 19, -23, 29, 31, -37, 41]
        got12 = vm.call("c64xp_twelve_args", args12).as_i32()
        want12 = sum(v * (i + 1) for i, v in enumerate(args12))
        s.check_eq(got12, want12, "c64xp_twelve_args")

        # FP ops (ADDSP/MPYSP/FADCR) and C66x MFENCE must trap as UNDEF in C64x+ mode
        for label, word in [
            ("addsp", 0x01040218),
            ("mpysp", 0x01040E00),
            ("fadcr", 0x024803E2),
            ("mfence", 0x10008000),
        ]:
            trap_pc = 0x009FF000
            vm.write(trap_pc, struct.pack("<2I", word, 0x0001E000))
            trapped = False
            try:
                vm.call(trap_pc, [], max_cycles=100)
            except C6xTrapError as exc:
                trapped = exc.stop == StopReason.UNDEF and exc.trap_pc == trap_pc
            s.check(trapped, f"c64xp_traps_on_{label}")

        # Full SPLOOP reload suite compiled with -mv64+
        verify_reload_suite(vm, s, "C64x+")

        # C-JIT 0-byte & 0-cycle parity on C64x+ ELF
        with tempfile.TemporaryDirectory(prefix="c64xp_jit_") as jdir:
            px, ph, py_i, py_j = io + 0x5000, io + 0x5200, io + 0x5400, io + 0x5600
            ps, pd_i, pd_j = io + 0x5800, io + 0x5C00, io + 0x6000
            fx = [((i * 11 - 17) % 37) - 18 for i in range(64)]
            fh = [((i * 3 + 5) % 15) - 7 for i in range(32)]
            src = [0xAA000000 + i * 9 for i in range(40)]
            vm.write_array(px, "h", fx)
            vm.write_array(ph, "h", fh)
            vm.write_array(ps, "I", src)

            vm.zero(py_i, 64)
            vm.zero(pd_i, 160)
            r_dot_i = vm.call("c64xp_sploop_dot_i16", [io + 0x200, io + 0x300, 64])
            r_fir_i = vm.call("c64xp_sploop_fir_i16", [io + 0x400, io + 0x500, io + 0x600, 32, 16])
            fir_bytes_i = vm.read(io + 0x600, 128)
            r_combo_i = vm.call("c64xp_call_reload_combo", [ps, pd_i, 8, 5, px, ph, py_i])
            combo_y_i = vm.read(py_i, 64)
            combo_d_i = vm.read(pd_i, 160)

            vm.jit_profile_start()
            for _ in range(8):
                vm.call("c64xp_sploop_dot_i16", [io + 0x200, io + 0x300, 64])
                vm.call("c64xp_sploop_fir_i16", [io + 0x400, io + 0x500, io + 0x600, 32, 16])
                vm.call("c64xp_call_reload_combo", [ps, pd_j, 8, 5, px, ph, py_j])
            try:
                vm.jit_compile_hot(jdir, min_hits=4, cold=2, kmin=4, lmin=4)
                vm.zero(io + 0x600, 128)
                vm.zero(py_j, 64)
                vm.zero(pd_j, 160)
                r_dot_j = vm.call("c64xp_sploop_dot_i16", [io + 0x200, io + 0x300, 64])
                r_fir_j = vm.call("c64xp_sploop_fir_i16", [io + 0x400, io + 0x500, io + 0x600, 32, 16])
                fir_bytes_j = vm.read(io + 0x600, 128)
                r_combo_j = vm.call("c64xp_call_reload_combo", [ps, pd_j, 8, 5, px, ph, py_j])
                combo_y_j = vm.read(py_j, 64)
                combo_d_j = vm.read(pd_j, 160)

                s.check_eq(r_dot_j.a4, r_dot_i.a4, "c64xp_jit_dot_bits")
                s.check_eq(r_dot_j.cycles, r_dot_i.cycles, "c64xp_jit_dot_cycles")
                s.check_eq(fir_bytes_j, fir_bytes_i, "c64xp_jit_fir_bytes")
                s.check_eq(r_fir_j.cycles, r_fir_i.cycles, "c64xp_jit_fir_cycles")
                s.check_eq(r_combo_j.a4, r_combo_i.a4, "c64xp_jit_reload_combo_ret")
                s.check_eq(r_combo_j.cycles, r_combo_i.cycles, "c64xp_jit_reload_combo_cycles")
                s.check_eq(combo_y_j, combo_y_i, "c64xp_jit_reload_combo_fir_bytes")
                s.check_eq(combo_d_j, combo_d_i, "c64xp_jit_reload_combo_copy_bytes")
                s.check(vm.jit_cycles() > 0, "c64xp_jit_ran_compiled_cycles", vm.jit_report())
                print(f"  [C64x+ C-JIT parity]         0-byte & 0-cycle exact | {vm.jit_report()}")
            except RuntimeError as exc:
                if "USE_GLIB=1" in str(exc):
                    print("  [C64x+ C-JIT parity]         SKIP (built with USE_GLIB=0)")
                else:
                    raise

    # 3. Check c6xdis --isa c64x+ on compiled -mv64+ text
    c6xdis = Path(os.environ.get("TIC6X_DIS", str(ROOT / "build" / "c6xdis")))
    with tempfile.TemporaryDirectory(prefix="c6xdis_c64xp_") as tdir:
        raw = Path(tdir) / "c64xp_text.bin"
        with C6xVm(profile="c64x+") as vm_tmp:
            vm_tmp.load_elf(ELF_C64XP)
            base_a = vm_tmp.symbols["c64xp_simd_suite"] & ~31
            raw.write_bytes(vm_tmp.read(base_a, 1024))
        r64p = subprocess.run([str(c6xdis), "--stats", "--isa", "c64x+", str(raw), hex(base_a)],
                              capture_output=True, text=True)
        s.check_eq(r64p.returncode, 0, "c6xdis_c64xp_stats_exit0")
        s.check("unknown=0 coverage=100.0000%" in r64p.stdout, "c6xdis_c64xp_100pct", r64p.stdout.strip())
        print("  [c6xdis --isa c64x+]         100.0000% decode on compiled -mv64+ text")


def main() -> int:
    print("=== TMS320C64x+ ISA & SPLOOP Reload Tests ===")
    cgt_env = os.environ.get("TI_CGT_C6000")
    if not cgt_env or not (Path(cgt_env) / "bin" / "cl6x").exists():
        print("SKIP: set TI_CGT_C6000=/path/to/ti-cgt-c6000_8.3.x to run C64x+ CGT suite")
        return 0

    build_elf(Path(cgt_env))
    s = Suite()
    verify_c64xp_suite(s)
    print(f"=== C64x+ Result: {s.passed} passed, {s.failed} failed ===")
    return 0 if s.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
