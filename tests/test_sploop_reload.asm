; SPDX-License-Identifier: GPL-3.0-or-later
; Copyright (C) 2026 kojimako.
;
; TMS320C674x & TMS320C66x assembly tests for:
;   - SHFL3 (SPRUGH7 §4.259 worked example)
;   - CSR.CPU_ID read (0x14 on C674x, 0x15 on C66x)
;   - SPLOOP + SPKERNEL + SPMASKR (SPRUGH7 Example 8-11: 32x32 nested FIR)
;   - SPLOOP + SPKERNELR + SPMASK (SPRUGH7 Example 8-15: 2-buffer copy)
;   - Multi-pass SPKERNELR (K=1..8 reloads)
;   - Predicated SPLOOPD + SPKERNEL + SPMASKR (delayed initial test vs exact RILC)
;   - Zero-count reload edge cases (ILC=0 initial + RILC>0, ILC>0 + RILC=0)
;
; Assemble with either:
;   cl6x -mv6740 --abi=eabi -c test_sploop_reload.asm
;   cl6x -mv6600 --abi=eabi -c test_sploop_reload.asm

    .text
    .nocmp

; ---------------------------------------------------------------------------
; uint64_t asm_shfl3_test(uint32_t src1 [A4], uint32_t src2 [B4]) -> A5:A4
; ---------------------------------------------------------------------------
    .global asm_shfl3_test
asm_shfl3_test:
    SHFL3   .L1X    A4, B4, A5:A4
    BNOP    .S2     B3, 5

; ---------------------------------------------------------------------------
; uint32_t asm_read_csr(void) -> A4
; ---------------------------------------------------------------------------
    .global asm_read_csr
asm_read_csr:
    MVC     .S2     CSR, B4
    MV      .L1X    B4, A4
    BNOP    .S2     B3, 5

; ---------------------------------------------------------------------------
; void asm_spmaskr_fir32(const int16_t *x [A4], const int16_t *h [B4], int16_t *y [A6])
; Verbatim SPRUGH7 Example 8-11 (with typo B4,B5 -> B5,B4 corrected):
;   for (j = 0; j < 32; j++)
;       for (i = 0; i < 32; i++)
;           y[j] += x[i + j] * h[i];
; ---------------------------------------------------------------------------
    .global asm_spmaskr_fir32
asm_spmaskr_fir32:
    MVK     .S2     32, B0
    MVC     .S2     B0, ILC             ; Inner loop count = 32
    NOP             3
    [B0] SPLOOP         2
||  MVC     .S2     B0, RILC            ; Reload inner loop count = 32
||  SUB     .D2     B0, 1, B0           ; Outer reload count = 31 (32 passes total)
||  MVK     .S1     62, A5              ; x delta = 31 * 2 bytes (advances x by +1 int16)
||  MV      .L2     B4, B5              ; Save h base pointer
||  ZERO    .D1     A7                  ; Sum = 0
    LDH     .D1T1   *A4++, A2           ; t1 = *x++
