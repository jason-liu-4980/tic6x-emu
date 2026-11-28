/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Derived from Stijn-Jacobs/cdj-nxs2-qemu (hw/cdj/c6x/).
 * Modifications Copyright (C) 2026 kojimako.
 *
 * TI C6000 (C66x / C674x / C64x+) cycle-accurate core library -- public API.
 */
#ifndef C6X_H
#define C6X_H

#include <stdint.h>
#include <stddef.h>

typedef struct c6x_core c6x_core;

/* Anything the core does not own as fast RAM goes through the bus. Sizes are
 * 1, 2 or 4 bytes; the device is little-endian and so are these values. */
typedef struct c6x_bus {
    void     *opaque;
    uint32_t (*read)(void *opaque, uint32_t addr, unsigned size);
    void     (*write)(void *opaque, uint32_t addr, uint32_t val, unsigned size);
} c6x_bus;

/* Why c6x_step returned before its budget ran out. */
typedef enum c6x_stop {
    C6X_STOP_BUDGET = 0,   /* ran the whole budget                          */
    C6X_STOP_IDLE,         /* executed `idle`; resumes on an enabled interrupt */
    C6X_STOP_UNDEF,        /* undefined instruction at c6x_trap_pc()       */
    C6X_STOP_HOOK,         /* a PC hook asked to stop                       */
    C6X_STOP_FAULT,        /* bus fault / unmapped fetch                    */
} c6x_stop;

/* CPU interrupt lines as SPRU732 numbers them: 1 = NMI, 4..15 maskable. */
enum { C6X_INT_NMI = 1, C6X_INT_FIRST = 4, C6X_INT_LAST = 15 };

c6x_core *c6x_new(const c6x_bus *bus);
void       c6x_free(c6x_core *c);

/* Host memory the core reads and writes directly, bypassing the bus. Code
 * executed from here is predecoded; writes into it invalidate the cache. */
void c6x_map_ram(c6x_core *c, uint32_t base, uint32_t size, uint8_t *host);

void      c6x_reset(c6x_core *c, uint32_t pc);
c6x_stop c6x_step(c6x_core *c, uint64_t budget, uint64_t *executed);

/* Level-sensitive CPU interrupt input, driven by the CorePac INTC model. */
void c6x_set_irq(c6x_core *c, int line, int level);

/* Native stand-in for code the image calls but does not load (the missing
 * first stage). Return nonzero to stop the step loop. The hook runs instead of
 * the instruction at pc and must set the PC itself (usually to B3). */
typedef int (*c6x_hook_fn)(c6x_core *c, void *opaque);
void c6x_hook_pc(c6x_core *c, uint32_t pc, c6x_hook_fn fn, void *opaque);
void c6x_unhook_pc(c6x_core *c, uint32_t pc);

/* State access, for hooks, the runner and a future gdbstub.
 * reg 0..31 = A0..A31, 32..63 = B0..B31. creg is the control register's crlo
 * number from binutils/tic6x-control-registers.h (CSR 1, IER 4, ISTP 5, IRP 6,
 * ILC 0xd, TSR 0x1a, ...); the write-only aliases ICR/ISR/ECR are not readable. */
uint32_t c6x_get_pc(const c6x_core *c);
void     c6x_set_pc(c6x_core *c, uint32_t pc);
uint32_t c6x_get_reg(const c6x_core *c, unsigned reg);
void     c6x_set_reg(c6x_core *c, unsigned reg, uint32_t val);
uint32_t c6x_get_creg(const c6x_core *c, unsigned creg);
void     c6x_set_creg(c6x_core *c, unsigned creg, uint32_t val);
uint32_t c6x_trap_pc(const c6x_core *c);

/* Counters since reset. A cycle is one E1 pipeline advance: an execute packet,
 * a NOP cycle, a stall or an interrupt-entry cycle. */
typedef struct c6x_stats {
    uint64_t cycles;
    uint64_t packets;
    uint64_t insns;
    uint64_t stalls;
    uint64_t interrupts;
    uint64_t sploops;
    uint64_t decodes;
    uint64_t irq_wait_branch;   /* cycles an enabled interrupt waited on branch slots */
    uint64_t irq_wait_sploop;   /* ... on an active loop buffer */
    uint32_t irq_edges[16];     /* rising edges seen per CPU interrupt line */
} c6x_stats;
void c6x_get_stats(const c6x_core *c, c6x_stats *out);

/* The cycle counter (the time-stamp counter's value). */
uint64_t c6x_get_cycle(const c6x_core *c);

/* Address of the execute packet now running (c6x_get_pc is the next fetch). */
uint32_t c6x_get_exec_pc(const c6x_core *c);

/* Called after any store that overlaps [lo, hi], including RAM the core owns. */
typedef void (*c6x_watch_fn)(c6x_core *c, void *opaque, uint32_t addr,
                              uint32_t val, unsigned size);
void c6x_watch_writes(c6x_core *c, uint32_t lo, uint32_t hi,
                       c6x_watch_fn fn, void *opaque);

/* Host code wrote guest memory the core maps (a DMA master, a loader): drop
 * decoded instructions there. Stores made by the core itself need no call. */
void c6x_invalidate(c6x_core *c, uint32_t addr, uint32_t len);

/* Busy-wait skipping. The app has no IDLE instruction: its main loop (head
 * 0x80076F00) polls. Declare the head; when one complete head-to-head
 * iteration stored nothing outside [stack_lo, stack_hi), touched no bus
 * address (MMIO), read no time-stamp register and came back with identical
 * registers, the loop is a fixed point until an interrupt arrives:
 * c6x_step then returns C6X_STOP_IDLE with the PC at the head.
 * The caller may advance its peripherals to their next event (and
 * c6x_skip_cycles the same amount) before stepping again. head_pc 0 disables.
 * Bus reads can be allowed (allow_bus_reads) when every polled register
 * changes only at a peripheral event. */
