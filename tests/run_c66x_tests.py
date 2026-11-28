#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 kojimako.
"""TMS320C66x ISA, pipeline, SPLOOP reload, and C-JIT tests.

Requires TI_CGT_C6000=/path/to/ti-cgt-c6000_8.3.x; skips if unset.
"""
from __future__ import annotations

import math
import os
import struct
import subprocess
import sys
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent
import tempfile

sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "tests"))

from tic6x import (  # noqa: E402
    A4,
    B3,
    CR_AMR,
    CR_FAUCR,
    FAUCR_DEN2,
    FAUCR_DIV0,
    FAUCR_INEX,
    FAUCR_INFO,
    FAUCR_INVAL,
    FAUCR_NAN1,
    FAUCR_NAN2,
    FAUCR_OVER,
    FAUCR_UND,
    FAUCR_UNORD,
    C6xIsa,
    IO_BASE,
    C6xVm,
    f32,
    f64,
    u64,
)
from run_c674x_tests import Suite, verify_reload_suite  # noqa: E402

BUILD_DIR = ROOT / "build" / "tests" / "c66x"
ELF_PATH = BUILD_DIR / "test_c66x_isa.xe66"


# ---------------------------------------------------------------------------
# Bit helpers & SPRUGH7 reference formulas
# ---------------------------------------------------------------------------

def f32_to_u32(x: float) -> int:
    return struct.unpack("<I", struct.pack("<f", x))[0]


def u32_to_f32(u: int) -> float:
    return struct.unpack("<f", struct.pack("<I", u & 0xFFFFFFFF))[0]


def f64_to_u64(x: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", x))[0]


def u64_to_f64(u: int) -> float:
    return struct.unpack("<d", struct.pack("<Q", u & 0xFFFFFFFFFFFFFFFF))[0]


def s16(x: int) -> int:
    x &= 0xFFFF
    return x - 0x10000 if x >= 0x8000 else x


def s8(x: int) -> int:
    x &= 0xFF
    return x - 0x100 if x >= 0x80 else x


def s32(x: int) -> int:
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x >= 0x80000000 else x


def sat16(x: int) -> int:
    return max(-32768, min(32767, x))


def sat32(x: int) -> int:
    return max(-2147483648, min(2147483647, x))


def pack_h2(lo: int, hi: int) -> int:
    return ((hi & 0xFFFF) << 16) | (lo & 0xFFFF)


def pack_u64(lo: int, hi: int) -> int:
    return ((hi & 0xFFFFFFFF) << 32) | (lo & 0xFFFFFFFF)


def compile_c66x_elf(cgt: Path) -> Path:
    cl6x = cgt / "bin" / "cl6x"
    if not cl6x.exists():
        raise FileNotFoundError(f"TI cl6x not found at {cl6x}")
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(cl6x),
        "-mv6600",
        "--abi=eabi",
        "--c99",
        "--gcc",
        "-O3",
        "-mf3",
        f"-I{cgt / 'include'}",
        f"--obj_directory={BUILD_DIR}",
        str(ROOT / "tests" / "test_c66x_isa.c"),
        str(ROOT / "tests" / "test_c66x_asm.asm"),
        str(ROOT / "tests" / "test_sploop_reload.asm"),
        "-z",
        "--ram_model",
        "--unused_section_elimination=off",
        f"-i{cgt / 'lib'}",
        "-l",
        "rts6600_elf.lib",
        str(ROOT / "tests" / "c66x_bare.cmd"),
        "-o",
        str(ELF_PATH),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"cl6x build failed:\n{res.stdout}\n{res.stderr}")
    return ELF_PATH


class TestRunner:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.errors: List[str] = []

    def check(self, cond: bool, name: str, detail: str = "") -> None:
        if cond:
            self.passed += 1
        else:
            self.failed += 1
            msg = f"FAIL [{name}] {detail}"
            self.errors.append(msg)
            print(f"  {msg}")

    def check_eq(self, got: object, want: object, name: str) -> None:
        if got == want:
            self.passed += 1
        else:
            if isinstance(got, int) and isinstance(want, int):
                detail = f"got=0x{got:X} ({got}) want=0x{want:X} ({want})"
            else:
                detail = f"got={got!r} want={want!r}"
            self.check(False, name, detail)


def test_mfence(vm: C6xVm, tr: TestRunner) -> None:
    buf = IO_BASE + 0x100
    vm.write_u32(buf, 0)
    r_no = vm.call("asm_nomfence_store", [buf, 0x11223344])
    r_mf = vm.call("asm_mfence_store", [buf, 0x55667788])
    tr.check_eq(r_no.as_u32(), 0x11223344, "nomfence_val")
    tr.check_eq(r_mf.as_u32(), 0x55667788, "mfence_val")
    tr.check_eq(vm.read_u32(buf), 0x55667788, "mfence_mem")
    delta = r_mf.cycles - r_no.cycles
    tr.check(delta >= 5, "mfence_cycle_stall", f"mf={r_mf.cycles} no={r_no.cycles} delta={delta}")
    print(f"  [MFENCE] no_mfence={r_no.cycles} cyc, mfence={r_mf.cycles} cyc (delta=+{delta} cyc)")


