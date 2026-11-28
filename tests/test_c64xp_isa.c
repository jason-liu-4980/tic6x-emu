/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 kojimako.
 *
 * TMS320C64x+ fixed-point C99 / intrinsics / rts64plus_elf.lib tests (-mv64+ --abi=eabi -O3 -mf3).
 */
#include <stdint.h>
#include <c6x.h>

static uint32_t g_c64xp_magic = 0x6455CAFEu;
static int32_t  g_c64xp_bias  = -12345;

uint32_t c64xp_check_globals(uint32_t x)
{
    return (g_c64xp_magic ^ x) + (uint32_t)g_c64xp_bias;
}

uint64_t c64xp_intrinsic_shfl3(uint32_t src1, uint32_t src2)
{
    return (uint64_t)_shfl3(src1, src2);
}

/* Exercise C64x+ fixed-point SIMD & DSP intrinsics */
void c64xp_simd_suite(uint32_t a, uint32_t b, uint32_t *out)
{
    out[0]  = (uint32_t)_dotp2((int)a, (int)b);
    out[1]  = (uint32_t)_dotpsu4((int)a, b);
    out[2]  = (uint32_t)_add2((int)a, (int)b);
    out[3]  = (uint32_t)_add4((int)a, (int)b);
    out[4]  = (uint32_t)_sadd2((int)a, (int)b);
    out[5]  = (uint32_t)_avg2((int)a, (int)b);
    out[6]  = _avgu4(a, b);
    out[7]  = _cmpyr1(a, b);
    out[8]  = (uint32_t)_mpy32((int)a, (int)b);
    out[9]  = _bitr(a);
    out[10] = _bitc4(a);
    out[11] = _shfl(a);
    out[12] = _deal(a);
    out[13] = _swap2(a);
    out[14] = _swap4(a);
    out[15] = _rotl(a, 7);
}

/* Software-pipelined int16 dot product (-O3 -mf3 generates SPLOOP + DOTP2) */
int32_t c64xp_sploop_dot_i16(const int16_t * restrict a, const int16_t * restrict b, int n)
{
    int32_t acc = 0;
    int i;
    #pragma MUST_ITERATE(8, , 8)
    for (i = 0; i < n; i++) {
        acc += (int32_t)a[i] * (int32_t)b[i];
    }
    return acc;
}

/* Software-pipelined int16 FIR filter */
void c64xp_sploop_fir_i16(const int16_t * restrict x, const int16_t * restrict h,
                          int32_t * restrict y, int nx, int nh)
{
    int i, k;
    for (i = 0; i < nx; i++) {
        int32_t acc = 0;
        for (k = 0; k < nh; k++) {
            acc += (int32_t)x[i + k] * (int32_t)h[k];
        }
        y[i] = acc;
    }
}

/* 64-bit integer arithmetic via rts64plus_elf.lib */
uint64_t c64xp_i64_ops(uint64_t a, uint64_t b, int shift)
{
    uint64_t p = a * b;
    uint64_t q = (b != 0) ? (a / b) : 0;
    return ((p >> (shift & 31)) ^ (q << (shift & 7))) + (a - b);
}

/* 12-argument function testing EABI register slots 0..9 + stack slots [SP+4], [SP+8] */
int32_t c64xp_twelve_args(int32_t a0, int32_t a1, int32_t a2, int32_t a3,
                          int32_t a4, int32_t a5, int32_t a6, int32_t a7,
                          int32_t a8, int32_t a9, int32_t a10, int32_t a11)
{
    return a0 * 1 + a1 * 2 + a2 * 3 + a3 * 4 + a4 * 5 + a5 * 6 +
           a6 * 7 + a7 * 8 + a8 * 9 + a9 * 10 + a10 * 11 + a11 * 12;
}

/* External ASM reload helpers (linked from test_sploop_reload.asm) */
extern void asm_spmaskr_fir32(const int16_t *x, const int16_t *h, int16_t *y);
extern int  asm_spkernelr_multi(const uint32_t *src, uint32_t *dst, int n_inner, int n_outer);

/* C wrapper calling SPLOOP-reload ASM functions (for C-JIT interop test) */
int c64xp_call_reload_combo(const uint32_t *src, uint32_t *dst, int n_inner, int n_outer,
                            const int16_t *fx, const int16_t *fh, int16_t *fy)
{
    int ep = asm_spkernelr_multi(src, dst, n_inner, n_outer);
    asm_spmaskr_fir32(fx, fh, fy);
    return ep;
}

int main(void)
{
    return (int)c64xp_check_globals(0x12345678u);
}
