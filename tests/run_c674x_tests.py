#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 kojimako.
"""TMS320C674x ISA, SPLOOP reload (SPKERNELR/SPMASKR), and C-JIT tests.

Requires TI_CGT_C6000=/path/to/ti-cgt-c6000_8.3.x; skips if unset.
"""
from __future__ import annotations

import math
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from tic6x import (  # noqa: E402
    C6xIsa,
    C6xTrapError,
    C6xVm,
    StopReason,
    f32,
    f64,
    u64,
)

BUILD_DIR = ROOT / "build" / "tests" / "c674x"
ELF_C674 = BUILD_DIR / "test_c674x.xe674"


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

    def check_close(self, got: float, want: float, tol: float, name: str) -> None:
        if math.isfinite(got) and abs(got - want) <= tol:
            self.passed += 1
        else:
            self.check(False, name, f"got={got!r} want={want!r} diff={abs(got - want):.3e} > {tol:.3e}")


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
            cl6x, "-mv6740", "--abi=eabi", "--c99", "-O3", "-mf3",
            f"-I{inc}",
            f"--obj_directory={BUILD_DIR}",
            str(ROOT / "tests" / "test_c674x_isa.c"),
            str(ROOT / "tests" / "test_sploop_reload.asm"),
            "-z", "--ram_model", f"-i{lib}",
            "-l", "rts6740_elf.lib",
            str(ROOT / "tests" / "c674x_awr1843.cmd"),
            "-o", str(ELF_C674),
            f"-m{BUILD_DIR / 'test_c674x.map'}",
        ],
        "build test_c674x.xe674 (-mv6740)",
    )


