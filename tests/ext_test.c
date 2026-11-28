/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Derived from Stijn-Jacobs/cdj-nxs2-qemu (hw/cdj/c6x/).
 * Modifications Copyright (C) 2026 kojimako.
 *
 * C66x SPRUGH7 worked examples, SHFL3, CSR.CPU_ID, and ISA decode checks
 * for C66x, C674x, and C64x+ using hand-encoded words (no TI toolchain needed).
 */
#include <stdio.h>
#include <string.h>
#include "c6x.h"
#include "c6x_decode.h"

static uint8_t l2[0x100000];
static int fails;

#define S12U(op, dst, s2, s1) ((1u << 28) | (dst) << 23 | (s2) << 18 | (s1) << 13 | (op) << 6 | (0x8u << 2))
#define L12U(op, dst, s2, s1) ((1u << 28) | (dst) << 23 | (s2) << 18 | (s1) << 13 | (op) << 5 | (0x6u << 2))
#define MCRU(op, dst, s2, s1) ((1u << 28) | (dst) << 23 | (s2) << 18 | (s1) << 13 | (op) << 6 | (0xcu << 2))
#define L1(op, dst, s2) ((dst) << 23 | (s2) << 18 | (op) << 13 | (0xd6u << 2))
#define NOP(n) (((n) - 1u) << 13)
#define IDLE 0x0001E000u

static void run(const char *name, uint32_t insn, const uint32_t *in, const unsigned *inreg, int nin,
                const unsigned *outreg, const uint32_t *want, int nout, uint32_t csr_want)
{
    uint32_t prog[8] = { insn, NOP(5), IDLE, NOP(1), NOP(1), NOP(1), NOP(1), NOP(1) };
    memset(l2, 0, sizeof l2);
    memcpy(l2, prog, sizeof prog);
    c6x_core *c = c6x_new(NULL);
    c6x_map_ram(c, 0x00800000, sizeof l2, l2);
    c6x_reset(c, 0x00800000);
    for (int i = 0; i < nin; i++)
        c6x_set_reg(c, inreg[i], in[i]);
    uint64_t ran;
    int st = c6x_step(c, 1000, &ran);
    for (int i = 0; i < nout; i++) {
        uint32_t g = c6x_get_reg(c, outreg[i]);
        int ok = g == want[i] && st == C6X_STOP_IDLE;
        fails += !ok;
        printf("  %s %-13s out%d got %08x want %08x (stop %d)\n", ok ? "ok  " : "FAIL", name, i, g, want[i], st);
    }
    uint32_t csr = c6x_get_creg(c, 1);
    int sat = (csr >> 9) & 1;
    if (sat != (int)csr_want) {
        fails++;
        printf("  FAIL %-13s SAT bit %d want %u\n", name, sat, csr_want);
    }
    c6x_free(c);
}

