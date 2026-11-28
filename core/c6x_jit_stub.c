/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Copyright (C) 2026 kojimako.
 *
 * No-op JIT stubs used when building without glib-2.0/gmodule-2.0.
 */
#include "c6x_priv.h"

const c6x_jit_loop *jit_loop_lookup(c6x_core *c, uint32_t pc) { (void)c; (void)pc; return NULL; }
const c6x_jit_region *jit_lookup(c6x_core *c, uint32_t pc) { (void)c; (void)pc; return NULL; }
const c6x_jit_region *jit_lookup0(c6x_core *c, uint32_t pc) { (void)c; (void)pc; return NULL; }
const c6x_jit_qregion *jit_lookupq(c6x_core *c, uint32_t pc) { (void)c; (void)pc; return NULL; }
void kstats_dump_fwd(void) {}
const c6x_jit_kernel *jit_kernel_lookup(c6x_core *c) { (void)c; return NULL; }
void jit_kprof(c6x_core *c) { (void)c; }
void jit_kprof_cycles(c6x_core *c, uint64_t n) { (void)c; (void)n; }
void jit_prof(c6x_core *c, uint32_t pc) { (void)c; (void)pc; }
void jit_auto_poll(c6x_core *c) { (void)c; }
void jit_init(c6x_core *c) { (void)c; }
void jit_free(c6x_core *c) { (void)c; }
void c6x_jit_report(const c6x_core *c, char *buf, size_t len)
{
    (void)c;
    if (buf && len)
        buf[0] = '\0';
}
uint64_t c6x_jit_cycles(const c6x_core *c) { (void)c; return 0; }
int c6x_jit_load_file(c6x_core *c, const char *path) { (void)c; (void)path; return -1; }
void c6x_jit_profile_enable(c6x_core *c, const char *dir) { (void)c; (void)dir; }
int c6x_jit_profile_dump(c6x_core *c, const char *dir, int sparse) { (void)c; (void)dir; (void)sparse; return -1; }
