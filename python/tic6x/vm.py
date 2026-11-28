#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 kojimako.
"""ctypes wrapper (`C6xVm`) for libc6x (TMS320C66x / C674x / C64x+)."""
from __future__ import annotations

import ctypes
import hashlib
import os
import struct
import subprocess
import sys
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

# ---------------------------------------------------------------------------
# Architectural constants (SPRUGH7 / SPRUFE8 / SPRU732 / TI C6000 EABI)
# ---------------------------------------------------------------------------

# General-purpose registers: A0..A31 = 0..31, B0..B31 = 32..63
A0, A1, A2, A3, A4, A5, A6, A7 = range(0, 8)
A8, A9, A10, A11, A12, A13, A14, A15 = range(8, 16)
A16, A17, A18, A19, A20, A21, A22, A23 = range(16, 24)
A24, A25, A26, A27, A28, A29, A30, A31 = range(24, 32)

B0, B1, B2, B3, B4, B5, B6, B7 = range(32, 40)
B8, B9, B10, B11, B12, B13, B14, B15 = range(40, 48)
B16, B17, B18, B19, B20, B21, B22, B23 = range(48, 56)
B24, B25, B26, B27, B28, B29, B30, B31 = range(56, 64)

REG_NAMES: List[str] = [f"A{i}" for i in range(32)] + [f"B{i}" for i in range(32)]

# EABI argument register slots (SPRABI2 Table 2): (lo_reg, hi_reg)
EABI_ARG_SLOTS: List[Tuple[int, int]] = [
    (A4, A5),
    (B4, B5),
    (A6, A7),
    (B6, B7),
    (A8, A9),
    (B8, B9),
    (A10, A11),
    (B10, B11),
    (A12, A13),
    (B12, B13),
]

# Control register crlo IDs (core/c6x_core_int.h)
CR_AMR = 0x00
CR_CSR = 0x01
CR_IFR = 0x02
CR_ICR = 0x03
CR_IER = 0x04
CR_ISTP = 0x05
CR_IRP = 0x06
CR_NRP = 0x07
CR_TSCL = 0x0A
CR_TSCH = 0x0B
CR_ILC = 0x0D
CR_RILC = 0x0E
CR_REP = 0x0F
CR_PCE1 = 0x10
CR_DNUM = 0x11
CR_FADCR = 0x12
CR_FAUCR = 0x13
CR_FMCR = 0x14
CR_SSR = 0x15
CR_GPLYA = 0x16
CR_GPLYB = 0x17
CR_GFPGFR = 0x18
CR_TSR = 0x1A
CR_ITSR = 0x1B
CR_NTSR = 0x1C
CR_EFR = 0x1D
CR_IERR = 0x1F

# FAUCR sticky flags (SPRUGH7 Table 2-24): S1 in bits 0..10, S2 in bits 16..26
FAUCR_NAN1 = 1 << 0
FAUCR_NAN2 = 1 << 1
FAUCR_DEN1 = 1 << 2
FAUCR_DEN2 = 1 << 3
FAUCR_INVAL = 1 << 4
FAUCR_INFO = 1 << 5
FAUCR_OVER = 1 << 6
FAUCR_INEX = 1 << 7
FAUCR_UND = 1 << 8
FAUCR_UNORD = 1 << 9
FAUCR_DIV0 = 1 << 10

ARENA_BASE = 0xF0000000
RET_SENTINEL = ARENA_BASE + 0x100
DEFAULT_STACK_TOP = ARENA_BASE + 0x100000  # ~1 MB descending stack
IO_BASE = ARENA_BASE + 0x120000            # ~2.875 MB IO staging area

# Default C66x (AWR2944 / AM2732-compatible) memory map (5 of 8 max regions)
DEFAULT_REGIONS: List[Tuple[int, int, str]] = [
    (0x00800000, 0x00100000, "DSS_L2"),   # 1 MB L2 SRAM
    (0x00E00000, 0x00008000, "DSS_L1P"),  # 32 KB L1P SRAM
    (0x00F00000, 0x00008000, "DSS_L1D"),  # 32 KB L1D SRAM
    (0x88000000, 0x00400000, "DSS_L3"),   # 4 MB L3 workspace
    (ARENA_BASE, 0x00400000, "ARENA"),    # 4 MB sentinel / stack / IO buffer
]


class C6xIsa(IntEnum):
    C66X = 0
    C674X = 1
    C64XP = 2


# Built-in SoC memory map + ISA presets: name -> (C6xIsa, arena_base, regions)
SOC_PROFILES: Dict[str, Tuple[C6xIsa, int, List[Tuple[int, int, str]]]] = {
    "c66x": (C6xIsa.C66X, ARENA_BASE, DEFAULT_REGIONS),
    "awr2944": (C6xIsa.C66X, ARENA_BASE, DEFAULT_REGIONS),
    "am2732": (C6xIsa.C66X, ARENA_BASE, DEFAULT_REGIONS),
    "c674x": (
        C6xIsa.C674X,
        ARENA_BASE,
        [
            (0x00800000, 0x00100000, "L2"),       # 1 MB L2 SRAM
            (0x00E00000, 0x00008000, "L1P"),      # 32 KB L1P
            (0x00F00000, 0x00008000, "L1D"),      # 32 KB L1D
            (0x20000000, 0x00200000, "DSS_L3"),   # 2 MB L3 (AWR1642/1843/IWR6843 compatible)
            (0x80000000, 0x00400000, "SHRAM"),    # 4 MB shared/DDR staging
            (ARENA_BASE, 0x00400000, "ARENA"),    # 4 MB sentinel / stack / IO buffer
        ],
    ),
    "awr1843": (
        C6xIsa.C674X,
        ARENA_BASE,
        [
            (0x00800000, 0x00080000, "DSS_L2"),   # 512 KB L2 SRAM
            (0x00E00000, 0x00008000, "DSS_L1P"),  # 32 KB L1P
            (0x00F00000, 0x00008000, "DSS_L1D"),  # 32 KB L1D
            (0x20000000, 0x00100000, "DSS_L3"),   # 1 MB L3
            (0x21080000, 0x00008000, "HSRAM"),    # 32 KB HSRAM
            (ARENA_BASE, 0x00400000, "ARENA"),    # 4 MB sentinel / stack / IO buffer
        ],
    ),
    "c6748": (
        C6xIsa.C674X,
        ARENA_BASE,
        [
            (0x00800000, 0x00040000, "L2"),       # 256 KB L2 SRAM
            (0x00E00000, 0x00008000, "L1P"),      # 32 KB L1P
            (0x00F00000, 0x00008000, "L1D"),      # 32 KB L1D
            (0x80000000, 0x00020000, "SHRAM"),    # 128 KB shared RAM
            (0xC0000000, 0x01000000, "DDR"),      # 16 MB DDR2/mDDR
            (ARENA_BASE, 0x00400000, "ARENA"),    # 4 MB sentinel / stack / IO buffer
        ],
    ),
    "c64x+": (
        C6xIsa.C64XP,
        ARENA_BASE,
        [
            (0x00800000, 0x00200000, "L2"),       # 2 MB L2 SRAM (C6455-class)
            (0x00E00000, 0x00008000, "L1P"),      # 32 KB L1P
            (0x00F00000, 0x00008000, "L1D"),      # 32 KB L1D
            (0xE0000000, 0x01000000, "DDR"),      # 16 MB DDR2
            (ARENA_BASE, 0x00400000, "ARENA"),    # 4 MB sentinel / stack / IO buffer
        ],
    ),
}
SOC_PROFILES["iwr6843"] = SOC_PROFILES["awr1843"]
SOC_PROFILES["awr1642"] = SOC_PROFILES["awr1843"]
SOC_PROFILES["omapl138"] = SOC_PROFILES["c6748"]
SOC_PROFILES["c64xp"] = SOC_PROFILES["c64x+"]
SOC_PROFILES["c6455"] = SOC_PROFILES["c64x+"]


