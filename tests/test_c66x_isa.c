/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 kojimako. */
/*
 * TMS320C66x C99 / intrinsics / rts6600_elf.lib tests (-mv6600 --abi=eabi -O3 -mf3).
 */
#include <stdint.h>
#include <math.h>
#include <c6x.h>

static uint32_t g_initialized_magic = 0xCAFEBABEu;
static float    g_scale_factor      = 1.25f;

uint32_t c_check_globals(uint32_t x)
{
    return (g_initialized_magic ^ x) + (uint32_t)(g_scale_factor * 100.0f);
}

/* Software-pipelined SPLOOP float dot product */
float c_sploop_dot_f32(const float * restrict a, const float * restrict b, int n)
{
    float acc = 0.0f;
    int i;
    #pragma MUST_ITERATE(4, , 4)
    for (i = 0; i < n; i++) {
        acc += a[i] * b[i];
    }
    return acc;
}

/* Software-pipelined int16 FIR filter */
void c_sploop_fir_i16(const int16_t * restrict x, const int16_t * restrict h,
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

/* 4x4 float matrix multiply */
void c_matmul4x4(const float * restrict A, const float * restrict B, float * restrict C)
{
    int i, j, k;
    for (i = 0; i < 4; i++) {
        for (j = 0; j < 4; j++) {
            float s = 0.0f;
            for (k = 0; k < 4; k++) {
                s += A[i * 4 + k] * B[k * 4 + j];
            }
            C[i * 4 + j] = s;
        }
    }
}

/* Newton-Raphson refined reciprocal & rsqrt using hardware _rcpsp / _rsqrsp */
float c_nr_recip_f32(float x)
{
    float r = _rcpsp(x);
    r = r * (2.0f - x * r);
    r = r * (2.0f - x * r);
    return r;
}

float c_nr_rsqrt_f32(float x)
{
    float r = _rsqrsp(x);
    r = r * (1.5f - 0.5f * x * r * r);
    r = r * (1.5f - 0.5f * x * r * r);
    return r;
}

double c_nr_recip_f64(double x)
{
    double r = _rcpdp(x);
    r = r * (2.0 - x * r);
    r = r * (2.0 - x * r);
    r = r * (2.0 - x * r);
    return r;
}

double c_nr_rsqrt_f64(double x)
{
    double r = _rsqrdp(x);
    r = r * (1.5 - 0.5 * x * r * r);
    r = r * (1.5 - 0.5 * x * r * r);
    r = r * (1.5 - 0.5 * x * r * r);
    return r;
}

/* rts6600_elf.lib math stress (exercises SP/DP division, RCP/RSQR, polynomials) */
void c_rts_math_suite(float x, float y, float *out)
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

/* 64-bit integer arithmetic */
uint64_t c_i64_ops(uint64_t a, uint64_t b, int shift)
{
    uint64_t p = a * b;
    uint64_t q = (b != 0) ? (a / b) : 0;
    uint64_t r = (p >> (shift & 31)) ^ (q << (shift & 7));
    return r + (a - b);
}

/* 12-argument function testing EABI register slots 0..9 + stack slots [SP+4], [SP+8] */
int32_t c_twelve_args(int32_t a0, int32_t a1, int32_t a2, int32_t a3,
                      int32_t a4, int32_t a5, int32_t a6, int32_t a7,
                      int32_t a8, int32_t a9, int32_t a10, int32_t a11)
{
    return a0 * 1 + a1 * 2 + a2 * 3 + a3 * 4 + a4 * 5 + a5 * 6 +
           a6 * 7 + a7 * 8 + a8 * 9 + a9 * 10 + a10 * 11 + a11 * 12;
}

/* Trigger writes to an array for write-watchpoint test */
void c_write_pattern(uint32_t *buf, int n, uint32_t base)
{
    int i;
    for (i = 0; i < n; i++) {
        buf[i] = base + (uint32_t)(i * 0x101u);
    }
}

int main(void)
{
    return (int)c_check_globals(0x12345678u);
}