def test_amr_circular(vm: C6xVm, tr: TestRunner) -> None:
    # 16-byte aligned circular buffer (4 uint32 words): BK0 = 3 -> 2^(3+1) = 16 B
    buf16 = IO_BASE + 0x1000
    assert buf16 % 16 == 0
    words = [10, 20, 30, 40]
    vm.write_array(buf16, "I", words)
    # AMR: A4 mode = 01 (BK0) -> bits [1:0]=1; BK0 = 3 -> bits [20:16]=3
    amr_a4_bk0_16 = (3 << 16) | 1
    # Start at buf16 + 8 (index 2 -> 30, 40, 10, 20, 30, 40 = 170)
    r = vm.call("asm_amr_circ_load_sum", [buf16 + 8, amr_a4_bk0_16, 6])
    tr.check_eq(r.as_u32(), 30 + 40 + 10 + 20 + 30 + 40, "amr_ldw_a4_bk0_wrap")
    tr.check_eq(vm.get_creg(CR_AMR), 0, "amr_restored_zero")

    # 32-byte aligned circular buffer (8 uint32 words): BK1 = 4 -> 2^(4+1) = 32 B
    # B4 mode = 10 (BK1) -> bits [9:8]=2; BK1 = 4 -> bits [25:21]=4
    buf32 = IO_BASE + 0x2000
    assert buf32 % 32 == 0
    vm.zero(buf32, 64)
    amr_b4_bk1_32 = (4 << 21) | (2 << 8)
    # Store 10 values starting at index 5 (offset 20):
    # indices visited: 5,6,7,0,1,2,3,4,5,6 with values 100..109
    # final buffer: [103, 104, 105, 106, 107, 108, 109, 102]
    vm.call("asm_amr_circ_store_b4", [buf32 + 20, amr_b4_bk1_32, 10, 100])
    got_buf = list(vm.read_array(buf32, "I", 8))
    want_buf = [103, 104, 105, 106, 107, 108, 109, 102]
    tr.check_eq(got_buf, want_buf, "amr_stw_b4_bk1_wrap")
    # Ensure no out-of-bounds spill past buf32+32
    tr.check_eq(vm.read_u32(buf32 + 32), 0, "amr_stw_no_spill")

    # ADDAW + SUBAW under AMR (16-byte buffer):
    # start = buf16 + 12 (idx 3), +3 words -> idx 2 (buf16+8), -5 words -> idx 1 (buf16+4)
    r_as = vm.call("asm_amr_addaw_subaw", [buf16 + 12, amr_a4_bk0_16, 3, 5])
    tr.check_eq(r_as.as_u32(), buf16 + 4, "amr_addaw_subaw_wrap")

    # Linear register A8 must NOT wrap even when AMR has BK0/A4 set
    r_lin = vm.call("asm_amr_linear_a8_unaffected", [buf16 + 12, amr_a4_bk0_16, 3])
    tr.check_eq(r_lin.as_u32(), buf16 + 24, "amr_linear_a8_nowrap")
    print(f"  [AMR] circular LDW/STW/ADDAW/SUBAW (BK0=16B, BK1=32B) & linear A8 verified")