void c6x_set_idle_loop(c6x_core *c, uint32_t head_pc, uint32_t stack_lo,
                        uint32_t stack_hi, int allow_bus_reads);
/* Advance the time-stamp counter as if n idle cycles ran. */
void c6x_skip_cycles(c6x_core *c, uint64_t n);

typedef struct c6x_idle_info {
    uint64_t iterations;       /* head-to-head iterations seen          */
    uint64_t idle_hits;        /* ... that were fixed points            */
    uint32_t last_iter_cycles; /* length of the last iteration          */
    uint32_t last_reason;      /* 0 idle, 1 store, 2 bus write, 3 bus read,
                                  4 interrupt, 5 registers changed, 6 time read,
                                  7 writes in flight */
    uint32_t last_addr;        /* address behind reasons 1-3            */
    uint32_t last_pc;          /* packet that caused it                 */
    uint64_t resume_idles;     /* STOP_IDLEs where an interrupt handler returned */
    uint64_t isr_store_hits;   /* passes a handler disturbed (reason 4)  */
} c6x_idle_info;
void c6x_get_idle_info(const c6x_core *c, c6x_idle_info *out);

/* An interrupt no longer ends the fixed point by itself. Handler stores are
 * checked against the words the loop reads; when the handler stored none of
 * them and the registers come back unchanged, c6x_step returns
 * C6X_STOP_IDLE right where the handler returned to (resume_idles), not only
 * at the head. */

/* Declare a bus address the idle loop writes on every pass with no effect
 * after the first (a GPIO SET_DATA the loop keeps asserting): such a write is
 * then no side effect. The caller vouches for the peripheral; up to 8. */
void c6x_idle_idempotent_write(c6x_core *c, uint32_t addr);

/* Record everything the core receives from outside, stamped with its cycle, so
 * c6xreplay can re-run the same execution with no SoC: bus reads and writes,
 * interrupt line changes, host stores into mapped RAM (with the bytes), idle
 * skips, RAM maps and resets (with the mapped RAM's non-zero pages), and a
 * register-state hash every 2^22 cycles to locate a divergence. Call right
 * after c6x_new, before c6x_map_ram. Appends, so a restarted chip goes on
 * in the same file. NULL or "" does nothing. Returns 0 on success. */
int  c6x_record_open(c6x_core *c, const char *path);
void c6x_record_close(c6x_core *c);
/* The state hash the recorder writes; exposed for the replayer. */
uint64_t c6x_state_hash(const c6x_core *c);

/* One line on the compiled code (C6X_JIT / C6X_JIT_AUTO): regions, entries,
 * cycles run compiled, verify failures, kernels. Empty when none is loaded. */
void c6x_jit_report(const c6x_core *c, char *buf, size_t len);
/* Cycles run in compiled code so far, of every kind. */
uint64_t c6x_jit_cycles(const c6x_core *c);
/* Programmatic C-JIT controls (return 0 on success, -1 if unavailable/failed). */
int  c6x_jit_load_file(c6x_core *c, const char *path);
void c6x_jit_profile_enable(c6x_core *c, const char *dir);
int  c6x_jit_profile_dump(c6x_core *c, const char *dir, int sparse);

/* Snapshots. The image holds everything architectural and every write or
 * branch in flight; decoded code, the loop buffer and the busy-wait
 * detector's learnt state are rebuilt after a load, so take one only while
 * c6x_quiet() holds: no software-pipelined loop and no interrupt handler
 * running. c6x_save(c, NULL) returns the image size. Only the build that
 * wrote an image can read it. */
int    c6x_quiet(const c6x_core *c);
size_t c6x_save(const c6x_core *c, uint8_t *buf);
void   c6x_load(c6x_core *c, const uint8_t *buf);

/* Optional per-execute-packet trace, for offline debugging. */
typedef void (*c6x_trace_fn)(c6x_core *c, void *opaque, uint32_t pc);
void c6x_set_trace(c6x_core *c, c6x_trace_fn fn, void *opaque);

/* Debug disassembly and memory access helpers. */
int      c6x_disasm_at(c6x_core *c, uint32_t addr, char *buf, size_t len);
uint32_t c6x_mem_read_dbg(c6x_core *c, uint32_t addr, unsigned size);
void     c6x_mem_write_dbg(c6x_core *c, uint32_t addr, uint32_t val, unsigned size);
/* RCPSP/RCPDP/RSQRSP/RSQRDP precision:
 *   0 (default): SPRUGH7 8-bit mantissa lookup + special cases and FAUCR flags
 *   1:           exact IEEE result (keeping SPRUGH7 special cases) */
void     c6x_set_rcp_exact(c6x_core *c, int exact);

/* Target ISA variant:
 *   C6X_ISA_C66X  (default): TMS320C66x  (CSR.CPU_ID=0x15)
 *   C6X_ISA_C674X:           TMS320C674x (CSR.CPU_ID=0x14; C66x extensions trap UNDEF)
 *   C6X_ISA_C64XP:           TMS320C64x+ (CSR.CPU_ID=0x10; FP & C66x trap UNDEF) */
typedef enum c6x_isa {
    C6X_ISA_C66X  = 0,
    C6X_ISA_C674X = 1,
    C6X_ISA_C64XP = 2,
} c6x_isa;
void     c6x_set_isa(c6x_core *c, c6x_isa isa);
c6x_isa c6x_get_isa(const c6x_core *c);

#endif
