# Attribution & Licensing

`tic6x-emu` is distributed under the GNU General Public License version 3 or later
(`GPL-3.0-or-later`). See [LICENSE](LICENSE) and
[LICENSES/GPL-3.0-or-later.txt](LICENSES/GPL-3.0-or-later.txt).

## Upstream Sources

1. `Stijn-Jacobs/cdj-nxs2-qemu` (`hw/cdj/c6x/`)
   - Repository: <https://github.com/Stijn-Jacobs/cdj-nxs2-qemu>
   - Reference commit: `63a518686cfb40382493f5a9a68fefcc4bdcb0cd`
     (`hw/cdj/c6x/` commit `c4a6e8fa1a81`)
   - License: `GPL-2.0-or-later` ([LICENSES/GPL-2.0-or-later.txt](LICENSES/GPL-2.0-or-later.txt))
   - Derived files: `core/c6x*.c`, `core/c6x*.h`, `core/gen_ext.py`,
     `core/c66x_ext_table.h`, `tools/c6x_jitgen.py`, `tools/c6x_copy_fusion.py`,
     and `tools/c6x_copy_burst.h` (originally `c14_*`).

2. GNU Binutils 2.42 (`include/opcode/tic6x*.h` and `opcodes/tic6x-dis.c`)
   - Copyright (C) 2010-2024 Free Software Foundation, Inc.
   - License: `GPL-3.0-or-later`
   - Verbatim tables: `core/binutils/tic6x.h`, `core/binutils/tic6x-opcode-table.h`,
     `core/binutils/tic6x-insn-formats.h`, `core/binutils/tic6x-control-registers.h`,
     and `core/binutils/symcat-lite.h`.
   - `core/c6x_decode.c` is ported from `opcodes/tic6x-dis.c:print_insn_tic6x`.

## Modifications

Copyright (C) 2026 kojimako.

Changes relative to upstream:
- Standalone QEMU-free `libc6x` build with unified `c6x_*` API, optional no-GLib
  build (`USE_GLIB=0`), and removal of Pioneer CDJ boot and native-kernel code.
- Multi-ISA support for TMS320C66x, TMS320C674x, and TMS320C64x+ (`c6x_set_isa()`,
  `CSR.CPU_ID`, `c6xdis --isa`, ELF `.c6xabi.attributes` `Tag_ISA` detection).
- SPRUGH7 §8.9.6 SPLOOP reload (`SPKERNELR` / `SPMASKR`) with overlapping waves.
- Additional C66x SPRUGH7 SIMD/complex/matrix instructions, `MFENCE`, `SHFL3`,
  `AMR` circular addressing, SPRUGH7 8-bit `RCP*`/`RSQR*` tables and `FAUCR` flags,
  and E2-stage DP pipeline fixes.
- Python ctypes wrapper (`python/tic6x`), ELF32 EABI loader/caller, standalone
  disassembler (`tools/c6xdis.c`), and test suites.