def test_rcp_rsqr_faucr(vm: C6xVm, tr: TestRunner) -> None:
    faucr_ptr = IO_BASE + 0x3000

    # --- Hardware 8-bit seed mode (default) ---
    vm.set_rcp_exact(False)

    # Normal values: error < 2^-8 (~0.00390625) and exact powers of 2
    for x in [1.0, 2.0, 4.0, 0.25, 3.0, 7.5, -13.25, 1e-10, 1e10]:
        r = vm.call("asm_rcpsp_with_faucr", [f32_to_u32(x), faucr_ptr])
        got = u32_to_f32(r.as_u32())
        faucr = vm.read_u32(faucr_ptr)
        want = 1.0 / x
        rel_err = abs(got - want) / abs(want)
        tr.check(rel_err < 2.0**-8, f"rcpsp_hw({x})", f"got={got} want={want} rel={rel_err}")
        tr.check_eq(faucr, 0, f"rcpsp_hw_faucr({x})")
        if x in (1.0, 2.0, 4.0, 0.25):
            tr.check_eq(got, want, f"rcpsp_pow2_exact({x})")

    for x in [1.0, 4.0, 16.0, 0.25, 2.0, 3.0, 9.5, 100.0, 1e-6]:
        r = vm.call("asm_rsqrsp_with_faucr", [f32_to_u32(x), faucr_ptr])
        got = u32_to_f32(r.as_u32())
        faucr = vm.read_u32(faucr_ptr)
        want = 1.0 / math.sqrt(x)
        rel_err = abs(got - want) / abs(want)
        tr.check(rel_err < 2.0**-8, f"rsqrsp_hw({x})", f"got={got} want={want} rel={rel_err}")
        tr.check_eq(faucr, 0, f"rsqrsp_hw_faucr({x})")

    # Confirm hw mode actually quantizes 1/3 to 8-bit mantissa (bits [14:0] == 0)
    r_hw3 = vm.call("asm_rcpsp_with_faucr", [f32_to_u32(3.0), faucr_ptr]).as_u32()
    tr.check_eq(r_hw3 & 0x7FFF, 0, "rcpsp_hw_8bit_mantissa_shape")

    # Toggle exact mode and verify full SP precision on 1/3
    vm.set_rcp_exact(True)
    r_ex3 = vm.call("asm_rcpsp_with_faucr", [f32_to_u32(3.0), faucr_ptr]).as_u32()
    tr.check_eq(r_ex3, f32_to_u32(1.0 / 3.0), "rcpsp_exact_mode")
    vm.set_rcp_exact(False)

    # SPRUGH7 §4.243 special cases + Table 2-24 FAUCR sticky bits for RCPSP
    rcpsp_specials = [
        ("rcpsp_+0", 0x00000000, 0x7F800000, FAUCR_DIV0 | FAUCR_INFO),
        ("rcpsp_-0", 0x80000000, 0xFF800000, FAUCR_DIV0 | FAUCR_INFO),
        ("rcpsp_+inf", 0x7F800000, 0x00000000, 0),
        ("rcpsp_-inf", 0xFF800000, 0x80000000, 0),
        ("rcpsp_qnan", 0x7FC00001, 0x7FFFFFFF, FAUCR_NAN2),
        ("rcpsp_snan", 0x7F800001, 0x7FFFFFFF, FAUCR_NAN2 | FAUCR_INVAL),
        ("rcpsp_denorm", 0x00000001, 0x7F800000, FAUCR_DEN2 | FAUCR_DIV0 | FAUCR_INFO | FAUCR_OVER | FAUCR_INEX),
        ("rcpsp_underflow_2p127", 0x7F000000, 0x00000000, FAUCR_UND | FAUCR_INEX),
    ]
    for label, xbits, want_bits, want_faucr in rcpsp_specials:
        r = vm.call("asm_rcpsp_with_faucr", [xbits, faucr_ptr])
        tr.check_eq(r.as_u32(), want_bits, f"{label}_val")
        tr.check_eq(vm.read_u32(faucr_ptr), want_faucr, f"{label}_faucr")

    # SPRUGH7 §4.248 special cases + FAUCR sticky bits for RSQRSP
    rsqrsp_specials = [
        ("rsqrsp_+0", 0x00000000, 0x7F800000, FAUCR_DIV0 | FAUCR_INFO),
        ("rsqrsp_-0", 0x80000000, 0xFF800000, FAUCR_DIV0 | FAUCR_INFO),
        ("rsqrsp_+inf", 0x7F800000, 0x00000000, 0),
        ("rsqrsp_-1", f32_to_u32(-1.0), 0x7FFFFFFF, FAUCR_INVAL),
        ("rsqrsp_-inf", 0xFF800000, 0x7FFFFFFF, FAUCR_INVAL),
        ("rsqrsp_qnan", 0x7FC00001, 0x7FFFFFFF, FAUCR_NAN2),
        ("rsqrsp_denorm", 0x00000005, 0x7F800000, FAUCR_DEN2 | FAUCR_DIV0 | FAUCR_INEX),
    ]
    for label, xbits, want_bits, want_faucr in rsqrsp_specials:
        r = vm.call("asm_rsqrsp_with_faucr", [xbits, faucr_ptr])
        tr.check_eq(r.as_u32(), want_bits, f"{label}_val")
        tr.check_eq(vm.read_u32(faucr_ptr), want_faucr, f"{label}_faucr")

    # RCPDP & RSQRDP special cases + normal accuracy
    r_dp0 = vm.call("asm_rcpdp_with_faucr", [u64(0), faucr_ptr])
    tr.check_eq(r_dp0.as_u64(), 0x7FF0000000000000, "rcpdp_+0_val")
    tr.check_eq(vm.read_u32(faucr_ptr), FAUCR_DIV0 | FAUCR_INFO, "rcpdp_+0_faucr")

    r_dpuf = vm.call("asm_rcpdp_with_faucr", [u64(0x7FE0000000000000), faucr_ptr])  # 2^1023
    tr.check_eq(r_dpuf.as_u64(), 0x0000000000000000, "rcpdp_underflow_val")
    tr.check_eq(vm.read_u32(faucr_ptr), FAUCR_UND | FAUCR_INEX, "rcpdp_underflow_faucr")

    r_rsq_neg = vm.call("asm_rsqrdp_with_faucr", [u64(f64_to_u64(-4.0)), faucr_ptr])
    tr.check_eq(r_rsq_neg.as_u64(), 0x7FFFFFFFFFFFFFFF, "rsqrdp_neg_val")
    tr.check_eq(vm.read_u32(faucr_ptr), FAUCR_INVAL, "rsqrdp_neg_faucr")

    # CMPEQSP unordered NaN sets FAUCR_UNORD | FAUCR_NAN1
    r_cmp = vm.call("asm_cmpeqsp_faucr", [0x7FC00000, f32_to_u32(1.0), faucr_ptr])
    tr.check_eq(r_cmp.as_u32(), 0, "cmpeqsp_nan_res")
    tr.check_eq(vm.read_u32(faucr_ptr), FAUCR_UNORD | FAUCR_NAN1, "cmpeqsp_nan_faucr_unord")

    # Newton-Raphson refinement starting from hardware 8-bit seed -> full IEEE SP/DP!
    for x in [0.13, 3.0, 7.25, 123.456, 0.00075]:
        got_r = vm.call("c_nr_recip_f32", [f32(x)]).as_f32()
        want_r = u32_to_f32(f32_to_u32(1.0 / x))
        ulp_r = abs(f32_to_u32(got_r) - f32_to_u32(want_r))
        tr.check(ulp_r <= 2, f"nr_recip_f32({x})", f"got={got_r} want={want_r} ulp={ulp_r}")

        got_rsq = vm.call("c_nr_rsqrt_f32", [f32(x)]).as_f32()
        want_rsq = u32_to_f32(f32_to_u32(1.0 / math.sqrt(x)))
        ulp_rsq = abs(f32_to_u32(got_rsq) - f32_to_u32(want_rsq))
        tr.check(ulp_rsq <= 2, f"nr_rsqrt_f32({x})", f"got={got_rsq} want={want_rsq} ulp={ulp_rsq}")

        got_dr = vm.call("c_nr_recip_f64", [f64(x)]).as_f64()
        tr.check(abs(got_dr - 1.0 / x) / abs(1.0 / x) < 1e-14, f"nr_recip_f64({x})")

        got_drsq = vm.call("c_nr_rsqrt_f64", [f64(x)]).as_f64()
        tr.check(abs(got_drsq - 1.0 / math.sqrt(x)) / abs(1.0 / math.sqrt(x)) < 1e-14, f"nr_rsqrt_f64({x})")

    print("  [RCP/RSQR/FAUCR] 8-bit seeds, exact toggle, all SPRUGH7 specials, FAUCR & NR convergence verified")