int main(void)
{
    const unsigned A0 = C6X_A(0);
    /* SHL2 .S1 A0,4,A15 ; SHL2 .S1 A0,A1,A5 */
    run("shl2 #4", S12U(0x03, 15, 0, 4), (uint32_t[]){ 0x1234fedc }, (unsigned[]){ A0 }, 1,
        (unsigned[]){ C6X_A(15) }, (uint32_t[]){ 0x2340edc0 }, 1, 0);
    run("shl2 A1", S12U(0x13, 5, 0, 1), (uint32_t[]){ 0x1234fedc, 4 }, (unsigned[]){ A0, C6X_A(1) }, 2,
        (unsigned[]){ C6X_A(5) }, (uint32_t[]){ 0x2340edc0 }, 1, 0);
    run("shl2 8", S12U(0x13, 5, 0, 1), (uint32_t[]){ 0xabcd1234, 8 }, (unsigned[]){ A0, C6X_A(1) }, 2,
        (unsigned[]){ C6X_A(5) }, (uint32_t[]){ 0xcd003400 }, 1, 0);

    /* DPACKL4 .L1 A7:A6,A3:A2,A1:A0 */
    run("dpackl4", L12U(0x68, 0, 2, 6), (uint32_t[]){ 0x55de55ad, 0x89012345, 0x55be55ef, 0x01234567 },
        (unsigned[]){ C6X_A(7), C6X_A(6), C6X_A(3), C6X_A(2) }, 4,
        (unsigned[]){ C6X_A(1), C6X_A(0) }, (uint32_t[]){ 0xdeadbeef, 0x01452367 }, 2, 0);

    /* DCCMPYR1 .M1 A3:A2,A1:A0,A15:A14 -- all seven SPRUGH7 worked examples */
    static const uint32_t ex[][7] = {
        { 0x80008000, 0x80008000, 0x80007fff, 0x80007fff, 0x00017fff, 0x00017fff, 1 },
        { 0x80008000, 0x80008000, 0x80008000, 0x80008000, 0x7fff0000, 0x7fff0000, 1 },
        { 0x08000400, 0x09000200, 0x09000200, 0x08000400, 0x00a00028, 0x00a0ffd8, 0 },
        { 0x7FFF7FFF, 0x7FFF8000, 0x7FFF8000, 0x7FFF7FFF, 0xffff7fff, 0xffff8000, 1 },
        { 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0x00000000, 0x00000000, 0 },
        { 0x55555555, 0x55555555, 0x55555555, 0x55555555, 0x71c60000, 0x71c60000, 0 },
        { 0x01234567, 0x89ABCDEF, 0x89ABCDEF, 0x01234567, 0xe3cec049, 0xe3ce3fb7, 0 },
    };
    for (unsigned i = 0; i < sizeof ex / sizeof ex[0]; i++)
        run("dccmpyr1", MCRU(0x0e, 14, 0, 2), ex[i],
            (unsigned[]){ C6X_A(3), C6X_A(2), C6X_A(1), C6X_A(0) }, 4,
            (unsigned[]){ C6X_A(15), C6X_A(14) }, &ex[i][4], 2, ex[i][6]);

    /* DINTHSP .L1 A2,A1:A0 (SPRUGH7 §4.92) */
    run("dinthsp", L1(0x12, 0, 2), (uint32_t[]){ 0x19651127 }, (unsigned[]){ C6X_A(2) }, 1,
        (unsigned[]){ C6X_A(1), C6X_A(0) }, (uint32_t[]){ 0x45cb2800, 0x45893800 }, 2, 0);
    run("dinthsp -", L1(0x12, 0, 2), (uint32_t[]){ 0xffffffde }, (unsigned[]){ C6X_A(2) }, 1,
        (unsigned[]){ C6X_A(1), C6X_A(0) }, (uint32_t[]){ 0xbf800000, 0xc2080000 }, 2, 0);

    /* DINTSP .L1 A7:A6,A17:A16 (SPRUGH7 §4.93) and DINTSPU (SPRUGH7 §4.95) */
    run("dintsp", 0x081ae358u, (uint32_t[]){ 0xfffffffd, 100000 }, (unsigned[]){ C6X_A(6), C6X_A(7) }, 2,
        (unsigned[]){ C6X_A(17), C6X_A(16) }, (uint32_t[]){ 0x47c35000, 0xc0400000 }, 2, 0);
    run("dintsp big", L1(0x17, 16, 6), (uint32_t[]){ 0x80000000, 0x7fffffff }, (unsigned[]){ C6X_A(6), C6X_A(7) }, 2,
        (unsigned[]){ C6X_A(17), C6X_A(16) }, (uint32_t[]){ 0x4f000000, 0xcf000000 }, 2, 0);
    run("dintspu", L1(0x16, 16, 6), (uint32_t[]){ 0xffffffff, 0x80000000 }, (unsigned[]){ C6X_A(6), C6X_A(7) }, 2,
        (unsigned[]){ C6X_A(17), C6X_A(16) }, (uint32_t[]){ 0x4f000000, 0x4f800000 }, 2, 0);

    /* 40-bit cross-path CMPEQ / CMPGT / SHRU */
    const unsigned A4 = C6X_A(4), A5 = C6X_A(5);
    run("cmpeq xl 0", 0x04101a1au, (uint32_t[]){ 0xffffff00, 0 }, (unsigned[]){ A5, A4 }, 2,
        (unsigned[]){ C6X_B(8) }, (uint32_t[]){ 1 }, 1, 0);
    run("cmpeq xl 1", 0x04101a1au, (uint32_t[]){ 0x00000001, 0 }, (unsigned[]){ A5, A4 }, 2,
        (unsigned[]){ C6X_B(8) }, (uint32_t[]){ 0 }, 1, 0);
    run("cmpgt xl -", 0x0010189au, (uint32_t[]){ 0x00000080, 0 }, (unsigned[]){ A5, A4 }, 2,
        (unsigned[]){ C6X_B(0) }, (uint32_t[]){ 1 }, 1, 0);
    run("cmpgt xl +", 0x0010189au, (uint32_t[]){ 0xffffff7f, 1 }, (unsigned[]){ A5, A4 }, 2,
        (unsigned[]){ C6X_B(0) }, (uint32_t[]){ 0 }, 1, 0);

    const unsigned B4 = C6X_B(4), B5 = C6X_B(5);
    run("shru xl a3", 0x04107960u, (uint32_t[]){ 0xffffff81, 0x00000010, 4 }, (unsigned[]){ B5, B4, C6X_A(3) }, 3,
        (unsigned[]){ C6X_A(9), C6X_A(8) }, (uint32_t[]){ 0x00000008, 0x10000001 }, 2, 0);
    run("shru xl 19", 0x021a7922u, (uint32_t[]){ 0x000000ff, 0xfff80000 }, (unsigned[]){ C6X_A(7), C6X_A(6) }, 2,
        (unsigned[]){ B5, B4 }, (uint32_t[]){ 0x00000000, 0x001fffff }, 2, 0);

    /* SHFL3 .L1 A0,A1,A3:A2 -- SPRUGH7 §4.259 worked example (C64x+/C674x/C66x) */
    uint32_t shfl3_word = (1u << 28) | (2u << 23) | (1u << 18) | (0u << 13) | (0x36u << 5) | 0x18u;
    run("shfl3", shfl3_word, (uint32_t[]){ 0x87654321u, 0x12345678u }, (unsigned[]){ A0, C6X_A(1) }, 2,
        (unsigned[]){ C6X_A(3), C6X_A(2) }, (uint32_t[]){ 0x00008c11u, 0x7e179306u }, 2, 0);

    /* CSR.CPU_ID and ISA decode filtering: C66x (0x15), C674x (0x14), C64x+ (0x10) */
    {
        uint32_t addsp_word  = 0x01040218u; /* ADDSP .L1 A0, A1, A2 */
        uint32_t mpysp_word  = 0x01040e00u; /* MPYSP .M1 A0, A1, A2 */
        uint32_t fadcr_word  = 0x024803e2u; /* MVC   .S2 FADCR, B4  */
        uint32_t shl2_word   = S12U(0x03, 15, 0, 4);
        uint32_t mfence_word = 0x10008000u;
        uint32_t prog[8] = { shfl3_word, NOP(5), IDLE, NOP(1), NOP(1), NOP(1), NOP(1), NOP(1) };

        memset(l2, 0, sizeof l2);
        memcpy(l2, prog, sizeof prog);
        c6x_core *c = c6x_new(NULL);
        c6x_map_ram(c, 0x00800000, sizeof l2, l2);

        /* C66x: CSR.CPU_ID = 0x15 */
        c6x_reset(c, 0x00800000);
        uint32_t id66 = c6x_get_creg(c, 1) >> 24;
        int ok = id66 == 0x15u && c6x_get_isa(c) == C6X_ISA_C66X;
        fails += !ok;
        printf("  %s %-13s got %02x\n", ok ? "ok  " : "FAIL", "csr_id_c66x", id66);

        /* C674x: CSR.CPU_ID = 0x14, SHFL3 & ADDSP work, SHL2 & MFENCE trap */
        c6x_set_isa(c, C6X_ISA_C674X);
        c6x_reset(c, 0x00800000);
        uint32_t id674 = c6x_get_creg(c, 1) >> 24;
        ok = id674 == 0x14u && c6x_get_isa(c) == C6X_ISA_C674X;
        fails += !ok;
        printf("  %s %-13s got %02x\n", ok ? "ok  " : "FAIL", "csr_id_c674x", id674);

        c6x_set_reg(c, A0, 0x87654321u);
        c6x_set_reg(c, C6X_A(1), 0x12345678u);
        uint64_t ran;
        int st = c6x_step(c, 1000, &ran);
        ok = st == C6X_STOP_IDLE && c6x_get_reg(c, C6X_A(3)) == 0x00008c11u
             && c6x_get_reg(c, C6X_A(2)) == 0x7e179306u;
        fails += !ok;
        printf("  %s %-13s got %08x:%08x (stop %d)\n", ok ? "ok  " : "FAIL", "shfl3_c674x",
               c6x_get_reg(c, C6X_A(3)), c6x_get_reg(c, C6X_A(2)), st);

        /* ADDSP works in C674x: 1.5f (0x3fc00000) + 2.25f (0x40100000) = 3.75f (0x40700000) */
        prog[0] = addsp_word;
        memcpy(l2, prog, sizeof prog);
        c6x_invalidate(c, 0x00800000, 32);
        c6x_reset(c, 0x00800000);
        c6x_set_reg(c, A0, 0x3fc00000u);
        c6x_set_reg(c, C6X_A(1), 0x40100000u);
        st = c6x_step(c, 1000, &ran);
        ok = st == C6X_STOP_IDLE && c6x_get_reg(c, C6X_A(2)) == 0x40700000u;
        fails += !ok;
        printf("  %s %-13s got %08x (stop %d)\n", ok ? "ok  " : "FAIL", "addsp_c674x",
               c6x_get_reg(c, C6X_A(2)), st);

        uint32_t c66_only[2] = { shl2_word, mfence_word };
        const char *c66_names[2] = { "674_no_shl2", "674_no_mfence" };
        for (int k = 0; k < 2; k++) {
            prog[0] = c66_only[k];
            memcpy(l2, prog, sizeof prog);
            c6x_invalidate(c, 0x00800000, 32);
            c6x_reset(c, 0x00800000);
            st = c6x_step(c, 100, &ran);
            ok = st == C6X_STOP_UNDEF && c6x_trap_pc(c) == 0x00800000u;
            fails += !ok;
            printf("  %s %-13s stop %d trap %08x\n", ok ? "ok  " : "FAIL", c66_names[k], st, c6x_trap_pc(c));
        }

        /* C64x+: CSR.CPU_ID = 0x10, SHFL3 works, FP (ADDSP/MPYSP/FADCR) & C66x (SHL2/MFENCE) trap */
        c6x_set_isa(c, C6X_ISA_C64XP);
        prog[0] = shfl3_word;
        memcpy(l2, prog, sizeof prog);
        c6x_invalidate(c, 0x00800000, 32);
        c6x_reset(c, 0x00800000);
        uint32_t id64p = c6x_get_creg(c, 1) >> 24;
        ok = id64p == 0x10u && c6x_get_isa(c) == C6X_ISA_C64XP;
        fails += !ok;
        printf("  %s %-13s got %02x\n", ok ? "ok  " : "FAIL", "csr_id_c64xp", id64p);

        c6x_set_reg(c, A0, 0x87654321u);
        c6x_set_reg(c, C6X_A(1), 0x12345678u);
        st = c6x_step(c, 1000, &ran);
        ok = st == C6X_STOP_IDLE && c6x_get_reg(c, C6X_A(3)) == 0x00008c11u
             && c6x_get_reg(c, C6X_A(2)) == 0x7e179306u;
        fails += !ok;
        printf("  %s %-13s got %08x:%08x (stop %d)\n", ok ? "ok  " : "FAIL", "shfl3_c64xp",
               c6x_get_reg(c, C6X_A(3)), c6x_get_reg(c, C6X_A(2)), st);

        uint32_t c64xp_illegal[5] = { addsp_word, mpysp_word, fadcr_word, shl2_word, mfence_word };
        const char *c64xp_names[5] = {
            "64xp_no_addsp", "64xp_no_mpysp", "64xp_no_fadcr", "64xp_no_shl2", "64xp_no_mfence"
        };
        for (int k = 0; k < 5; k++) {
            prog[0] = c64xp_illegal[k];
            memcpy(l2, prog, sizeof prog);
            c6x_invalidate(c, 0x00800000, 32);
            c6x_reset(c, 0x00800000);
            st = c6x_step(c, 100, &ran);
            ok = st == C6X_STOP_UNDEF && c6x_trap_pc(c) == 0x00800000u;
            fails += !ok;
            printf("  %s %-13s stop %d trap %08x\n", ok ? "ok  " : "FAIL", c64xp_names[k], st, c6x_trap_pc(c));
        }

        /* Switching back to C66x mode invalidates decode cache and executes SHL2 cleanly */
        c6x_set_isa(c, C6X_ISA_C66X);
        prog[0] = shl2_word;
        memcpy(l2, prog, sizeof prog);
        c6x_invalidate(c, 0x00800000, 32);
        c6x_reset(c, 0x00800000);
        c6x_set_reg(c, A0, 0x1234fedcu);
        st = c6x_step(c, 100, &ran);
        ok = st == C6X_STOP_IDLE && c6x_get_reg(c, C6X_A(15)) == 0x2340edc0u;
        fails += !ok;
        printf("  %s %-13s got %08x (stop %d)\n", ok ? "ok  " : "FAIL", "back_c66x",
               c6x_get_reg(c, C6X_A(15)), st);
        c6x_free(c);
    }

    printf("%s: %d failure(s)\n", fails ? "FAIL" : "PASS", fails);
    return fails != 0;
}