class StopReason(IntEnum):
    BUDGET = 0
    IDLE = 1
    UNDEF = 2
    HOOK = 3
    FAULT = 4


# ---------------------------------------------------------------------------
# Typed argument wrappers for C6xVm.call()
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _TypedArg:
    kind: str
    value: Any


def f32(val: float) -> _TypedArg:
    """Explicit 32-bit IEEE-754 single-precision float argument."""
    return _TypedArg("f32", float(val))


def f64(val: float) -> _TypedArg:
    """Explicit 64-bit IEEE-754 double-precision argument (even:odd reg pair)."""
    return _TypedArg("f64", float(val))


def u64(val: int) -> _TypedArg:
    """Explicit 64-bit unsigned integer argument (even:odd reg pair)."""
    return _TypedArg("u64", int(val) & 0xFFFFFFFFFFFFFFFF)


def i64(val: int) -> _TypedArg:
    """Explicit 64-bit signed integer argument (even:odd reg pair)."""
    return _TypedArg("u64", int(val) & 0xFFFFFFFFFFFFFFFF)


# ---------------------------------------------------------------------------
# ctypes bindings matching core/c6x.h
# ---------------------------------------------------------------------------

_BUS_READ_CB = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint)
_BUS_WRITE_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint)
_HOOK_CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
_WATCH_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint)
_TRACE_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)


class _C6xBus(ctypes.Structure):
    _fields_ = [
        ("opaque", ctypes.c_void_p),
        ("read", _BUS_READ_CB),
        ("write", _BUS_WRITE_CB),
    ]


class C6xStats(ctypes.Structure):
    _fields_ = [
        ("cycles", ctypes.c_uint64),
        ("packets", ctypes.c_uint64),
        ("insns", ctypes.c_uint64),
        ("stalls", ctypes.c_uint64),
        ("interrupts", ctypes.c_uint64),
        ("sploops", ctypes.c_uint64),
        ("decodes", ctypes.c_uint64),
        ("irq_wait_branch", ctypes.c_uint64),
        ("irq_wait_sploop", ctypes.c_uint64),
        ("irq_edges", ctypes.c_uint32 * 16),
    ]


@dataclass
class CallResult:
    a4: int
    a5: int
    cycles: int
    packets: int
    insns: int
    stalls: int
    sploops: int
    stop: StopReason

    def as_u32(self) -> int:
        return self.a4 & 0xFFFFFFFF

    def as_i32(self) -> int:
        v = self.a4 & 0xFFFFFFFF
        return v - 0x100000000 if v >= 0x80000000 else v

    def as_u64(self) -> int:
        return ((self.a5 & 0xFFFFFFFF) << 32) | (self.a4 & 0xFFFFFFFF)

    def as_i64(self) -> int:
        v = self.as_u64()
        return v - (1 << 64) if v >= (1 << 63) else v

    def as_f32(self) -> float:
        return struct.unpack("<f", struct.pack("<I", self.a4 & 0xFFFFFFFF))[0]

    def as_f64(self) -> float:
        return struct.unpack("<d", struct.pack("<II", self.a4 & 0xFFFFFFFF, self.a5 & 0xFFFFFFFF))[0]


class C6xTrapError(RuntimeError):
    """Raised when emulated execution stops unexpectedly (UNDEF/FAULT/BUDGET)."""

    def __init__(self, message: str, stop: StopReason, pc: int, trap_pc: int) -> None:
        super().__init__(message)
        self.stop = stop
        self.pc = pc
        self.trap_pc = trap_pc


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _default_lib_path() -> Path:
    env_lib = os.environ.get("TIC6X_LIB")
    if env_lib:
        p = Path(env_lib)
        if p.exists():
            return p
    root = _repo_root()
    for cand in (root / "build" / "libc6x.so", root / "build" / "libc6x.dylib"):
        if cand.exists():
            return cand
    raise FileNotFoundError(
        f"libc6x shared library not found under {root / 'build'}; run `make` first or set TIC6X_LIB."
    )