def test_c66x_simd_insns(vm: C6xVm, tr: TestRunner) -> None:
    out4 = IO_BASE + 0x4000
    in_a = IO_BASE + 0x4100
    in_b = IO_BASE + 0x4200

    # 1. DMPY2 / DSMPY2 / DMPYU2 / DMPYSU4
    a_h = [100, -200, 32767, -32768]
    b_h = [3, 4, -2, -32768]
    a64 = pack_u64(pack_h2(a_h[0], a_h[1]), pack_h2(a_h[2], a_h[3]))
    b64 = pack_u64(pack_h2(b_h[0], b_h[1]), pack_h2(b_h[2], b_h[3]))

    vm.call("asm_dmpy2", [u64(a64), u64(b64), out4])
    got = [s32(x) for x in vm.read_array(out4, "I", 4)]
    want = [a_h[i] * b_h[i] for i in range(4)]
    tr.check_eq(got, want, "DMPY2")

    vm.call("asm_dsmpy2", [u64(a64), u64(b64), out4])
    got = [s32(x) for x in vm.read_array(out4, "I", 4)]
    want_smpy = [0x7FFFFFFF if (a_h[i] == -32768 and b_h[i] == -32768) else (a_h[i] * b_h[i]) << 1 for i in range(4)]
    tr.check_eq(got, want_smpy, "DSMPY2")

    vm.call("asm_dmpyu2", [u64(a64), u64(b64), out4])
    got = list(vm.read_array(out4, "I", 4))
    want_u = [(a_h[i] & 0xFFFF) * (b_h[i] & 0xFFFF) for i in range(4)]
    tr.check_eq(got, want_u, "DMPYU2")

    # DMPYSU4: 8x (signed byte * unsigned byte) -> 8x int16 packed into 4 words
    sb = [-128, -1, 0, 1, 50, 127, -40, 10]
    ub = [255, 200, 100, 50, 20, 2, 10, 250]
    a_su = sum((sb[i] & 0xFF) << (8 * i) for i in range(8))
    b_su = sum((ub[i] & 0xFF) << (8 * i) for i in range(8))
    vm.call("asm_dmpysu4", [u64(a_su), u64(b_su), out4])
    got_w = list(vm.read_array(out4, "I", 4))
    want_w = [pack_h2(sb[2 * k] * ub[2 * k], sb[2 * k + 1] * ub[2 * k + 1]) for k in range(4)]
    tr.check_eq(got_w, want_w, "DMPYSU4")

    # 2. DCMPY / DCCMPY / DCMPYR1
    # Complex pairs: (re in high16, im in low16)
    # Pair 0: (10 + j20), (3 + j4); Pair 1: (-5 + j12), (7 - j2)
    c1 = pack_u64(pack_h2(20, 10), pack_h2(12, -5))
    c2 = pack_u64(pack_h2(4, 3), pack_h2(-2, 7))
    vm.call("asm_dcmpy", [u64(c1), u64(c2), out4])
    got = [s32(x) for x in vm.read_array(out4, "I", 4)]
    # SPRUGH7 DCMPY: lo word = im = a_re*b_im + a_im*b_re, hi word = re = a_re*b_re - a_im*b_im
    want_dcmpy = [10 * 4 + 20 * 3, 10 * 3 - 20 * 4, (-5) * (-2) + 12 * 7, (-5) * 7 - 12 * (-2)]
    tr.check_eq(got, want_dcmpy, "DCMPY")

    vm.call("asm_dccmpy", [u64(c1), u64(c2), out4])
    got = [s32(x) for x in vm.read_array(out4, "I", 4)]
    # DCCMPY: im = a_im*b_re - a_re*b_im, re = a_re*b_re + a_im*b_im
    want_dccmpy = [20 * 3 - 10 * 4, 10 * 3 + 20 * 4, 12 * 7 - (-5) * (-2), (-5) * 7 + 12 * (-2)]
    tr.check_eq(got, want_dccmpy, "DCCMPY")

    # DCMPYR1: rounded Q15 complex multiply (re = ((a_re*b_re - a_im*b_im) + 0x4000) >> 15)
    q1 = pack_u64(pack_h2(0x2000, 0x4000), pack_h2(-0x1000, 0x3000))
    q2 = pack_u64(pack_h2(0x1000, 0x4000), pack_h2(0x2000, 0x4000))
    r_dr1 = vm.call("asm_dcmpyr1", [u64(q1), u64(q2)]).as_u64()
    def cmpyr1_ref(w1: int, w2: int) -> int:
        ar, ai, br, bi = s16(w1 >> 16), s16(w1), s16(w2 >> 16), s16(w2)
        re = sat16(((ar * br - ai * bi) + 0x4000) >> 15)
        im = sat16(((ar * bi + ai * br) + 0x4000) >> 15)
        return pack_h2(im, re)
    want_dr1 = pack_u64(cmpyr1_ref(q1 & 0xFFFFFFFF, q2 & 0xFFFFFFFF), cmpyr1_ref(q1 >> 32, q2 >> 32))
    tr.check_eq(r_dr1, want_dr1, "DCMPYR1")

    # 3. CMPY32R1 / CCMPY32R1
    # 32-bit complex: (a_re=0x40000000, a_im=0x20000000) * (b_re=0x40000000, b_im=0x10000000)
    # In Q31: (0.5 + 0.25j) * (0.5 + 0.125j) = (0.21875 + 0.1875j)
    # = re: 0x1C000000, im: 0x18000000
    z1 = pack_u64(0x20000000, 0x40000000)
    z2 = pack_u64(0x10000000, 0x40000000)
    r_c32 = vm.call("asm_cmpy32r1", [u64(z1), u64(z2)]).as_u64()
    tr.check_eq(r_c32, pack_u64(0x18000000, 0x1C000000), "CMPY32R1")
    # Conjugate: (0.5 + 0.25j) * (0.5 - 0.125j) = (0.28125 + 0.0625j)
    r_cc32 = vm.call("asm_ccmpy32r1", [u64(z1), u64(z2)]).as_u64()
    tr.check_eq(r_cc32, pack_u64(0x08000000, 0x24000000), "CCMPY32R1")

    # 4. QMPY32 & QMPYSP
    qa = [10, -20, 300, -4000]
    qb = [5, 6, -7, -8]
    vm.write_array(in_a, "i", qa)
    vm.write_array(in_b, "i", qb)
    vm.call("asm_qmpy32", [in_a, in_b, out4])
    got = [s32(x) for x in vm.read_array(out4, "I", 4)]
    tr.check_eq(got, [qa[i] * qb[i] for i in range(4)], "QMPY32")

    qfa = [1.5, -2.25, 3.5, 0.125]
    qfb = [4.0, 2.0, -2.0, 8.0]
    vm.write_array(in_a, "f", qfa)
    vm.write_array(in_b, "f", qfb)
    vm.call("asm_qmpysp", [in_a, in_b, out4])
    got_f = list(vm.read_array(out4, "f", 4))
    tr.check_eq(got_f, [qfa[i] * qfb[i] for i in range(4)], "QMPYSP")

    # 5. CMPYSP: four single-precision cross products (SPRUGH7 §4.55)
    fa = pack_u64(f32_to_u32(2.0), f32_to_u32(3.0))   # a0=2.0, a1=3.0
    fb = pack_u64(f32_to_u32(5.0), f32_to_u32(7.0))   # b0=5.0, b1=7.0
    vm.call("asm_cmpysp", [u64(fa), u64(fb), out4])
    got_cf = list(vm.read_array(out4, "f", 4))
    tr.check_eq(sorted(abs(x) for x in got_cf), [10.0, 14.0, 15.0, 21.0], "CMPYSP_products")

    # 6. CMATMPY & CMATMPYR1: 1x2 complex vector * 2x2 complex matrix
    # vec = [v0=(2+j1), v1=(3-j1)]
    # mat = [m00=(1+j2), m01=(0+j1), m10=(2+j0), m11=(1-j1)]
    vec = pack_u64(pack_h2(1, 2), pack_h2(-1, 3))
    mat = [pack_h2(2, 1), pack_h2(1, 0), pack_h2(0, 2), pack_h2(-1, 1)]
    vm.write_array(in_b, "I", mat)
    vm.call("asm_cmatmpy", [u64(vec), in_b, out4])
    got_cm = [s32(x) for x in vm.read_array(out4, "I", 4)]
    # col0 = v0*m00 + v1*m10 = (2+j1)*(1+j2) + (3-j1)*(2+j0) = (0+j5) + (6-j2) = 6 + j3
    # col1 = v0*m01 + v1*m11 = (2+j1)*(0+j1) + (3-j1)*(1-j1) = (-1+j2) + (2-j4) = 1 - j2
    # SPRUGH7 CMATMPY: col0 = (im=3, re=6), col1 = (im=-2, re=1)
    tr.check_eq(got_cm, [3, 6, -2, 1], "CMATMPY")

    # CMATMPYR1 on scaled Q15 values
    vec_q = pack_u64(pack_h2(0, 0x4000), pack_h2(0, 0x4000))  # [0.5, 0.5]
    mat_q = [pack_h2(0, 0x4000), pack_h2(0x2000, 0), pack_h2(0, 0x2000), pack_h2(0, 0x4000)]
    vm.write_array(in_b, "I", mat_q)
    vm.call("asm_cmatmpyr1", [u64(vec_q), in_b, out4])
    got_cmr1 = list(vm.read_array(out4, "I", 2))
    # col0 = 0.5*0.5 + 0.5*0.25 = 0.375 -> 0x3000 (im=0)
    # col1 = 0.5*0.25j + 0.5*0.5 = 0.25 + 0.125j -> re=0x2000, im=0x1000
    tr.check_eq(got_cmr1, [pack_h2(0, 0x3000), pack_h2(0x1000, 0x2000)], "CMATMPYR1")

    # 7. Dual shifts: DSHL2, DSHR, DSHR2, DSHRU, DSHRU2
    sh_in = pack_u64(0x1234FEDC, 0x80000010)
    r = vm.call("asm_dshl2", [u64(sh_in), 4]).as_u64()
    tr.check_eq(r, pack_u64(0x2340EDC0, 0x00000100), "DSHL2")

    r = vm.call("asm_dshr", [u64(pack_u64(0xFFFFFFF0, 0x00000100)), 4]).as_u64()
    tr.check_eq(r, pack_u64(0xFFFFFFFF, 0x00000010), "DSHR")

    r = vm.call("asm_dshru", [u64(pack_u64(0xFFFFFFF0, 0x80000100)), 4]).as_u64()
    tr.check_eq(r, pack_u64(0x0FFFFFFF, 0x08000010), "DSHRU")

    r = vm.call("asm_dshr2", [u64(pack_u64(0xFFF00040, 0x80000100)), 4]).as_u64()
    tr.check_eq(r, pack_u64(0xFFFF0004, 0xF8000010), "DSHR2")

    r = vm.call("asm_dshru2", [u64(pack_u64(0xFFF00040, 0x80000100)), 4]).as_u64()
    tr.check_eq(r, pack_u64(0x0FFF0004, 0x08000010), "DSHRU2")

    # 8. DADD2, DSUB2, DSSUB2, DAVG2, DAVGU4, DAVGNRU4, DMAX2, DMIN2, DMAXU4, DMINU4
    p1 = pack_u64(pack_h2(100, -30000), pack_h2(30000, -100))
    p2 = pack_u64(pack_h2(50, 10000), pack_h2(-10000, 200))
    tr.check_eq(
        vm.call("asm_dadd2", [u64(p1), u64(p2)]).as_u64(),
        pack_u64(pack_h2(150, -20000), pack_h2(20000, 100)),
        "DADD2",
    )
    tr.check_eq(
        vm.call("asm_dsub2", [u64(p1), u64(p2)]).as_u64(),
        pack_u64(pack_h2(50, (-40000) & 0xFFFF), pack_h2(40000 & 0xFFFF, -300)),
        "DSUB2",
    )
    tr.check_eq(
        vm.call("asm_dssub2", [u64(p1), u64(p2)]).as_u64(),
        pack_u64(pack_h2(50, -32768), pack_h2(32767, -300)),
        "DSSUB2",
    )
    tr.check_eq(
        vm.call("asm_davg2", [u64(pack_u64(pack_h2(10, -10), pack_h2(3, 5))),
                              u64(pack_u64(pack_h2(20, -20), pack_h2(4, 6)))]).as_u64(),
        pack_u64(pack_h2(15, -15), pack_h2(4, 6)),
        "DAVG2",
    )
    tr.check_eq(
        vm.call("asm_davgu4", [u64(0x0102030405060708), u64(0x0203040506070809)]).as_u64(),
        0x0203040506070809,
        "DAVGU4",
    )
    tr.check_eq(
        vm.call("asm_davgnru4", [u64(0x0102030405060708), u64(0x0203040506070809)]).as_u64(),
        0x0102030405060708,
        "DAVGNRU4",
    )
    tr.check_eq(
        vm.call("asm_dmax2", [u64(p1), u64(p2)]).as_u64(),
        pack_u64(pack_h2(100, 10000), pack_h2(30000, 200)),
        "DMAX2",
    )
    tr.check_eq(
        vm.call("asm_dmin2", [u64(p1), u64(p2)]).as_u64(),
        pack_u64(pack_h2(50, -30000), pack_h2(-10000, -100)),
        "DMIN2",
    )
    tr.check_eq(
        vm.call("asm_dmaxu4", [u64(0x10F0208030704060), u64(0x208010F040603070)]).as_u64(),
        0x20F020F040704070,
        "DMAXU4",
    )
    tr.check_eq(
        vm.call("asm_dminu4", [u64(0x10F0208030704060), u64(0x208010F040603070)]).as_u64(),
        0x1080108030603060,
        "DMINU4",
    )

    # 9. DCMPEQ2, DCMPEQ4, DCMPGTU4, DAPYS2
    tr.check_eq(
        vm.call("asm_dcmpeq2", [u64(0x0001000200030004), u64(0x0001999900039999)]).as_u32(),
        0b1010,
        "DCMPEQ2",
    )
    tr.check_eq(
        vm.call("asm_dcmpeq4", [u64(0x1122334455667788), u64(0x1100330055007788)]).as_u32(),
        0b10101011,
        "DCMPEQ4",
    )
    tr.check_eq(
        vm.call("asm_dcmpgtu4", [u64(0xFF00800102030405), u64(0xFE01800001040305)]).as_u32(),
        0b10011010,
        "DCMPGTU4",
    )
    # DAPYS2: apply sign of src1 halfwords to src2 halfwords
    tr.check_eq(
        vm.call("asm_dapys2", [u64(pack_u64(pack_h2(-1, 5), pack_h2(-10, 0))),
                               u64(pack_u64(pack_h2(100, -200), pack_h2(-32768, 42)))]).as_u64(),
        pack_u64(pack_h2(-100, -200), pack_h2(32767, 42)),
        "DAPYS2",
    )

    # 10. Pack / Unpack / Expand / DSPINTH
    pk1 = 0x1111222233334444
    pk2 = 0x5555666677778888
    tr.check_eq(vm.call("asm_dpackh2", [u64(pk1), u64(pk2)]).as_u64(), 0x1111555533337777, "DPACKH2")
    tr.check_eq(vm.call("asm_dpackl2", [u64(pk1), u64(pk2)]).as_u64(), 0x2222666644448888, "DPACKL2")
    tr.check_eq(vm.call("asm_dpackhl2", [u64(pk1), u64(pk2)]).as_u64(), 0x1111666633338888, "DPACKHL2")
    tr.check_eq(vm.call("asm_dpacklh2", [u64(pk1), u64(pk2)]).as_u64(), 0x2222555544447777, "DPACKLH2")
    tr.check_eq(
        vm.call("asm_dpackh4", [u64(0xA1B2C3D411223344), u64(0xE5F6071855667788)]).as_u64(),
        0xA1C3E50711335577,
        "DPACKH4",
    )
    tr.check_eq(
        vm.call("asm_dpacklh4", [0x11223344, 0x55667788]).as_u64(),
        pack_u64(0x22446688, 0x11335577),
        "DPACKLH4",
    )
    tr.check_eq(
        vm.call("asm_dspacku4", [u64(pack_u64(pack_h2(300, -5), pack_h2(10, 255))),
                                 u64(pack_u64(pack_h2(0, 128), pack_h2(-1, 500)))]).as_u64(),
        pack_u64(0x00FF8000, 0xFF0AFF00),
        "DSPACKU4",
    )
    tr.check_eq(
        vm.call("asm_dspinth", [u64(pack_u64(f32_to_u32(123.4), f32_to_u32(-40000.0)))]).as_u32(),
        pack_h2(123, -32768),
        "DSPINTH",
    )
    tr.check_eq(vm.call("asm_dxpnd2", [0b1010]).as_u64(), 0xFFFF0000FFFF0000, "DXPND2")
    tr.check_eq(vm.call("asm_dxpnd4", [0b10100101]).as_u64(), 0xFF00FF0000FF00FF, "DXPND4")
    tr.check_eq(vm.call("asm_unpkbu4", [0xAABBCCDD]).as_u64(), 0x00AA00BB00CC00DD, "UNPKBU4")
    tr.check_eq(vm.call("asm_unpkhu2", [0x80017FFF]).as_u64(), 0x0000800100007FFF, "UNPKHU2")

    # 11. Complex rotations: CROT90 (hi=sat(-lo), lo=hi), CROT270 (hi=lo, lo=sat(-hi))
    tr.check_eq(vm.call("asm_crot90", [pack_h2(100, 200)]).as_u32(), pack_h2(200, -100), "CROT90")
    tr.check_eq(vm.call("asm_crot90", [pack_h2(-32768, 200)]).as_u32(), pack_h2(200, 32767), "CROT90_sat")
    tr.check_eq(vm.call("asm_crot270", [pack_h2(100, 200)]).as_u32(), pack_h2(-200, 100), "CROT270")
    tr.check_eq(
        vm.call("asm_dcrot90", [u64(pack_u64(pack_h2(10, 20), pack_h2(-30, 40)))]).as_u64(),
        pack_u64(pack_h2(20, -10), pack_h2(40, 30)),
        "DCROT90",
    )
    tr.check_eq(
        vm.call("asm_dcrot270", [u64(pack_u64(pack_h2(10, 20), pack_h2(-30, 40)))]).as_u64(),
        pack_u64(pack_h2(-20, 10), pack_h2(-40, -30)),
        "DCROT270",
    )

    # 12. DOTP4H / DOTPSU4H
    d1 = pack_u64(pack_h2(10, -20), pack_h2(30, -40))
    d2 = pack_u64(pack_h2(2, 3), pack_h2(4, 5))
    tr.check_eq(vm.call("asm_dotp4h", [u64(d1), u64(d2)]).as_i32(), 10 * 2 - 20 * 3 + 30 * 4 - 40 * 5, "DOTP4H")
    d2u = pack_u64(pack_h2(1, 2), pack_h2(0x8000, 1))
    tr.check_eq(
        vm.call("asm_dotpsu4h", [u64(d1), u64(d2u)]).as_i32(),
        10 * 1 - 20 * 2 + 30 * 0x8000 - 40 * 1,
        "DOTPSU4H",
    )

    # 13. Dual FP: DADDSP, DSUBSP, DMPYSP
    fp1 = pack_u64(f32_to_u32(1.5), f32_to_u32(-4.25))
    fp2 = pack_u64(f32_to_u32(2.25), f32_to_u32(0.5))
    tr.check_eq(
        vm.call("asm_daddsp", [u64(fp1), u64(fp2)]).as_u64(),
        pack_u64(f32_to_u32(3.75), f32_to_u32(-3.75)),
        "DADDSP",
    )
    tr.check_eq(
        vm.call("asm_dsubsp", [u64(fp1), u64(fp2)]).as_u64(),
        pack_u64(f32_to_u32(-0.75), f32_to_u32(-4.75)),
        "DSUBSP",
    )
    tr.check_eq(
        vm.call("asm_dmpysp", [u64(fp1), u64(fp2)]).as_u64(),
        pack_u64(f32_to_u32(3.375), f32_to_u32(-2.125)),
        "DMPYSP",
    )
    print("  [SIMD] 40+ C66x SIMD / complex / vector / quad-reg instructions verified")