||  LDH     .D2T2   *B4++, B2           ; t2 = *h++
    NOP             4
    MPY     .M1X    A2, B2, A3          ; p = t1 * t2 (A3 avoids clobbering next iter's LDH->A2)
    NOP             1
    SPKERNEL        0, 0
||  ADD     .L1     A3, A7, A7          ; sum += p
fir32_outer:
    SUB     .D1     A4, A5, A4          ; x -= 62 bytes
||  MV      .D2     B5, B4              ; restore h = h_base
    SPMASKR
    [B0] BNOP   .S1 fir32_outer, 4
|| [B0] SUB .S2     B0, 1, B0
    STH     .D1T1   A7, *A6++           ; *y++ = sum
||  MVK     .S1     0, A7               ; sum = 0
    BNOP    .S2     B3, 5

; ---------------------------------------------------------------------------
; void asm_spkernelr_copy2(const uint32_t *src1 [A4], uint32_t *dst1 [B4],
;                          const uint32_t *src2 [A6], uint32_t *dst2 [B6],
;                          int count [A8])
; Verbatim SPRUGH7 Example 8-15 (count >= 7):
;   copies count words from src1->dst1, then reloads via SPKERNELR+SPMASK D1
;   and copies count words from src2->dst2 with perfect epilog/prolog overlap.
; ---------------------------------------------------------------------------
    .global asm_spkernelr_copy2
asm_spkernelr_copy2:
    MVC     .S2X    A8, ILC
    MVC     .S2X    A8, RILC
    MVK     .S1     1, A1               ; Reload flag = 1 (2 passes total)
    NOP             3
    [A1] SPLOOP         1
    LDW     .D1T1   *A4++, A0
    NOP             4
    MV      .L2X    A0, B0
    SPKERNELR
||  STW     .D2T2   B0, *B4++
copy2_br:
    SPMASK          D1
|| [A1] B   .S2     copy2_br
|| [A1] SUB .S1     A1, 1, A1
|| [A1] LDW .D1T1   *A6, A0
|| [A1] ADD .L1     A6, 4, A4
    NOP             4
    OR      .S2     B6, 0, B4
    NOP             1
    BNOP    .S2     B3, 5

; ---------------------------------------------------------------------------
; int asm_spkernelr_multi(const uint32_t *src [A4], uint32_t *dst [B4],
;                         int n_inner [A6], int n_outer [B6]) -> epilog count in A4
; Copies n_outer * n_inner contiguous words (n_inner >= 7, n_outer >= 1)
; using SPKERNELR with n_outer - 1 consecutive reloads.
; ---------------------------------------------------------------------------
    .global asm_spkernelr_multi
asm_spkernelr_multi:
    SUB     .S2     B6, 1, B0           ; B0 = n_outer - 1 reloads
    MVC     .S2X    A6, ILC
    MVC     .S2X    A6, RILC
    MVK     .S1     0, A9               ; epilog counter
    NOP             2
    [B0] SPLOOP         1
    LDW     .D1T1   *A4++, A0
    NOP             4
    MV      .L2X    A0, B1
    SPKERNELR
||  STW     .D2T2   B1, *B4++
multi_epilog:
    [B0] B      .S1 multi_epilog
|| [B0] SUB .S2     B0, 1, B0
||  ADD     .L1     A9, 1, A9
    NOP             5
    MV      .L1     A9, A4
    BNOP    .S2     B3, 5

; ---------------------------------------------------------------------------
; int asm_sploopd_spmaskr(const uint32_t *src [A4], uint32_t *dst [B4],
;                         int n_inner [A6], int n_outer [B6]) -> epilog count in A4
; Uses predicated [B0] SPLOOPD 2 + SPKERNEL 0,0 + SPMASKR.
; Initial pass predecrements ILC by ceil(4/2)=2; reloaded passes use exact RILC=n_inner.
; Requires n_inner >= 6, n_outer >= 1.
; ---------------------------------------------------------------------------
    .global asm_sploopd_spmaskr
asm_sploopd_spmaskr:
    SUB     .S1     A6, 2, A2           ; predecremented ILC for SPLOOPD 2
    MVC     .S2X    A6, RILC            ; full count for reloads
    SUB     .S2     B6, 1, B0           ; reload count = n_outer - 1
    MVK     .S1     0, A9               ; epilog counter
    NOP             3
    [B0] SPLOOPD        2
||  MVC     .S2X    A2, ILC
    LDW     .D1T1   *A4++, A0
    NOP             4
    MV      .L2X    A0, B1
    NOP             1
    SPKERNEL        0, 0
||  STW     .D2T2   B1, *B4++
spld_outer:
    ADD     .L1     A9, 1, A9
    SPMASKR
    [B0] BNOP   .S1 spld_outer, 4
|| [B0] SUB .S2     B0, 1, B0
    NOP             1
    MV      .L1     A9, A4
    BNOP    .S2     B3, 5

; ---------------------------------------------------------------------------
; int asm_spkernelr_zero_cases(const uint32_t *src [A4], uint32_t *dst [B4],
;                              int ilc_init [A6], int rilc_val [B6],
;                              int reloads [A8]) -> epilog count in A4
; Exercises ILC=0 initial pass + RILC>0 reload, and ILC>0 + RILC=0 skipped reload.
; ---------------------------------------------------------------------------
    .global asm_spkernelr_zero_cases
asm_spkernelr_zero_cases:
    MV      .L2X    A8, B0              ; B0 = reloads
    MVC     .S2X    A6, ILC
    MVC     .S2     B6, RILC
    MVK     .S1     0, A9
    NOP             3
    [B0] SPLOOP         1
    LDW     .D1T1   *A4++, A0
    NOP             4
    MV      .L2X    A0, B1
    SPKERNELR
||  STW     .D2T2   B1, *B4++
zcase_epilog:
    [B0] B      .S1 zcase_epilog
|| [B0] SUB .S2     B0, 1, B0
||  ADD     .L1     A9, 1, A9
    NOP             5
    MV      .L1     A9, A4
    BNOP    .S2     B3, 5