def _bind_lib(lib_path: Path) -> ctypes.CDLL:
    lib = ctypes.CDLL(str(lib_path))

    lib.c6x_new.argtypes = [ctypes.POINTER(_C6xBus)]
    lib.c6x_new.restype = ctypes.c_void_p

    lib.c6x_free.argtypes = [ctypes.c_void_p]
    lib.c6x_free.restype = None

    lib.c6x_map_ram.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    lib.c6x_map_ram.restype = None

    lib.c6x_reset.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.c6x_reset.restype = None

    lib.c6x_step.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_uint64)]
    lib.c6x_step.restype = ctypes.c_int

    lib.c6x_set_irq.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.c6x_set_irq.restype = None

    lib.c6x_hook_pc.argtypes = [ctypes.c_void_p, ctypes.c_uint32, _HOOK_CB, ctypes.c_void_p]
    lib.c6x_hook_pc.restype = None

    lib.c6x_unhook_pc.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.c6x_unhook_pc.restype = None

    lib.c6x_get_pc.argtypes = [ctypes.c_void_p]
    lib.c6x_get_pc.restype = ctypes.c_uint32

    lib.c6x_set_pc.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.c6x_set_pc.restype = None

    lib.c6x_get_reg.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    lib.c6x_get_reg.restype = ctypes.c_uint32

    lib.c6x_set_reg.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint32]
    lib.c6x_set_reg.restype = None

    lib.c6x_get_creg.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    lib.c6x_get_creg.restype = ctypes.c_uint32

    lib.c6x_set_creg.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint32]
    lib.c6x_set_creg.restype = None

    lib.c6x_trap_pc.argtypes = [ctypes.c_void_p]
    lib.c6x_trap_pc.restype = ctypes.c_uint32

    lib.c6x_get_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(C6xStats)]
    lib.c6x_get_stats.restype = None

    lib.c6x_get_cycle.argtypes = [ctypes.c_void_p]
    lib.c6x_get_cycle.restype = ctypes.c_uint64

    lib.c6x_get_exec_pc.argtypes = [ctypes.c_void_p]
    lib.c6x_get_exec_pc.restype = ctypes.c_uint32

    lib.c6x_watch_writes.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, _WATCH_CB, ctypes.c_void_p]
    lib.c6x_watch_writes.restype = None

    lib.c6x_invalidate.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    lib.c6x_invalidate.restype = None

    lib.c6x_skip_cycles.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
    lib.c6x_skip_cycles.restype = None

    lib.c6x_quiet.argtypes = [ctypes.c_void_p]
    lib.c6x_quiet.restype = ctypes.c_int

    lib.c6x_save.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.c6x_save.restype = ctypes.c_size_t

    lib.c6x_load.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.c6x_load.restype = None

    lib.c6x_set_trace.argtypes = [ctypes.c_void_p, _TRACE_CB, ctypes.c_void_p]
    lib.c6x_set_trace.restype = None

    lib.c6x_disasm_at.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t]
    lib.c6x_disasm_at.restype = ctypes.c_int

    lib.c6x_mem_read_dbg.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint]
    lib.c6x_mem_read_dbg.restype = ctypes.c_uint32

    lib.c6x_mem_write_dbg.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint]
    lib.c6x_mem_write_dbg.restype = None

    lib.c6x_set_rcp_exact.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.c6x_set_rcp_exact.restype = None

    lib.c6x_set_isa.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.c6x_set_isa.restype = None

    lib.c6x_get_isa.argtypes = [ctypes.c_void_p]
    lib.c6x_get_isa.restype = ctypes.c_int

    lib.c6x_jit_report.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    lib.c6x_jit_report.restype = None

    lib.c6x_jit_cycles.argtypes = [ctypes.c_void_p]
    lib.c6x_jit_cycles.restype = ctypes.c_uint64

    lib.c6x_jit_load_file.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.c6x_jit_load_file.restype = ctypes.c_int

    lib.c6x_jit_profile_enable.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.c6x_jit_profile_enable.restype = None

    lib.c6x_jit_profile_dump.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.c6x_jit_profile_dump.restype = ctypes.c_int

    return lib


# ---------------------------------------------------------------------------
# ELF32 little-endian loader (EM_TI_C6000)
# ---------------------------------------------------------------------------

def sha256_file(path: Union[str, Path]) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_c6x_isa_attr(blob: bytes, shdrs: List[Tuple[int, ...]]) -> Optional[C6xIsa]:
    """Parse SHT_C6000_ATTRIBUTES (0x70000003) Tag_ISA if present in ELF."""
    def _uleb(buf: bytes, pos: int) -> Tuple[int, int]:
        val = shift = 0
        while pos < len(buf):
            b = buf[pos]
            pos += 1
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        return val, pos

    for sh in shdrs:
        if sh[1] != 0x70000003:  # SHT_C6000_ATTRIBUTES
            continue
        sec = blob[sh[4] : sh[4] + sh[5]]
        if len(sec) < 6 or sec[0] != ord("A"):
            continue
        pos = 1
        while pos + 4 <= len(sec):
            sec_len = struct.unpack_from("<I", sec, pos)[0]
            if sec_len < 5 or pos + sec_len > len(sec):
                break
            sub_end = pos + sec_len
            nul = sec.find(b"\x00", pos + 4, sub_end)
            if nul < 0:
                break
            vendor = sec[pos + 4 : nul]
            p = nul + 1
            if vendor == b"c6xabi":
                while p + 5 <= sub_end:
                    tag = sec[p]
                    sub_len = struct.unpack_from("<I", sec, p + 1)[0]
                    if sub_len < 5 or p + sub_len > sub_end:
                        break
                    if tag == 1:  # Tag_File
                        q = p + 5
                        q_end = p + sub_len
                        while q < q_end:
                            atag, q = _uleb(sec, q)
                            if atag == 4:  # Tag_ISA (SPRAB89B)
                                val, q = _uleb(sec, q)
                                if val == 9:              # C66x
                                    return C6xIsa.C66X
                                if val in (3, 4, 8):      # C67x / C67x+ / C674x
                                    return C6xIsa.C674X
                                if val in (1, 6, 7):      # C62x / C64x / C64x+
                                    return C6xIsa.C64XP
                                return None
                            elif atag in (5, 7):  # NTBS string attributes
                                end_s = sec.find(b"\x00", q, q_end)
                                q = q_end if end_s < 0 else end_s + 1
                            else:
                                _val, q = _uleb(sec, q)
                    p += sub_len
            pos = sub_end
    return None