def test_compiler_and_vm_features(vm: C6xVm, tr: TestRunner) -> None:
    # 1. Initialized globals (DP / __TI_STATIC_BASE verification)
    r_g = vm.call("c_check_globals", [0x12345678])
    tr.check_eq(r_g.as_u32(), (0xCAFEBABE ^ 0x12345678) + 125, "c_check_globals_dp")

    # 2. SPLOOP float dot product
    n = 64
    pa = IO_BASE + 0x5000
    pb = IO_BASE + 0x5400
    va = [math.sin(i * 0.37) for i in range(n)]
    vb = [math.cos(i * 0.21) for i in range(n)]
    vm.write_array(pa, "f", va)
    vm.write_array(pb, "f", vb)
    r_dot = vm.call("c_sploop_dot_f32", [pa, pb, n])
    ref_dot = sum(u32_to_f32(f32_to_u32(a)) * u32_to_f32(f32_to_u32(b)) for a, b in zip(va, vb))
    tr.check(abs(r_dot.as_f32() - ref_dot) < 1e-5, "c_sploop_dot_f32", f"got={r_dot.as_f32()} want={ref_dot}")
    tr.check(r_dot.sploops >= 1, "c_sploop_triggered", f"sploops={r_dot.sploops}")

    # 3. int16 FIR filter (bit-exact)
    nx, nh = 32, 16
    px = IO_BASE + 0x6000
    ph = IO_BASE + 0x6200
    py = IO_BASE + 0x6400
    vx = [((i * 137 + 19) % 500) - 250 for i in range(nx + nh)]
    vh = [((k * 73 - 41) % 200) - 100 for k in range(nh)]
    vm.write_array(px, "h", vx)
    vm.write_array(ph, "h", vh)
    r_fir = vm.call("c_sploop_fir_i16", [px, ph, py, nx, nh])
    got_y = list(vm.read_array(py, "i", nx))
    want_y = [sum(vx[i + k] * vh[k] for k in range(nh)) for i in range(nx)]
    tr.check_eq(got_y, want_y, "c_sploop_fir_i16")

    # 4. 4x4 matrix multiply
    pA, pB, pC = IO_BASE + 0x7000, IO_BASE + 0x7100, IO_BASE + 0x7200
    mA = [float((i * 3 - 7) * 0.5) for i in range(16)]
    mB = [float(((i * 5 + 2) % 11 - 5) * 0.25) for i in range(16)]
    vm.write_array(pA, "f", mA)
    vm.write_array(pB, "f", mB)
    vm.call("c_matmul4x4", [pA, pB, pC])
    got_C = list(vm.read_array(pC, "f", 16))
    want_C = [sum(mA[r * 4 + k] * mB[k * 4 + c] for k in range(4)) for r in range(4) for c in range(4)]
    max_err = max(abs(a - b) for a, b in zip(got_C, want_C))
    tr.check(max_err < 1e-6, "c_matmul4x4", f"max_err={max_err}")

    # 5. rts6600_elf.lib transcendental & division math
    pout = IO_BASE + 0x8000
    x, y = 1.2345, -2.3456
    r_math = vm.call("c_rts_math_suite", [f32(x), f32(y), pout])
    got_m = list(vm.read_array(pout, "f", 8))
    want_m = [
        math.sin(x), math.cos(x), math.atan2(y, x), math.hypot(x, y),
        math.log(abs(x) + 1.0), math.exp(y * 0.25), x / y, math.fmod(x * 10.0, y),
    ]
    for idx, (gm, wm) in enumerate(zip(got_m, want_m)):
        tr.check(abs(gm - wm) < 1e-5, f"rts6600_math[{idx}]", f"got={gm} want={wm}")

    # 6. 64-bit integer arithmetic
    a64, b64, sh = 0x123456789ABCDEF0, 0x0000000100000007, 5
    p = (a64 * b64) & 0xFFFFFFFFFFFFFFFF
    q = a64 // b64
    want_i64 = (((p >> (sh & 31)) ^ ((q << (sh & 7)) & 0xFFFFFFFFFFFFFFFF)) + ((a64 - b64) & 0xFFFFFFFFFFFFFFFF)) & 0xFFFFFFFFFFFFFFFF
    got_i64 = vm.call("c_i64_ops", [u64(a64), u64(b64), sh]).as_u64()
    tr.check_eq(got_i64, want_i64, "c_i64_ops")

    # 7. 12-argument EABI stack args
    args12 = [3, -5, 7, 11, -13, 17, 19, -23, 29, 31, -37, 41]
    want12 = sum(v * (i + 1) for i, v in enumerate(args12))
    got12 = vm.call("c_twelve_args", args12).as_i32()
    tr.check_eq(got12, want12, "c_twelve_args_eabi_stack")

    # 8. Write watchpoint + packet trace + snapshot/restore
    wbuf = IO_BASE + 0x9000
    writes: List[Tuple[int, int, int]] = []
    vm.watch_writes(wbuf, wbuf + 15, lambda _v, a, val, sz: writes.append((a, val, sz)))
    trace_pcs: List[int] = []
    vm.set_trace(lambda _v, pc: trace_pcs.append(pc))
    vm.call("c_write_pattern", [wbuf, 4, 0x1000])
    vm.watch_writes(0, 0, None)
    vm.set_trace(None)
    tr.check_eq(len(writes), 4, "watch_writes_count")
    tr.check(len(trace_pcs) >= 4, "trace_callback_count", f"pcs={len(trace_pcs)}")

    # Snapshot / restore
    vm.write_u32(wbuf, 0xDEADBEEF)
    snap = vm.snapshot()
    vm.write_u32(wbuf, 0x00000000)
    vm.restore(snap)
    tr.check_eq(vm.read_u32(wbuf), 0xDEADBEEF, "snapshot_restore_ram")

    print(
        f"  [C99/VM] SPLOOP dot ({r_dot.cycles} cyc, sploops={r_dot.sploops}), "
        f"FIR ({r_fir.cycles} cyc), rts6600 math ({r_math.cycles} cyc), "
        f"12-arg EABI, watch/trace/snapshot verified"
    )