def verify_reload_suite(vm: C6xVm, s: Suite, tag: str) -> None:
    io = vm.io_base

    # 1. SPRUGH7 Example 8-11: SPKERNEL 0,0 + SPMASKR (32x32 nested FIR)
    x_vals = [((i * 7 - 23) % 41) - 20 for i in range(64)]
    h_vals = [((i * 5 + 3) % 19) - 9 for i in range(32)]
    px, ph, py = io + 0x0000, io + 0x0200, io + 0x0400
    vm.write_array(px, "h", x_vals)
    vm.write_array(ph, "h", h_vals)
    vm.zero(py, 64)
    res_fir = vm.call("asm_spmaskr_fir32", [px, ph, py], max_cycles=500_000)
    got_y = list(vm.read_array(py, "h", 32))
    want_y = [sum(x_vals[j + i] * h_vals[i] for i in range(32)) for j in range(32)]
    want_y16 = [((v + 0x8000) & 0xFFFF) - 0x8000 for v in want_y]
    s.check_eq(got_y, want_y16, f"{tag}_spmaskr_fir32_values")
    s.check(res_fir.sploops >= 32, f"{tag}_spmaskr_fir32_reloaded", f"sploops={res_fir.sploops}")
    print(f"  [{tag} Example 8-11 SPMASKR FIR32]  32/32 exact | {res_fir.cycles} cyc, sploops={res_fir.sploops}")

    # 2. SPRUGH7 Example 8-15: SPKERNELR + SPMASK D1 (2-buffer word copy, N = 7, 10, 32)
    for n in (7, 10, 32):
        s1 = [0x11000000 + i * 0x101 for i in range(n)]
        s2 = [0x22000000 + i * 0x203 for i in range(n)]
        ps1, pd1 = io + 0x1000, io + 0x1400
        ps2, pd2 = io + 0x1800, io + 0x1C00
        vm.write_array(ps1, "I", s1)
        vm.write_array(ps2, "I", s2)
        vm.write_array(pd1, "I", [0xDEADBEEF] * (n + 4))
        vm.write_array(pd2, "I", [0xCAFEBABE] * (n + 4))
        res_c2 = vm.call("asm_spkernelr_copy2", [ps1, pd1, ps2, pd2, n], max_cycles=100_000)
        got1 = list(vm.read_array(pd1, "I", n + 2))
        got2 = list(vm.read_array(pd2, "I", n + 2))
        s.check_eq(got1, s1 + [0xDEADBEEF, 0xDEADBEEF], f"{tag}_spkernelr_copy2_buf1_n{n}")
        s.check_eq(got2, s2 + [0xCAFEBABE, 0xCAFEBABE], f"{tag}_spkernelr_copy2_buf2_n{n}")
    print(f"  [{tag} Example 8-15 SPKERNELR copy] N=7,10,32 0-diff | last={res_c2.cycles} cyc")

    # 3. Multi-pass SPKERNELR (K = 1, 2, 3, 5, 8 outer passes)
    for n_inner, n_outer in [(7, 1), (7, 2), (8, 3), (10, 5), (12, 8)]:
        tot = n_inner * n_outer
        src = [0x50000000 + i * 17 for i in range(tot)]
        ps, pd = io + 0x2000, io + 0x2800
        vm.write_array(ps, "I", src)
        vm.write_array(pd, "I", [0xBAD0BEEF] * (tot + 4))
        res_m = vm.call("asm_spkernelr_multi", [ps, pd, n_inner, n_outer], max_cycles=200_000)
        s.check_eq(res_m.as_i32(), n_outer, f"{tag}_spkernelr_multi_ep_{n_inner}x{n_outer}")
        got = list(vm.read_array(pd, "I", tot + 2))
        s.check_eq(got, src + [0xBAD0BEEF, 0xBAD0BEEF], f"{tag}_spkernelr_multi_data_{n_inner}x{n_outer}")
    print(f"  [{tag} Multi-pass SPKERNELR]        K=1,2,3,5,8 0-diff | last={res_m.cycles} cyc")

    # 4. Predicated SPLOOPD 2 + SPKERNEL 0,0 + SPMASKR
    for n_inner, n_outer in [(6, 1), (6, 2), (8, 4), (10, 6)]:
        tot = n_inner * n_outer
        src = [0x70000000 + i * 31 for i in range(tot)]
        ps, pd = io + 0x3000, io + 0x3800
        vm.write_array(ps, "I", src)
        vm.write_array(pd, "I", [0xAAAA5555] * (tot + 4))
        res_d = vm.call("asm_sploopd_spmaskr", [ps, pd, n_inner, n_outer], max_cycles=200_000)
        s.check_eq(res_d.as_i32(), n_outer, f"{tag}_sploopd_spmaskr_ep_{n_inner}x{n_outer}")
        got = list(vm.read_array(pd, "I", tot + 2))
        s.check_eq(got, src + [0xAAAA5555, 0xAAAA5555], f"{tag}_sploopd_spmaskr_data_{n_inner}x{n_outer}")
    print(f"  [{tag} SPLOOPD + SPMASKR]           K=1,2,4,6 0-diff | last={res_d.cycles} cyc")

    # 5. Zero-count reload edge cases
    ps, pd = io + 0x4000, io + 0x4400
    src8 = [0x90000000 + i for i in range(16)]
    vm.write_array(ps, "I", src8)
    vm.write_array(pd, "I", [0x11111111] * 12)
    res_z1 = vm.call("asm_spkernelr_zero_cases", [ps, pd, 0, 8, 1], max_cycles=100_000)
    s.check_eq(res_z1.as_i32(), 2, f"{tag}_zero_ilc_then_reload_ep")
    s.check_eq(list(vm.read_array(pd, "I", 10)), src8[:8] + [0x11111111, 0x11111111], f"{tag}_zero_ilc_then_reload_data")

    vm.write_array(ps, "I", src8)
    vm.write_array(pd, "I", [0x22222222] * 12)
    res_z2 = vm.call("asm_spkernelr_zero_cases", [ps, pd, 8, 0, 1], max_cycles=100_000)
    s.check_eq(res_z2.as_i32(), 2, f"{tag}_nonzero_then_zero_rilc_ep")
    s.check_eq(list(vm.read_array(pd, "I", 10)), src8[:8] + [0x22222222, 0x22222222], f"{tag}_nonzero_then_zero_rilc_data")
    print(f"  [{tag} Zero-count reload edges]     ILC=0->RILC=8 & ILC=8->RILC=0 exact")