def _parse_elf32_le(elf_path: Path) -> Tuple[int, List[Tuple[int, bytes, int]], Dict[str, int], Optional[C6xIsa]]:
    """Parse an ELF32 little-endian EM_TI_C6000 file (PT_LOAD, SHT_SYMTAB, Tag_ISA)."""
    blob = elf_path.read_bytes()
    if len(blob) < 52 or blob[:4] != b"\x7fELF":
        raise ValueError(f"Not an ELF file: {elf_path}")
    if blob[4] != 1 or blob[5] != 1:
        raise ValueError(f"Expected ELF32 little-endian, got class={blob[4]} data={blob[5]}")

    (
        _e_type, e_machine, _e_version, e_entry, e_phoff, e_shoff,
        _e_flags, _e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum, _e_shstrndx,
    ) = struct.unpack_from("<HHIIIIIHHHHHH", blob, 16)
    if e_machine != 140:  # EM_TI_C6000
        raise ValueError(f"Expected EM_TI_C6000 (140), got e_machine={e_machine}")

    segments: List[Tuple[int, bytes, int]] = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, _p_flags, _p_align = (
            struct.unpack_from("<8I", blob, off)
        )
        if p_type != 1 or p_memsz == 0:  # PT_LOAD
            continue
        addr = p_paddr if p_paddr != 0 else p_vaddr
        data = blob[p_offset : p_offset + p_filesz]
        segments.append((addr, data, p_memsz))

    shdrs = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        shdrs.append(struct.unpack_from("<10I", blob, off))

    symbols: Dict[str, int] = {}
    for sh in shdrs:
        sh_type = sh[1]
        if sh_type != 2:  # SHT_SYMTAB
            continue
        sh_offset, sh_size, sh_link, sh_entsize = sh[4], sh[5], sh[6], sh[9]
        if sh_entsize == 0 or sh_link >= len(shdrs):
            continue
        str_off, str_sz = shdrs[sh_link][4], shdrs[sh_link][5]
        strtab = blob[str_off : str_off + str_sz]
        count = sh_size // sh_entsize
        for idx in range(count):
            sym_off = sh_offset + idx * sh_entsize
            st_name, st_value, _st_size, st_info, _st_other, st_shndx = struct.unpack_from(
                "<IIIBBH", blob, sym_off
            )
            if st_name == 0 or st_shndx == 0:  # SHN_UNDEF
                continue
            end = strtab.find(b"\x00", st_name)
            if end < 0:
                continue
            name = strtab[st_name:end].decode("utf-8", errors="replace")
            if not name:
                continue
            bind = st_info >> 4
            if name not in symbols or bind in (1, 2):
                symbols[name] = st_value

    elf_isa = _parse_c6x_isa_attr(blob, shdrs)
    return e_entry, segments, symbols, elf_isa


# ---------------------------------------------------------------------------
# C6xVm
# ---------------------------------------------------------------------------