def test_c66x_jit_parity(vm: C6xVm, tr: TestRunner) -> None:
    io = vm.io_base + 0x10000
    n = 256
    va = [math.sin(i * 0.13) for i in range(n)]
    vb = [math.cos(i * 0.19) for i in range(n)]
    vm.write_array(io, "f", va)
    vm.write_array(io + 0x800, "f", vb)
    ref = vm.call("c_sploop_dot_f32", [io, io + 0x800, n])

    vm.jit_profile_start()
    for _ in range(8):
        vm.call("c_sploop_dot_f32", [io, io + 0x800, n])
    with tempfile.TemporaryDirectory(prefix="c66x_jit_") as jdir:
        try:
            vm.jit_compile_hot(jdir, min_hits=4, cold=2, kmin=4, lmin=4)
        except RuntimeError as exc:
            if "USE_GLIB=1" in str(exc):
                print("  [C66x C-JIT parity]          SKIP (built with USE_GLIB=0)")
                return
            raise
        jit = vm.call("c_sploop_dot_f32", [io, io + 0x800, n])
        tr.check_eq(jit.a4, ref.a4, "c66x_jit_dot_bits")
        tr.check_eq(jit.cycles, ref.cycles, "c66x_jit_dot_cycles")
        tr.check(vm.jit_cycles() > 0, "c66x_jit_ran_compiled", vm.jit_report())
        print(f"  [C66x C-JIT parity]          0-byte & 0-cycle exact | {vm.jit_report()}")


