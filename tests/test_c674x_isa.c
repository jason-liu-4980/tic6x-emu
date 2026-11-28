/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 kojimako. */
/*
 * TMS320C674x C99 / intrinsics / rts6740_elf.lib tests (-mv6740 --abi=eabi -O3 -mf3).
 */
#include <stdint.h>
#include <math.h>
#include <c6x.h>

static uint32_t g_c674_magic = 0x6740BEEFu;
static float    g_c674_gain  = 2.5f;

uint32_t c674_check_globals(uint32_t x)
{
    return (g_c674_magic ^ x) + (uint32_t)(g_c674_gain * 40.0f);
}

uint64_t c674_intrinsic_shfl3(uint32_t src1, uint32_t src2)
{
    return (uint64_t)_shfl3(src1, src2);
}

float c674_sploop_dot_f32(const float * restrict a, const float * restrict b, int n)
{
    float acc = 0.0f;
    int i;
    #pragma MUST_ITERATE(4, , 4)
    for (i = 0; i < n; i++) {
        acc += a[i] * b[i];
    }
    return acc;
}

void c674_sploop_fir_i16(const int16_t * restrict x, const int16_t * restrict h,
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

void c674_rts_math_suite(float x, float y, float *out)
{
    out[0] = sinf(x);
    out[1] = cosf(x);
    out[2] = atan2f(y, x);
    out[3] = sqrtf(x * x + y * y);
    out[4] = logf(fabsf(x) + 1.0f);
    out[5] = expf(y * 0.25f);
    out[6] = x / y;
    out[7] = fmodf(x * 10.0f, y);
}

double c674_dp_ops(double a, double b)
{
    double r = _rcpdp(b);
    r = r * (2.0 - b * r);
    r = r * (2.0 - b * r);
    r = r * (2.0 - b * r);
    return (a * r) + (a / b) - (a - b);
}

uint64_t c674_i64_ops(uint64_t a, uint64_t b, int shift)
{
    uint64_t p = a * b;
    uint64_t q = (b != 0) ? (a / b) : 0;
    return ((p >> (shift & 31)) ^ (q << (shift & 7))) + (a - b);
}

int32_t c674_twelve_args(int32_t a0, int32_t a1, int32_t a2, int32_t a3,
                         int32_t a4, int32_t a5, int32_t a6, int32_t a7,
                         int32_t a8, int32_t a9, int32_t a10, int32_t a11)
{
    return a0 * 1 + a1 * 2 + a2 * 3 + a3 * 4 + a4 * 5 + a5 * 6 +
           a6 * 7 + a7 * 8 + a8 * 9 + a9 * 10 + a10 * 11 + a11 * 12;
}

/* External ASM reload helpers (linked from test_sploop_reload.asm) */
extern void asm_spmaskr_fir32(const int16_t *x, const int16_t *h, int16_t *y);
extern int  asm_spkernelr_multi(const uint32_t *src, uint32_t *dst, int n_inner, int n_outer);

/* C wrapper calling SPLOOP-reload ASM functions inside a C loop (for C-JIT interop test) */
int c674_call_reload_combo(const uint32_t *src, uint32_t *dst, int n_inner, int n_outer,
                           const int16_t *fx, const int16_t *fh, int16_t *fy)
{
    int ep = asm_spkernelr_multi(src, dst, n_inner, n_outer);
    asm_spmaskr_fir32(fx, fh, fy);
    return ep;
}

int main(void)
{
    return (int)c674_check_globals(0x12345678u);
}