def verify_c674x_suite(s: Suite) -> None:
    # 1. Auto-ISA detection from ELF .c6xabi.attributes (Tag_ISA = 8 -> C674X)
    with C6xVm(
        regions=[
            (0x00800000, 0x00080000, "DSS_L2"),
            (0x20000000, 0x00100000, "DSS_L3"),
            (0xF0000000, 0x00400000, "ARENA"),
        ],
        arena_base=0xF0000000,
    ) as vm_auto:
        vm_auto.load_elf(ELF_C674)
        s.check_eq(vm_auto.get_isa(), C6xIsa.C674X, "elf_auto_isa_c674x")
        csr = vm_auto.call("asm_read_csr", []).as_u32()
        s.check_eq(csr >> 24, 0x14, "c674x_csr_cpu_id_0x14")

    # 2. Built-in AWR1843 profile
    with C6xVm(profile="awr1843") as vm:
        s.check_eq(vm.get_isa(), C6xIsa.C674X, "awr1843_profile_isa")
        vm.load_elf(ELF_C674)
        vm.run_c_init()

        g_res = vm.call("c674_check_globals", [0x12345678]).as_u32()
        s.check_eq(g_res, ((0x6740BEEF ^ 0x12345678) + 100) & 0xFFFFFFFF, "c674_l3_globals_0x20000000")

        r_asm = vm.call("asm_shfl3_test", [0x87654321, 0x12345678]).as_u64()
        r_c = vm.call("c674_intrinsic_shfl3", [0x87654321, 0x12345678]).as_u64()
        s.check_eq(r_asm, 0x00008C117E179306, "c674_shfl3_asm")
        s.check_eq(r_c, 0x00008C117E179306, "c674_shfl3_intrinsic")

        io = vm.io_base
        a_f = [math.sin(i * 0.25) for i in range(64)]
        b_f = [math.cos(i * 0.17) for i in range(64)]
        vm.write_array(io, "f", a_f)
        vm.write_array(io + 0x200, "f", b_f)
        dot = vm.call("c674_sploop_dot_f32", [io, io + 0x200, 64])
        want_dot = sum(x * y for x, y in zip(a_f, b_f))
        s.check_close(dot.as_f32(), want_dot, 1e-5, "c674_sploop_dot_f32")
        s.check(dot.sploops >= 1, "c674_sploop_dot_used_sploop", f"sploops={dot.sploops}")

        x_i16 = [((i * 13) % 101) - 50 for i in range(48)]
        h_i16 = [((i * 7) % 31) - 15 for i in range(16)]
        vm.write_array(io + 0x400, "h", x_i16)
        vm.write_array(io + 0x500, "h", h_i16)
        vm.call("c674_sploop_fir_i16", [io + 0x400, io + 0x500, io + 0x600, 32, 16])
        got_fir = list(vm.read_array(io + 0x600, "i", 32))
        want_fir = [sum(x_i16[i + k] * h_i16[k] for k in range(16)) for i in range(32)]
        s.check_eq(got_fir, want_fir, "c674_sploop_fir_i16")

        vm.call("c674_rts_math_suite", [f32(1.23), f32(2.34), io + 0x800])
        mout = vm.read_array(io + 0x800, "f", 8)
        want_m = [
            math.sin(1.23), math.cos(1.23), math.atan2(2.34, 1.23),
            math.hypot(1.23, 2.34), math.log(2.23), math.exp(2.34 * 0.25),
            1.23 / 2.34, math.fmod(12.3, 2.34),
        ]
        for idx, (g, w) in enumerate(zip(mout, want_m)):
            s.check_close(g, w, 1e-5, f"c674_rts_math[{idx}]")

        dp = vm.call("c674_dp_ops", [f64(7.25), f64(3.125)]).as_f64()
        want_dp = (7.25 / 3.125) * 2.0 - (7.25 - 3.125)
        s.check_close(dp, want_dp, 1e-12, "c674_dp_ops")

        i64_a, i64_b, sh = 0x0000123456789ABC, 0x0000000000012345, 5
        got64 = vm.call("c674_i64_ops", [u64(i64_a), u64(i64_b), sh]).as_u64()
        p = (i64_a * i64_b) & 0xFFFFFFFFFFFFFFFF
        q = i64_a // i64_b
        want64 = (((p >> sh) ^ ((q << sh) & 0xFFFFFFFFFFFFFFFF)) + (i64_a - i64_b)) & 0xFFFFFFFFFFFFFFFF
        s.check_eq(got64, want64, "c674_i64_ops")

        args12 = [3, -5, 7, 11, -13, 17, 19, -23, 29, 31, -37, 41]
        got12 = vm.call("c674_twelve_args", args12).as_i32()
        want12 = sum(v * (i + 1) for i, v in enumerate(args12))
        s.check_eq(got12, want12, "c674_twelve_args")

        # C66x-only MFENCE (0x10008000) must trap as UNDEF in C674x mode
        trap_pc = 0x0087F000
        vm.write(trap_pc, struct.pack("<2I", 0x10008000, 0x0001E000))
        trapped = False
        try:
            vm.call(trap_pc, [], max_cycles=100)
        except C6xTrapError as exc:
            trapped = exc.stop == StopReason.UNDEF and exc.trap_pc == trap_pc
        s.check(trapped, "c674x_traps_on_c66x_mfence")

        verify_reload_suite(vm, s, "C674x")

        # C-JIT 0-byte & 0-cycle parity on C674x ELF
        with tempfile.TemporaryDirectory(prefix="c674x_jit_") as jdir:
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
            r_dot_i = vm.call("c674_sploop_dot_f32", [io, io + 0x200, 64])
            r_fir_i = vm.call("c674_sploop_fir_i16", [io + 0x400, io + 0x500, io + 0x600, 32, 16])
            fir_bytes_i = vm.read(io + 0x600, 128)
            r_combo_i = vm.call("c674_call_reload_combo", [ps, pd_i, 8, 5, px, ph, py_i])
            combo_y_i = vm.read(py_i, 64)
            combo_d_i = vm.read(pd_i, 160)

            vm.jit_profile_start()
            for _ in range(8):
                vm.call("c674_sploop_dot_f32", [io, io + 0x200, 64])
                vm.call("c674_sploop_fir_i16", [io + 0x400, io + 0x500, io + 0x600, 32, 16])
                vm.call("c674_call_reload_combo", [ps, pd_j, 8, 5, px, ph, py_j])
            try:
                vm.jit_compile_hot(jdir, min_hits=4, cold=2, kmin=4, lmin=4)
                vm.zero(io + 0x600, 128)
                vm.zero(py_j, 64)
                vm.zero(pd_j, 160)
                r_dot_j = vm.call("c674_sploop_dot_f32", [io, io + 0x200, 64])
                r_fir_j = vm.call("c674_sploop_fir_i16", [io + 0x400, io + 0x500, io + 0x600, 32, 16])
                fir_bytes_j = vm.read(io + 0x600, 128)
                r_combo_j = vm.call("c674_call_reload_combo", [ps, pd_j, 8, 5, px, ph, py_j])
                combo_y_j = vm.read(py_j, 64)
                combo_d_j = vm.read(pd_j, 160)

                s.check_eq(r_dot_j.a4, r_dot_i.a4, "c674_jit_dot_bits")
                s.check_eq(r_dot_j.cycles, r_dot_i.cycles, "c674_jit_dot_cycles")
                s.check_eq(fir_bytes_j, fir_bytes_i, "c674_jit_fir_bytes")
                s.check_eq(r_fir_j.cycles, r_fir_i.cycles, "c674_jit_fir_cycles")
                s.check_eq(r_combo_j.a4, r_combo_i.a4, "c674_jit_reload_combo_ret")
                s.check_eq(r_combo_j.cycles, r_combo_i.cycles, "c674_jit_reload_combo_cycles")
                s.check_eq(combo_y_j, combo_y_i, "c674_jit_reload_combo_fir_bytes")
                s.check_eq(combo_d_j, combo_d_i, "c674_jit_reload_combo_copy_bytes")
                s.check(vm.jit_cycles() > 0, "c674_jit_ran_compiled_cycles", vm.jit_report())
                print(f"  [C674x C-JIT parity]         0-byte & 0-cycle exact | {vm.jit_report()}")
            except RuntimeError as exc:
                if "USE_GLIB=1" in str(exc):
                    print("  [C674x C-JIT parity]         SKIP (built with USE_GLIB=0)")
                else:
                    raise

    # 3. Check c6xdis --isa c674x on compiled C674x text
    c6xdis = Path(os.environ.get("TIC6X_DIS", str(ROOT / "build" / "c6xdis")))
    with tempfile.TemporaryDirectory(prefix="c6xdis_c674x_") as tdir:
        raw = Path(tdir) / "c674_text.bin"
        with C6xVm(profile="awr1843") as vm_tmp:
            vm_tmp.load_elf(ELF_C674)
            base_a = vm_tmp.symbols["asm_shfl3_test"] & ~31
            raw.write_bytes(vm_tmp.read(base_a, 512))
        r674 = subprocess.run([str(c6xdis), "--stats", "--isa", "c674x", str(raw), hex(base_a)],
                              capture_output=True, text=True)
        s.check_eq(r674.returncode, 0, "c6xdis_c674x_stats_exit0")
        s.check("unknown=0 coverage=100.0000%" in r674.stdout, "c6xdis_c674x_100pct", r674.stdout.strip())
        print("  [c6xdis --isa c674x]         100.0000% decode on compiled -mv6740 text")


def main() -> int:
    print("=== TMS320C674x ISA & SPLOOP Reload Tests ===")
    cgt_env = os.environ.get("TI_CGT_C6000")
    if not cgt_env or not (Path(cgt_env) / "bin" / "cl6x").exists():
        print("SKIP: set TI_CGT_C6000=/path/to/ti-cgt-c6000_8.3.x to run C674x CGT suite")
        return 0

    build_elf(Path(cgt_env))
    s = Suite()
    verify_c674x_suite(s)
    print(f"=== C674x Result: {s.passed} passed, {s.failed} failed ===")
    return 0 if s.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
