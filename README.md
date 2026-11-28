# tic6x-emu

Standalone cycle-accurate emulator for Texas Instruments C6000 DSPs (TMS320C66x,
TMS320C674x, and TMS320C64x+). Includes a C library (`libc6x`), an optional
profile-guided C-JIT compiler, a Python `ctypes` wrapper (`tic6x.C6xVm`), and a
raw-binary disassembler (`c6xdis`).

## Supported Targets

| ISA | Enum | `CSR.CPU_ID` | ELF `Tag_ISA` | Notes |
|---|---|---|---|---|
| TMS320C66x | `C6X_ISA_C66X` | `0x15` | `9` | Full C66x ISA, 165 SPRUGH7 extensions, compact headers |
| TMS320C674x | `C6X_ISA_C674X` | `0x14` | `8` | C64x+ / C67x+ / C674x; C66x-only opcodes trap as `UNDEF` |
| TMS320C64x+ | `C6X_ISA_C64XP` | `0x10` | `7` | Fixed-point C64x+ only; FP ops, FP control regs, and C66x opcodes trap as `UNDEF` |

## What Is Modeled

- Pipeline write latencies (1-cycle ALU, 2-cycle 16x16 multiply, 4-cycle SP float,
  5-cycle load, 6-10 cycle DP float and 32x32 multiply), E1/E2 DP operand reads,
  5-slot branch delay queue (up to 6 branches in flight), cross-path stall freezing,
  and end-of-cycle store visibility.
- Software-pipelined loop buffer (`SPLOOP`, `SPLOOPD`, `SPLOOPW`), `SPMASK`/`SPMASKR`,
  `SPKERNEL`/`SPKERNELR` multi-wave reload (SPRUGH7 §8.9.6), and interrupt draining.
- `AMR` circular addressing (`BK0`/`BK1` on `A4..A7` and `B4..B7`), `MFENCE`,
  SPRUGH7 8-bit `RCPSP`/`RCPDP`/`RSQRSP`/`RSQRDP` lookup tables with `FAUCR` sticky
  flags (exact IEEE mode selectable via `c6x_set_rcp_exact()`), and directed float
  rounding via `FADCR`/`FMCR`.
- Optional C-JIT (`tools/c6x_jitgen.py`, enabled when `glib-2.0` is available) that
  compiles profiled hot packet graphs and SPLOOP kernels to native `.so` modules with
  exact cycle and state parity against the interpreter.
- Python ELF32 (`EM_TI_C6000`) and raw binary loader with `.c6xabi.attributes`
  `Tag_ISA` detection, EABI function calling, `_c_int00` startup, PC hooks, write
  watchpoints, execution trace, MMIO bus callbacks, and CPU+RAM snapshots.

## Building

Requires a C11 compiler (`clang` or `gcc`), `make`, and Python 3.9+.
For C-JIT support, install `glib-2.0` (`libglib2.0-dev` on Debian/Ubuntu,
`brew install glib` on macOS). Without GLib, `Makefile` builds the interpreter
alone (`USE_GLIB=0`).

```bash
make                  # builds build/libc6x.so, build/c6xdis, build/ext_test
make USE_GLIB=0       # interpreter-only build without GLib
make test             # run unit and VM tests (no TI toolchain needed)
```

## Usage

### Python (`tic6x.C6xVm`)

```python
import sys
sys.path.insert(0, "python")

from tic6x import C6xVm, f32

with C6xVm(profile="awr1843") as vm:   # C674x ISA, DSS_L3 at 0x20000000
    vm.load_elf("firmware.xe674")      # detects Tag_ISA if profile/isa omitted
    vm.run_c_init()                    # optional: run _c_int00 until main

    res = vm.call("my_dsp_kernel", [vm.io_base, 256, f32(0.5)])
    print(f"ret={res.as_f32():.6f} cycles={res.cycles} sploops={res.sploops}")
```

Built-in memory profiles: `c66x` (`awr2944`, `am2732`), `c674x`, `awr1843`
(`iwr6843`, `awr1642`), `c6748` (`omapl138`), and `c64x+` (`c64xp`, `c6455`).

Profiling and compiling hot code with the C-JIT (`USE_GLIB=1`):

```python
vm.jit_profile_start()
vm.call("hot_kernel", [buf_a, buf_b, 4096])
vm.jit_compile_hot("/tmp/c6x_jit_cache")
res = vm.call("hot_kernel", [buf_a, buf_b, 4096])
print(vm.jit_report())
```

### Disassembler (`c6xdis`)

```bash
./build/c6xdis --isa c66x  code.bin 0x00800000
./build/c6xdis --isa c674x code.bin 0x00800000
./build/c6xdis --isa c64x+ code.bin 0x00800000

# Decode coverage summary (exits 0 if all instructions decode, 2 otherwise)
./build/c6xdis --stats --isa c674x code.bin 0x00800000
```

### C API (`core/c6x.h`)

```c
#include "c6x.h"

c6x_core *c = c6x_new(NULL);
c6x_set_isa(c, C6X_ISA_C66X);          /* or C6X_ISA_C674X / C6X_ISA_C64XP */
c6x_map_ram(c, 0x00800000, sizeof(l2), l2);
c6x_reset(c, 0x00800000);

uint64_t ran = 0;
c6x_stop stop = c6x_step(c, 1000000, &ran);
c6x_free(c);
```

## Tests

`make test` runs without any TI toolchain:

- `make ext-test`: C66x SPRUGH7 examples, `SHFL3`, `CSR.CPU_ID`, C674x/C64x+ `UNDEF`
  traps, and ISA switching.
- `make vm-test`: `C6xVm` profiles, hooks, watchpoints, trace, MMIO callbacks,
  snapshots, `c6xdis --isa`, and synthetic C-JIT parity across all three ISAs.

If TI C6000 CGT is installed, `make cgt-test` builds and runs `-O3 -mf3` EABI
ELF32 tests linked against `rts6600_elf.lib`, `rts6740_elf.lib`, and
`rts64plus_elf.lib` (skips when `TI_CGT_C6000` is unset):

```bash
TI_CGT_C6000=/path/to/ti-cgt-c6000_8.3.x make cgt-test
```

## Documentation & License

Implementation details are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

`tic6x-emu` is derived from the C6000 core of
[Stijn-Jacobs/cdj-nxs2-qemu](https://github.com/Stijn-Jacobs/cdj-nxs2-qemu)
(`GPL-2.0-or-later`) and uses GNU Binutils 2.42 `tic6x` opcode tables
(`GPL-3.0-or-later`). The combined work is licensed under `GPL-3.0-or-later`;
see [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md).