class C6xVm:
    """Cycle-accurate TMS320C66x / C674x / C64x+ bare-metal execution VM."""

    def __init__(
        self,
        *,
        lib_path: Optional[Union[str, Path]] = None,
        profile: Optional[str] = None,
        isa: Optional[Union[C6xIsa, str]] = None,
        regions: Optional[Sequence[Tuple[int, int, str]]] = None,
        arena_base: Optional[int] = None,
        bus_read: Optional[Callable[[int, int], int]] = None,
        bus_write: Optional[Callable[[int, int, int], None]] = None,
        rcp_exact: bool = False,
    ) -> None:
        self._lib_path = Path(lib_path) if lib_path else _default_lib_path()
        self._lib = _bind_lib(self._lib_path)
        self._bus_read_py = bus_read
        self._bus_write_py = bus_write
        self._bus_struct: Optional[_C6xBus] = None
        self.bus_log: List[Tuple[str, int, int, int]] = []

        prof_isa = C6xIsa.C66X
        prof_arena = ARENA_BASE
        prof_regions: Optional[Sequence[Tuple[int, int, str]]] = DEFAULT_REGIONS
        if profile is not None:
            key = profile.lower()
            if key not in SOC_PROFILES:
                raise ValueError(f"Unknown SoC profile {profile!r}; available: {sorted(SOC_PROFILES)}")
            prof_isa, prof_arena, prof_regions = SOC_PROFILES[key]

        use_regions: Optional[Sequence[Tuple[int, int, str]]] = regions if regions is not None else prof_regions

        self.arena_base = prof_arena if arena_base is None else (int(arena_base) & 0xFFFFFFFF)
        self.ret_sentinel = self.arena_base + 0x100
        self.default_stack_top = self.arena_base + 0x100000
        self.io_base = self.arena_base + 0x120000
        self._isa_explicit = isa is not None or profile is not None

        if bus_read is not None or bus_write is not None:
            def _br(_opaque: int, addr: int, size: int) -> int:
                val = self._bus_read_py(addr, size) if self._bus_read_py else 0
                return val & 0xFFFFFFFF

            def _bw(_opaque: int, addr: int, val: int, size: int) -> None:
                if self._bus_write_py:
                    self._bus_write_py(addr, val, size)

            self._br_cb = _BUS_READ_CB(_br)
            self._bw_cb = _BUS_WRITE_CB(_bw)
            self._bus_struct = _C6xBus(None, self._br_cb, self._bw_cb)
            self._core = self._lib.c6x_new(ctypes.byref(self._bus_struct))
        else:
            self._br_cb = None
            self._bw_cb = None
            self._core = self._lib.c6x_new(None)

        if not self._core:
            raise MemoryError("c6x_new() returned NULL")

        self._lib.c6x_set_rcp_exact(self._core, 1 if rcp_exact else 0)
        init_isa = self._parse_isa(isa) if isa is not None else prof_isa
        self._lib.c6x_set_isa(self._core, int(init_isa))

        # Mapped RAM regions: list of (base, size, name, ctypes_char_array)
        self._regions: List[Tuple[int, int, str, Any]] = []
        self.symbols: Dict[str, int] = {}
        self.entry: int = 0
        self.static_base: int = 0

        # Active Python callbacks (kept alive so ctypes trampolines never GC)
        self._pc_hooks_py: Dict[int, Optional[Callable[["C6xVm", int], bool]]] = {}
        self._pc_hooks_c: Dict[int, Any] = {}
        self._watch_cb_c: Optional[Any] = None
        self._trace_cb_c: Optional[Any] = None

        self._sentinel_installed = False
        if use_regions:
            for base, size, name in use_regions:
                self.map_ram(base, size, name)

    @staticmethod
    def _parse_isa(isa: Union[C6xIsa, str]) -> C6xIsa:
        if isinstance(isa, C6xIsa):
            return isa
        s = str(isa).strip().lower()
        if s in ("c66x", "c6600", "66x"):
            return C6xIsa.C66X
        if s in ("c674x", "c6740", "674x", "c674"):
            return C6xIsa.C674X
        if s in ("c64x+", "c64xp", "c64+", "64x+", "64+"):
            return C6xIsa.C64XP
        raise ValueError(f"Unknown ISA {isa!r} (expected 'c66x', 'c674x', or 'c64x+')")

    def set_isa(self, isa: Union[C6xIsa, str]) -> None:
        self._isa_explicit = True
        self._lib.c6x_set_isa(self._core, int(self._parse_isa(isa)))

    def get_isa(self) -> C6xIsa:
        return C6xIsa(int(self._lib.c6x_get_isa(self._core)))

    def close(self) -> None:
        if getattr(self, "_core", None):
            self._lib.c6x_free(self._core)
            self._core = None

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> "C6xVm":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Memory mapping & access
    # ------------------------------------------------------------------

    def map_ram(self, base: int, size: int, name: str = "RAM") -> None:
        if len(self._regions) >= 8:
            raise RuntimeError("C6x core supports at most 8 mapped RAM regions")
        buf = (ctypes.c_uint8 * size)()
        self._regions.append((base, size, name, buf))
        self._lib.c6x_map_ram(self._core, base, size, ctypes.addressof(buf))
        if not self._sentinel_installed and self._find_region(self.ret_sentinel, 16) is not None:
            self._install_ret_sentinel()

    def _find_region(self, addr: int, size: int) -> Optional[Tuple[int, int, str, Any]]:
        for r in self._regions:
            base, rsize, _name, _buf = r
            if addr >= base and (addr - base) + size <= rsize:
                return r
        return None

    def read(self, addr: int, size: int) -> bytes:
        if size == 0:
            return b""
        reg = self._find_region(addr, size)
        if reg is not None:
            base, _rsize, _name, buf = reg
            off = addr - base
            return bytes(buf[off : off + size])
        out = bytearray(size)
        for i in range(size):
            out[i] = self._lib.c6x_mem_read_dbg(self._core, addr + i, 1) & 0xFF
        return bytes(out)

    def write(self, addr: int, data: Union[bytes, bytearray, memoryview]) -> None:
        if not data:
            return
        mv = memoryview(data)
        n = len(mv)
        reg = self._find_region(addr, n)
        if reg is not None:
            base, _rsize, _name, buf = reg
            off = addr - base
            ctypes.memmove(ctypes.addressof(buf) + off, (ctypes.c_uint8 * n).from_buffer_copy(mv), n)
            self._lib.c6x_invalidate(self._core, addr, n)
            return
        for i, b in enumerate(mv):
            self._lib.c6x_mem_write_dbg(self._core, addr + i, int(b), 1)

    def zero(self, addr: int, size: int) -> None:
        if size <= 0:
            return
        reg = self._find_region(addr, size)
        if reg is not None:
            base, _rsize, _name, buf = reg
            ctypes.memset(ctypes.addressof(buf) + (addr - base), 0, size)
            self._lib.c6x_invalidate(self._core, addr, size)
            return
        self.write(addr, bytes(size))

    def read_u8(self, addr: int) -> int:
        return self.read(addr, 1)[0]

    def read_u16(self, addr: int) -> int:
        return struct.unpack("<H", self.read(addr, 2))[0]

    def read_i16(self, addr: int) -> int:
        return struct.unpack("<h", self.read(addr, 2))[0]

    def read_u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    def read_i32(self, addr: int) -> int:
        return struct.unpack("<i", self.read(addr, 4))[0]

    def read_u64(self, addr: int) -> int:
        return struct.unpack("<Q", self.read(addr, 8))[0]

    def read_f32(self, addr: int) -> float:
        return struct.unpack("<f", self.read(addr, 4))[0]

    def read_f64(self, addr: int) -> float:
        return struct.unpack("<d", self.read(addr, 8))[0]

    def write_u32(self, addr: int, val: int) -> None:
        self.write(addr, struct.pack("<I", val & 0xFFFFFFFF))

    def write_i32(self, addr: int, val: int) -> None:
        self.write(addr, struct.pack("<i", val))

    def write_f32(self, addr: int, val: float) -> None:
        self.write(addr, struct.pack("<f", float(val)))

    def write_f64(self, addr: int, val: float) -> None:
        self.write(addr, struct.pack("<d", float(val)))

    def read_array(self, addr: int, fmt: str, count: int) -> Tuple[Any, ...]:
        full_fmt = f"<{count}{fmt}"
        return struct.unpack(full_fmt, self.read(addr, struct.calcsize(full_fmt)))

    def write_array(self, addr: int, fmt: str, values: Sequence[Any]) -> None:
        self.write(addr, struct.pack(f"<{len(values)}{fmt}", *values))

    def read_cstr(self, addr: int, max_len: int = 256) -> str:
        raw = self.read(addr, max_len)
        nul = raw.find(b"\x00")
        if nul >= 0:
            raw = raw[:nul]
        return raw.decode("utf-8", errors="replace")

    # ------------------------------------------------------------------
    # Loaders (ELF32 LE + raw binary)
    # ------------------------------------------------------------------

    def load_raw(self, addr: int, data: bytes) -> None:
        self.write(addr, data)

    def load_elf(self, elf_path: Union[str, Path], *, auto_isa: bool = True) -> Dict[str, int]:
        entry, segments, symbols, elf_isa = _parse_elf32_le(Path(elf_path))
        if auto_isa and not self._isa_explicit and elf_isa is not None:
            self._lib.c6x_set_isa(self._core, int(elf_isa))
        for addr, data, memsz in segments:
            if data:
                self.write(addr, data)
            if memsz > len(data):
                self.zero(addr + len(data), memsz - len(data))
        self.entry = entry
        self.symbols.update(symbols)
        if "__TI_STATIC_BASE" in symbols:
            self.static_base = symbols["__TI_STATIC_BASE"]
        return symbols

    # ------------------------------------------------------------------
    # Registers, control registers, diagnostics
    # ------------------------------------------------------------------

    def get_reg(self, reg: int) -> int:
        return int(self._lib.c6x_get_reg(self._core, reg))

    def set_reg(self, reg: int, val: int) -> None:
        self._lib.c6x_set_reg(self._core, reg, val & 0xFFFFFFFF)

    def get_creg(self, crlo: int) -> int:
        return int(self._lib.c6x_get_creg(self._core, crlo))

    def set_creg(self, crlo: int, val: int) -> None:
        self._lib.c6x_set_creg(self._core, crlo, val & 0xFFFFFFFF)

    def get_pc(self) -> int:
        return int(self._lib.c6x_get_pc(self._core))

    def set_pc(self, pc: int) -> None:
        self._lib.c6x_set_pc(self._core, pc & 0xFFFFFFFF)

    def set_rcp_exact(self, exact: bool) -> None:
        self._lib.c6x_set_rcp_exact(self._core, 1 if exact else 0)

    def set_irq(self, line: int, level: int) -> None:
        self._lib.c6x_set_irq(self._core, int(line), 1 if level else 0)

    def get_stats(self) -> C6xStats:
        st = C6xStats()
        self._lib.c6x_get_stats(self._core, ctypes.byref(st))
        return st

    def reset(self, pc: int = 0) -> None:
        self._lib.c6x_reset(self._core, pc & 0xFFFFFFFF)

    def disasm_at(self, addr: int) -> str:
        buf = ctypes.create_string_buffer(256)
        rc = self._lib.c6x_disasm_at(self._core, addr & 0xFFFFFFFF, buf, len(buf))
        if rc <= 0:
            word = self.read_u32(addr & ~3) if self._find_region(addr & ~3, 4) else 0
            return f"<decode-err rc={rc} word=0x{word:08X}>"
        return buf.value.decode("utf-8", errors="replace")

    # ------------------------------------------------------------------
    # Hooks, watchpoints, trace
    # ------------------------------------------------------------------

    def hook_pc(self, addr: int, callback: Optional[Callable[["C6xVm", int], bool]]) -> None:
        """Install, replace, or remove (callback=None) a PC hook at `addr`.
        Return True from callback to stop `c6x_step`. If returning False, the hook
        runs *instead* of the instruction at `addr` and must advance PC itself."""
        pc = addr & 0xFFFFFFFF
        if callback is None:
            self._lib.c6x_unhook_pc(self._core, pc)
            self._pc_hooks_py.pop(pc, None)
            self._pc_hooks_c.pop(pc, None)
            return
        self._pc_hooks_py[pc] = callback
        if pc not in self._pc_hooks_c:
            def _tramp(_core_p: int, _opaque: int, _pc: int = pc) -> int:
                fn = self._pc_hooks_py.get(_pc)
                if fn is None:
                    return 0
                return 1 if fn(self, _pc) else 0

            cb = _HOOK_CB(_tramp)
            self._pc_hooks_c[pc] = cb
            self._lib.c6x_hook_pc(self._core, pc, cb, None)

    def unhook_pc(self, addr: int) -> None:
        """Remove any PC hook installed at `addr`."""
        self.hook_pc(addr, None)

    def watch_writes(
        self,
        lo: int,
        hi: int,
        callback: Optional[Callable[["C6xVm", int, int, int], None]],
    ) -> None:
        """Watch all stores overlapping `[lo, hi]`. Pass `callback=None` to clear."""
        if callback is None:
            self._watch_cb_c = None
            self._lib.c6x_watch_writes(self._core, 0, 0, _WATCH_CB(0), None)
            return

        def _w(_core_p: int, _opaque: int, addr: int, val: int, size: int) -> None:
            callback(self, addr, val, size)

        self._watch_cb_c = _WATCH_CB(_w)
        self._lib.c6x_watch_writes(self._core, lo & 0xFFFFFFFF, hi & 0xFFFFFFFF, self._watch_cb_c, None)

    def set_trace(self, callback: Optional[Callable[["C6xVm", int], None]]) -> None:
        """Install per-execute-packet trace callback (or None to disable)."""
        if callback is None:
            self._trace_cb_c = None
            self._lib.c6x_set_trace(self._core, _TRACE_CB(0), None)
            return

        def _t(_core_p: int, _opaque: int, pc: int) -> None:
            callback(self, pc)

        self._trace_cb_c = _TRACE_CB(_t)
        self._lib.c6x_set_trace(self._core, self._trace_cb_c, None)

    # ------------------------------------------------------------------
    # Snapshots (CPU state + RAM buffers)
    # ------------------------------------------------------------------

    def snapshot(self) -> Tuple[bytes, List[Tuple[int, bytes]]]:
        if not self._lib.c6x_quiet(self._core):
            raise RuntimeError("Cannot snapshot while SPLOOP or ISR is active (c6x_quiet()==0)")
        sz = self._lib.c6x_save(self._core, None)
        cpu_buf = (ctypes.c_uint8 * sz)()
        self._lib.c6x_save(self._core, ctypes.addressof(cpu_buf))
        ram_snap = [(base, bytes(buf)) for base, _sz, _nm, buf in self._regions]
        return bytes(cpu_buf), ram_snap

    def restore(self, snap: Tuple[bytes, List[Tuple[int, bytes]]]) -> None:
        cpu_bytes, ram_snap = snap
        for (base, data), (rbase, rsz, _nm, buf) in zip(ram_snap, self._regions):
            if base != rbase or len(data) != rsz:
                raise ValueError("Snapshot RAM layout does not match current VM")
            ctypes.memmove(ctypes.addressof(buf), data, rsz)
        cpu_arr = (ctypes.c_uint8 * len(cpu_bytes)).from_buffer_copy(cpu_bytes)
        self._lib.c6x_load(self._core, ctypes.addressof(cpu_arr))

    # ------------------------------------------------------------------
    # Execution helpers
    # ------------------------------------------------------------------

    def _install_ret_sentinel(self) -> None:
        # Place NOP 1; IDLE at self.ret_sentinel as safety guard, and stop on hook.
        self.write(self.ret_sentinel, struct.pack("<4I", 0x00000000, 0x0001E000, 0, 0))
        self.hook_pc(self.ret_sentinel, lambda _vm, _pc: True)
        self._sentinel_installed = True

    def _resolve_addr(self, func: Union[int, str]) -> int:
        if isinstance(func, str):
            if func not in self.symbols:
                raise KeyError(f"Symbol {func!r} not found in loaded ELF symbols")
            return self.symbols[func]
        return int(func) & 0xFFFFFFFF

    def step(self, max_cycles: int = 1_000_000) -> Tuple[StopReason, int]:
        ran = ctypes.c_uint64(0)
        rc = self._lib.c6x_step(self._core, int(max_cycles), ctypes.byref(ran))
        return StopReason(rc), int(ran.value)

    def _format_trap(self, label: str, stop: StopReason, ran: int) -> C6xTrapError:
        pc = self.get_pc()
        tpc = int(self._lib.c6x_trap_pc(self._core))
        epc = int(self._lib.c6x_get_exec_pc(self._core))
        diag_pc = tpc if stop == StopReason.UNDEF and tpc else pc
        dis = self.disasm_at(diag_pc)
        msg = (
            f"C6x trap during {label}: stop={stop.name} cycles={ran} "
            f"pc=0x{pc:08X} exec_pc=0x{epc:08X} trap_pc=0x{tpc:08X} "
            f"insn='{dis}' "
            f"A4=0x{self.get_reg(A4):08X} A5=0x{self.get_reg(A5):08X} "
            f"B3=0x{self.get_reg(B3):08X} B4=0x{self.get_reg(B4):08X} "
            f"B14=0x{self.get_reg(B14):08X} B15=0x{self.get_reg(B15):08X} "
            f"CSR=0x{self.get_creg(CR_CSR):08X} AMR=0x{self.get_creg(CR_AMR):08X}"
        )
        return C6xTrapError(msg, stop, pc, tpc)

    def run_c_init(
        self,
        *,
        entry: Union[int, str] = "_c_int00",
        stop_at: Union[int, str] = "main",
        max_cycles: int = 20_000_000,
        sp: Optional[int] = None,
    ) -> int:
        """Run TI EABI C runtime startup (`_c_int00` -> `__TI_auto_init`) until `stop_at`."""
        entry_pc = self._resolve_addr(entry)
        stop_pc = self._resolve_addr(stop_at)
        sp_val = self.default_stack_top if sp is None else sp

        prev_hook = self._pc_hooks_py.get(stop_pc)
        hit = [False]

        def _stop_hook(_vm: "C6xVm", _pc: int) -> bool:
            hit[0] = True
            return True

        self.hook_pc(stop_pc, _stop_hook)
        try:
            self.reset(entry_pc)
            self.set_reg(B15, sp_val & ~7)
            if self.static_base:
                self.set_reg(B14, self.static_base)
            stop, ran = self.step(max_cycles)
            if stop != StopReason.HOOK or not hit[0]:
                raise self._format_trap(f"run_c_init({entry}->{stop_at})", stop, ran)
            self._lib.c6x_skip_cycles(self._core, 16)
            return ran
        finally:
            self.hook_pc(stop_pc, prev_hook)

    def call(
        self,
        func: Union[int, str],
        args: Sequence[Any] = (),
        *,
        stack_args: Sequence[Any] = (),
        max_cycles: int = 20_000_000,
        sp: Optional[int] = None,
        dp: Optional[int] = None,
        reset_core: bool = True,
        initial_cregs: Optional[Dict[int, int]] = None,
    ) -> CallResult:
        """Invoke a C6000 EABI function and return `CallResult`.

        Arguments:
          - `int`: 32-bit unsigned/signed word
          - `float` or `f32(x)`: 32-bit IEEE-754 single-precision float
          - `f64(x)`: 64-bit IEEE-754 double (occupies an even:odd register pair)
          - `u64(x)` / `i64(x)`: 64-bit integer (occupies an even:odd register pair)
        Arguments beyond slot 10 (index >= 10) and `stack_args` are placed on the
        EABI stack starting at `[SP + 4]`.
        """
        func_pc = self._resolve_addr(func)
        if not self._sentinel_installed:
            raise RuntimeError(f"RET_SENTINEL region (0x{self.ret_sentinel:08X}) is not mapped")

        if reset_core:
            self.reset(func_pc)
        else:
            self.set_pc(func_pc)

        if initial_cregs:
            for crlo, val in initial_cregs.items():
                self.set_creg(crlo, val)

        sp_aligned = (self.default_stack_top if sp is None else sp) & ~7
        dp_val = self.static_base if dp is None else dp
        self.set_reg(B15, sp_aligned)
        self.set_reg(B14, dp_val)
        self.set_reg(B3, self.ret_sentinel)

        overflow: List[Any] = []
        for idx, arg in enumerate(args):
            if idx < len(EABI_ARG_SLOTS):
                lo_r, hi_r = EABI_ARG_SLOTS[idx]
                if isinstance(arg, _TypedArg):
                    if arg.kind == "f32":
                        bits = struct.unpack("<I", struct.pack("<f", arg.value))[0]
                        self.set_reg(lo_r, bits)
                    elif arg.kind == "f64":
                        lo, hi = struct.unpack("<II", struct.pack("<d", arg.value))
                        self.set_reg(lo_r, lo)
                        self.set_reg(hi_r, hi)
                    elif arg.kind == "u64":
                        self.set_reg(lo_r, arg.value & 0xFFFFFFFF)
                        self.set_reg(hi_r, (arg.value >> 32) & 0xFFFFFFFF)
                    else:
                        raise TypeError(f"Unknown typed arg kind: {arg.kind}")
                elif isinstance(arg, float):
                    bits = struct.unpack("<I", struct.pack("<f", arg))[0]
                    self.set_reg(lo_r, bits)
                else:
                    self.set_reg(lo_r, int(arg) & 0xFFFFFFFF)
            else:
                overflow.append(arg)

        all_stack = overflow + list(stack_args)
        if all_stack:
            stk_off = 4
            for arg in all_stack:
                if isinstance(arg, _TypedArg) and arg.kind in ("f64", "u64"):
                    if stk_off % 8 != 0:
                        stk_off += 4
                    raw = struct.pack("<d", arg.value) if arg.kind == "f64" else struct.pack("<Q", arg.value)
                    self.write(sp_aligned + stk_off, raw)
                    stk_off += 8
                elif isinstance(arg, _TypedArg) and arg.kind == "f32":
                    self.write_f32(sp_aligned + stk_off, arg.value)
                    stk_off += 4
                elif isinstance(arg, float):
                    self.write_f32(sp_aligned + stk_off, arg)
                    stk_off += 4
                else:
                    self.write_u32(sp_aligned + stk_off, int(arg))
                    stk_off += 4

        st0 = self.get_stats()
        stop, ran = self.step(max_cycles)
        st1 = self.get_stats()

        if stop != StopReason.HOOK or self.get_pc() != self.ret_sentinel:
            raise self._format_trap(f"call({func!r}@0x{func_pc:08X})", stop, ran)

        # Drain any in-flight multi-cycle pipeline writes scheduled in B B3 delay slots
        self._lib.c6x_skip_cycles(self._core, 16)

        return CallResult(
            a4=self.get_reg(A4),
            a5=self.get_reg(A5),
            cycles=max(0, ran - 1),
            packets=int(st1.packets - st0.packets),
            insns=int(st1.insns - st0.insns),
            stalls=int(st1.stalls - st0.stalls),
            sploops=int(st1.sploops - st0.sploops),
            stop=stop,
        )

    # ------------------------------------------------------------------
    # C-JIT profiling, compilation, loading & telemetry
    # ------------------------------------------------------------------

    def jit_profile_start(self, auto_dump_dir: Optional[Union[str, Path]] = None) -> None:
        """Enable in-core hot-packet / SPLOOP / queued-branch profiling."""
        c_dir = str(Path(auto_dump_dir)).encode("utf-8") if auto_dump_dir else None
        self._lib.c6x_jit_profile_enable(self._core, c_dir)

    def jit_profile_dump(self, profile_dir: Union[str, Path], *, sparse: bool = True) -> Path:
        """Dump collected JIT profile & mapped RAM pages to `profile_dir`."""
        pdir = Path(profile_dir)
        pdir.mkdir(parents=True, exist_ok=True)
        rc = self._lib.c6x_jit_profile_dump(self._core, str(pdir).encode("utf-8"), 1 if sparse else 0)
        if rc != 0:
            raise RuntimeError(
                f"c6x_jit_profile_dump({pdir}) failed (was jit_profile_start() called and USE_GLIB=1 built?)"
            )
        return pdir

    def jit_load(self, so_path: Union[str, Path]) -> None:
        """Load a compiled C-JIT `.so` module and immediately attach it to cached packets."""
        sp = Path(so_path)
        rc = self._lib.c6x_jit_load_file(self._core, str(sp).encode("utf-8"))
        if rc != 0:
            raise RuntimeError(f"c6x_jit_load_file({sp}) failed (check ABI or USE_GLIB=1)")

    def jit_report(self) -> str:
        """Return the core's one-line C-JIT statistics report (empty if none loaded)."""
        buf = ctypes.create_string_buffer(512)
        self._lib.c6x_jit_report(self._core, buf, len(buf))
        return buf.value.decode("utf-8", errors="replace")

    def jit_cycles(self) -> int:
        """Return total C6x cycles executed inside compiled C-JIT code so far."""
        return int(self._lib.c6x_jit_cycles(self._core))

    def jit_compile_hot(
        self,
        cache_dir: Union[str, Path],
        *,
        min_hits: int = 50,
        cold: int = 10,
        roots: int = 600,
        nodes: int = 400,
        total: int = 200_000,
        fn_nodes: int = 400,
        ret_predict: int = 4,
        kmin: int = 200,
        kernels: int = 128,
        loops: int = 64,
        lmin: int = 200,
        qroots: int = 128,
        qmin: int = 32,
        loop_heads: int = 64,
        free_min: int = 10,
        nearest: bool = True,
        wide_mem: bool = True,
        clean: bool = True,
        opt: str = "2",
        jobs: Optional[int] = None,
        sparse: bool = True,
        load: bool = True,
    ) -> Tuple[Path, str]:
        """Dump the active JIT profile, compile hot regions/SPLOOPs to a native `.so`,
        and optionally load it immediately into this VM.

        Returns `(so_path, generator_summary_text)`.
        """
        cdir = Path(cache_dir)
        prof_dir = cdir / "prof"
        out_prefix = cdir / "jit_mod"
        self.jit_profile_dump(prof_dir, sparse=sparse)

        jitgen = _repo_root() / "tools" / "c6x_jitgen.py"
        if not jitgen.exists():
            raise FileNotFoundError(f"JIT generator not found at {jitgen}")

        njobs = jobs if jobs is not None else (os.cpu_count() or 6)
        cmd: List[str] = [
            sys.executable,
            str(jitgen),
            str(prof_dir),
            str(out_prefix),
            "--lib", str(self._lib_path),
            "--min", str(min_hits),
            "--cold", str(cold),
            "--roots", str(roots),
            "--nodes", str(nodes),
            "--total", str(total),
            "--fn-nodes", str(fn_nodes),
            "--ret-predict", str(ret_predict),
            "--kmin", str(kmin),
            "--kernels", str(kernels),
            "--loops", str(loops),
            "--lmin", str(lmin),
            "--qroots", str(qroots),
            "--qmin", str(qmin),
            "--loop-heads", str(loop_heads),
            "--free-min", str(free_min),
            "--opt", str(opt),
            "--jobs", str(njobs),
        ]
        if nearest:
            cmd.append("--nearest")
        if wide_mem:
            cmd.append("--wide-mem")
        if not clean:
            cmd.append("--no-clean")

        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(
                f"c6x_jitgen.py failed (rc={res.returncode}):\n"
                f"CMD: {' '.join(cmd)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
            )
        so_path = Path(f"{out_prefix}.so")
        if load:
            self.jit_load(so_path)
        return so_path, (res.stderr or res.stdout).strip()