def main() -> int:
    print("=== TMS320C66x ISA, Pipeline, SPLOOP Reload & C-JIT Tests ===")
    cgt_env = os.environ.get("TI_CGT_C6000")
    if not cgt_env or not (Path(cgt_env) / "bin" / "cl6x").exists():
        print("SKIP: set TI_CGT_C6000=/path/to/ti-cgt-c6000_8.3.x to run C66x CGT suite")
        return 0

    elf = compile_c66x_elf(Path(cgt_env))
    tr = TestRunner()
    rel_suite = Suite()
    with C6xVm() as vm:
        syms = vm.load_elf(elf)
        tr.check_eq(vm.get_isa(), C6xIsa.C66X, "elf_auto_isa_c66x")
        csr = vm.call("asm_read_csr", []).as_u32()
        tr.check_eq(csr >> 24, 0x15, "c66x_csr_cpu_id_0x15")
        print(f"Loaded {elf.name}: {len(syms)} symbols, __TI_STATIC_BASE=0x{vm.static_base:08X}")
        test_mfence(vm, tr)
        test_amr_circular(vm, tr)
        test_rcp_rsqr_faucr(vm, tr)
        test_c66x_simd_insns(vm, tr)
        test_compiler_and_vm_features(vm, tr)
        verify_reload_suite(vm, rel_suite, "C66x")
        test_c66x_jit_parity(vm, tr)

    passed = tr.passed + rel_suite.passed
    failed = tr.failed + rel_suite.failed
    print(f"=== C66x Result: {passed} passed, {failed} failed ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
