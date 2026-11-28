; SPDX-License-Identifier: GPL-3.0-or-later
; Copyright (C) 2026 kojimako.
; Real TI cl6x (-mv6600 --abi=eabi) assembly test kernels for tic6x-emu:
;   - MFENCE (decode + >=5 cycle store-flush stall)
;   - AMR circular addressing (LDW/STW/ADDAW/SUBAW on A4..A7, B4..B7 + linear A8)
;   - RCPSP/RCPDP/RSQRSP/RSQRDP + FAUCR sticky status verification
;   - C66x SIMD, complex, and matrix multiply instructions

    .sect ".text"

; ---------------------------------------------------------------------------
; 1. MFENCE timing & store-flush verification
;    uint32_t asm_mfence_store(volatile uint32_t *p, uint32_t val)
;    uint32_t asm_nomfence_store(volatile uint32_t *p, uint32_t val)
; ---------------------------------------------------------------------------
    .global asm_mfence_store
asm_mfence_store:
    STW     .D1T2   B4, *A4
    MFENCE
    LDW     .D1T1   *A4, A4
    NOP     4
    B       .S2     B3
    NOP     5

    .global asm_nomfence_store
asm_nomfence_store:
    STW     .D1T2   B4, *A4
    LDW     .D1T1   *A4, A4
    NOP     4
    B       .S2     B3
    NOP     5

; ---------------------------------------------------------------------------
; 2. AMR circular addressing
;    uint32_t asm_amr_circ_load_sum(uint32_t *buf_a4, uint32_t amr_val, uint32_t count)
;      A4 = starting element pointer inside aligned circular buffer
;      B4 = AMR register value (e.g. BK0=3 -> 16B, A4 mode=1 -> 0x00030001)
;      A6 = number of words to load via *A4++[1] and sum
;      Returns sum in A4, restores AMR=0 before returning!
; ---------------------------------------------------------------------------
    .global asm_amr_circ_load_sum
asm_amr_circ_load_sum:
    MVC     .S2     B4, AMR
    MVK     .L1     0, A16          ; accumulator
    MV      .L2X    A6, B0          ; loop counter
    NOP     1
amr_ld_loop:
    LDW     .D1T1   *A4++[1], A17
    SUB     .L2     B0, 1, B0
    NOP     3
    ADD     .L1     A16, A17, A16
 [B0] B     .S2     amr_ld_loop
    NOP     5
    MVK     .S2     0, B16
    MVC     .S2     B16, AMR
    MV      .L1     A16, A4
    B       .S2     B3
    NOP     5

;    void asm_amr_circ_store_b4(uint32_t *buf_b4, uint32_t amr_val, uint32_t count, uint32_t seed)
;      A4 -> moved to B4 (circular ptr on B side), B4 -> amr_val, A6 -> count, B6 -> seed
;      Stores seed, seed+1, ... using *B4++[1] with AMR active!
    .global asm_amr_circ_store_b4
asm_amr_circ_store_b4:
    MV      .L2     B4, B16         ; amr_val
    MV      .L2X    A4, B4          ; B4 = circular pointer
    MV      .L2X    A6, B0          ; count
    MVC     .S2     B16, AMR
    NOP     1
amr_st_loop:
    STW     .D2T2   B6, *B4++[1]
    ADD     .L2     B6, 1, B6
    SUB     .L2     B0, 1, B0
 [B0] B     .S2     amr_st_loop
    NOP     5
    MVK     .S2     0, B16
    MVC     .S2     B16, AMR
    B       .S2     B3
    NOP     5

;    uint32_t asm_amr_addaw_subaw(uint32_t ptr_a4, uint32_t amr_val, int32_t add_w, int32_t sub_w)
;      A4 = ptr, B4 = AMR, A6 = add_w (in words), B6 = sub_w (in words)
;      Computes ADDAW .D1 A4, A6, A4 then SUBAW .D1 A4, B6_x, A4 under AMR!
    .global asm_amr_addaw_subaw
asm_amr_addaw_subaw:
    MVC     .S2     B4, AMR
    MV      .L1X    B6, A16
    NOP     1
    ADDAW   .D1     A4, A6, A4
    SUBAW   .D1     A4, A16, A4
    MVK     .S2     0, B16
    MVC     .S2     B16, AMR
    B       .S2     B3
    NOP     5

;    uint32_t asm_amr_linear_a8_unaffected(uint32_t ptr, uint32_t amr_val, int32_t add_w)
    .global asm_amr_linear_a8_unaffected
asm_amr_linear_a8_unaffected:
    MVC     .S2     B4, AMR
    MV      .L1     A4, A8
    NOP     1
    ADDAW   .D1     A8, A6, A4
    MVK     .S2     0, B16
    MVC     .S2     B16, AMR
    B       .S2     B3
    NOP     5

; ---------------------------------------------------------------------------
; 3. RCPSP / RCPDP / RSQRSP / RSQRDP + FAUCR sticky flags
;    uint32_t asm_rcpsp_with_faucr(uint32_t x_bits, uint32_t *faucr_out)
; ---------------------------------------------------------------------------
    .global asm_rcpsp_with_faucr
asm_rcpsp_with_faucr:
    MVK     .S2     0, B16
    MVC     .S2     B16, FAUCR
    NOP     1
    RCPSP   .S1     A4, A4
    NOP     1
    MVC     .S2     FAUCR, B17
    STW     .D2T2   B17, *B4
    B       .S2     B3
    NOP     5

    .global asm_rsqrsp_with_faucr
asm_rsqrsp_with_faucr:
    MVK     .S2     0, B16
    MVC     .S2     B16, FAUCR
    NOP     1
    RSQRSP  .S1     A4, A4
    NOP     1
    MVC     .S2     FAUCR, B17
    STW     .D2T2   B17, *B4
    B       .S2     B3
    NOP     5

;    uint64_t asm_rcpdp_with_faucr(uint64_t x_bits, uint32_t *faucr_out)
;      A5:A4 = x_bits, B4 = faucr_out, returns A5:A4
    .global asm_rcpdp_with_faucr
asm_rcpdp_with_faucr:
    MVK     .S2     0, B16
    MVC     .S2     B16, FAUCR
    NOP     1
    RCPDP   .S1     A5:A4, A5:A4
    NOP     2
    MVC     .S2     FAUCR, B17
    STW     .D2T2   B17, *B4
    B       .S2     B3
    NOP     5

    .global asm_rsqrdp_with_faucr
asm_rsqrdp_with_faucr:
    MVK     .S2     0, B16
    MVC     .S2     B16, FAUCR
    NOP     1
    RSQRDP  .S1     A5:A4, A5:A4
    NOP     2
    MVC     .S2     FAUCR, B17
    STW     .D2T2   B17, *B4
    B       .S2     B3
    NOP     5

;    uint32_t asm_cmpeqsp_faucr(uint32_t a, uint32_t b, uint32_t *faucr_out)
;      A4=a, B4=b, A6=faucr_out
    .global asm_cmpeqsp_faucr
asm_cmpeqsp_faucr:
    MVK     .S2     0, B16
    MVC     .S2     B16, FAUCR
    NOP     1
    CMPEQSP .S1X    A4, B4, A4
    NOP     1
    MVC     .S2     FAUCR, B17
    STW     .D1T2   B17, *A6
    B       .S2     B3
    NOP     5

; ---------------------------------------------------------------------------
; 4. C66x SIMD, complex, and matrix multiply instructions
;    Helper pattern:
;      64-bit unary:  uint64_t f(uint64_t a) -> A5:A4 -> A5:A4
;      64-bit binary: uint64_t f(uint64_t a, uint64_t b) -> A5:A4, B5:B4 -> A5:A4
;      128-bit out:   void f(uint64_t a, uint64_t b, uint32_t out[4])
;                       -> A5:A4, B5:B4, A6=out
; ---------------------------------------------------------------------------

; Quad-output multiply/complex ops: (A5:A4, B5:B4, A6=out[4])
    .global asm_dmpy2
asm_dmpy2:
    DMPY2   .M1X    A5:A4, B5:B4, A19:A18:A17:A16
    NOP     4
    STW     .D1T1   A16, *+A6[0]
    STW     .D1T1   A17, *+A6[1]
    STW     .D1T1   A18, *+A6[2]
    STW     .D1T1   A19, *+A6[3]
    B       .S2     B3
    NOP     5

    .global asm_dsmpy2
asm_dsmpy2:
    DSMPY2  .M1X    A5:A4, B5:B4, A19:A18:A17:A16
    NOP     4
    STW     .D1T1   A16, *+A6[0]
    STW     .D1T1   A17, *+A6[1]
    STW     .D1T1   A18, *+A6[2]
    STW     .D1T1   A19, *+A6[3]
    B       .S2     B3
    NOP     5

    .global asm_dmpyu2
asm_dmpyu2:
    DMPYU2  .M1X    A5:A4, B5:B4, A19:A18:A17:A16
    NOP     4
    STW     .D1T1   A16, *+A6[0]
    STW     .D1T1   A17, *+A6[1]
    STW     .D1T1   A18, *+A6[2]
    STW     .D1T1   A19, *+A6[3]
    B       .S2     B3
    NOP     5

    .global asm_dmpysu4
asm_dmpysu4:
    DMPYSU4 .M1X    A5:A4, B5:B4, A19:A18:A17:A16
    NOP     4
    STW     .D1T1   A16, *+A6[0]
    STW     .D1T1   A17, *+A6[1]
    STW     .D1T1   A18, *+A6[2]
    STW     .D1T1   A19, *+A6[3]
    B       .S2     B3
    NOP     5

    .global asm_dcmpy
asm_dcmpy:
    DCMPY   .M1X    A5:A4, B5:B4, A19:A18:A17:A16
    NOP     4
    STW     .D1T1   A16, *+A6[0]
    STW     .D1T1   A17, *+A6[1]
    STW     .D1T1   A18, *+A6[2]
    STW     .D1T1   A19, *+A6[3]
    B       .S2     B3
    NOP     5

    .global asm_dccmpy
asm_dccmpy:
    DCCMPY  .M1X    A5:A4, B5:B4, A19:A18:A17:A16
    NOP     4
    STW     .D1T1   A16, *+A6[0]
    STW     .D1T1   A17, *+A6[1]
    STW     .D1T1   A18, *+A6[2]
    STW     .D1T1   A19, *+A6[3]
    B       .S2     B3
    NOP     5

    .global asm_cmpysp
asm_cmpysp:
    CMPYSP  .M1X    A5:A4, B5:B4, A19:A18:A17:A16
    NOP     4
    STW     .D1T1   A16, *+A6[0]
    STW     .D1T1   A17, *+A6[1]
    STW     .D1T1   A18, *+A6[2]
    STW     .D1T1   A19, *+A6[3]
    B       .S2     B3
    NOP     5

; QMPY32 & QMPYSP: void f(const uint32_t a[4], const uint32_t b[4], uint32_t out[4])
;   A4=a, B4=b, A6=out (both quad inputs on A-side; no cross-path for quad operands)
    .global asm_qmpy32
asm_qmpy32:
    LDW     .D1T1   *+A4[0], A16
    LDW     .D1T1   *+A4[1], A17
    LDW     .D1T1   *+A4[2], A18
    LDW     .D1T1   *+A4[3], A19
    LDW     .D2T1   *+B4[0], A24
    LDW     .D2T1   *+B4[1], A25
    LDW     .D2T1   *+B4[2], A26
    LDW     .D2T1   *+B4[3], A27
    NOP     4
    QMPY32  .M1     A19:A18:A17:A16, A27:A26:A25:A24, A23:A22:A21:A20
    NOP     4
    STW     .D1T1   A20, *+A6[0]
    STW     .D1T1   A21, *+A6[1]
    STW     .D1T1   A22, *+A6[2]
    STW     .D1T1   A23, *+A6[3]
    B       .S2     B3
    NOP     5

    .global asm_qmpysp
asm_qmpysp:
    LDW     .D1T1   *+A4[0], A16
    LDW     .D1T1   *+A4[1], A17
    LDW     .D1T1   *+A4[2], A18
    LDW     .D1T1   *+A4[3], A19
    LDW     .D2T1   *+B4[0], A24
    LDW     .D2T1   *+B4[1], A25
    LDW     .D2T1   *+B4[2], A26
    LDW     .D2T1   *+B4[3], A27
    NOP     4
    QMPYSP  .M1     A19:A18:A17:A16, A27:A26:A25:A24, A23:A22:A21:A20
    NOP     4
    STW     .D1T1   A20, *+A6[0]
    STW     .D1T1   A21, *+A6[1]
    STW     .D1T1   A22, *+A6[2]
    STW     .D1T1   A23, *+A6[3]
    B       .S2     B3
    NOP     5

; CMATMPY / CCMATMPY / CMATMPYR1 / CCMATMPYR1:
;   void asm_cmatmpy(uint64_t vec_src1, const uint32_t mat_src2[4], uint32_t out[4])
;     A5:A4 = vec_src1 (xpair), B4 = mat_src2[4] (quad), A6 = out[4]
;   Note SPRUGH7 syntax: CMATMPY src1_pair, src2_quad, dst_quad
    .global asm_cmatmpy
asm_cmatmpy:
    LDW     .D2T2   *+B4[0], B16
    LDW     .D2T2   *+B4[1], B17
    LDW     .D2T2   *+B4[2], B18
    LDW     .D2T2   *+B4[3], B19
    NOP     4
    CMATMPY .M2X    A5:A4, B19:B18:B17:B16, B23:B22:B21:B20
    NOP     4
    STW     .D1T2   B20, *+A6[0]
    STW     .D1T2   B21, *+A6[1]
    STW     .D1T2   B22, *+A6[2]
    STW     .D1T2   B23, *+A6[3]
    B       .S2     B3
    NOP     5

    .global asm_cmatmpyr1
asm_cmatmpyr1:
    LDW     .D2T2   *+B4[0], B16
    LDW     .D2T2   *+B4[1], B17
    LDW     .D2T2   *+B4[2], B18
    LDW     .D2T2   *+B4[3], B19
    NOP     4
    CMATMPYR1 .M2X  A5:A4, B19:B18:B17:B16, B21:B20
    NOP     4
    STW     .D1T2   B20, *+A6[0]
    STW     .D1T2   B21, *+A6[1]
    B       .S2     B3
    NOP     5

; Dual-32 / 64-bit SIMD instructions: uint64_t f(uint64_t a, uint32_t sh)
    .global asm_dshl2
asm_dshl2:
    MV      .L1X    B4, A16
    NOP     1
    DSHL2   .S1     A5:A4, A16, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dshr
asm_dshr:
    MV      .L1X    B4, A16
    NOP     1
    DSHR    .S1     A5:A4, A16, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dshr2
asm_dshr2:
    MV      .L1X    B4, A16
    NOP     1
    DSHR2   .S1     A5:A4, A16, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dshru
asm_dshru:
    MV      .L1X    B4, A16
    NOP     1
    DSHRU   .S1     A5:A4, A16, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dshru2
asm_dshru2:
    MV      .L1X    B4, A16
    NOP     1
    DSHRU2  .S1     A5:A4, A16, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dadd2
asm_dadd2:
    DADD2   .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dsub2
asm_dsub2:
    DSUB2   .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dssub2
asm_dssub2:
    DSSUB2  .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_davg2
asm_davg2:
    DAVG2   .M1X    A5:A4, B5:B4, A5:A4
    NOP     2
    B       .S2     B3
    NOP     5

    .global asm_davgu4
asm_davgu4:
    DAVGU4  .M1X    A5:A4, B5:B4, A5:A4
    NOP     2
    B       .S2     B3
    NOP     5

    .global asm_davgnru4
asm_davgnru4:
    DAVGNRU4 .M1X   A5:A4, B5:B4, A5:A4
    NOP     2
    B       .S2     B3
    NOP     5

    .global asm_dmax2
asm_dmax2:
    DMAX2   .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dmin2
asm_dmin2:
    DMIN2   .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dmaxu4
asm_dmaxu4:
    DMAXU4  .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dminu4
asm_dminu4:
    DMINU4  .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dcmpeq2
asm_dcmpeq2:
    DCMPEQ2 .S1X    A5:A4, B5:B4, A4
    B       .S2     B3
    NOP     5

    .global asm_dcmpeq4
asm_dcmpeq4:
    DCMPEQ4 .S1X    A5:A4, B5:B4, A4
    B       .S2     B3
    NOP     5

    .global asm_dcmpgtu4
asm_dcmpgtu4:
    DCMPGTU4 .S1X   A5:A4, B5:B4, A4
    B       .S2     B3
    NOP     5

    .global asm_dapys2
asm_dapys2:
    DAPYS2  .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dpackh2
asm_dpackh2:
    DPACKH2 .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dpackl2
asm_dpackl2:
    DPACKL2 .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dpackhl2
asm_dpackhl2:
    DPACKHL2 .L1X   A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dpacklh2
asm_dpacklh2:
    DPACKLH2 .L1X   A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dpackh4
asm_dpackh4:
    DPACKH4 .L1X    A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dpacklh4
asm_dpacklh4:
    DPACKLH4 .L1X   A4, B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dspacku4
asm_dspacku4:
    DSPACKU4 .S1X   A5:A4, B5:B4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dspinth
asm_dspinth:
    DSPINTH .L1     A5:A4, A4
    NOP     3
    B       .S2     B3
    NOP     5

    .global asm_dxpnd2
asm_dxpnd2:
    DXPND2  .M1     A4, A5:A4
    NOP     2
    B       .S2     B3
    NOP     5

    .global asm_dxpnd4
asm_dxpnd4:
    DXPND4  .M1     A4, A5:A4
    NOP     2
    B       .S2     B3
    NOP     5

    .global asm_unpkbu4
asm_unpkbu4:
    UNPKBU4 .L1     A4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_unpkhu2
asm_unpkhu2:
    UNPKHU2 .L1     A4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_crot90
asm_crot90:
    CROT90  .L1     A4, A4
    B       .S2     B3
    NOP     5

    .global asm_crot270
asm_crot270:
    CROT270 .L1     A4, A4
    B       .S2     B3
    NOP     5

    .global asm_dcrot90
asm_dcrot90:
    DCROT90 .L1     A5:A4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dcrot270
asm_dcrot270:
    DCROT270 .L1    A5:A4, A5:A4
    B       .S2     B3
    NOP     5

    .global asm_dotp4h
asm_dotp4h:
    DOTP4H  .M1X    A5:A4, B5:B4, A4
    NOP     4
    B       .S2     B3
    NOP     5

    .global asm_dotpsu4h
asm_dotpsu4h:
    DOTPSU4H .M1X   A5:A4, B5:B4, A4
    NOP     4
    B       .S2     B3
    NOP     5

    .global asm_dcmpyr1
asm_dcmpyr1:
    DCMPYR1 .M1X    A5:A4, B5:B4, A5:A4
    NOP     4
    B       .S2     B3
    NOP     5

    .global asm_cmpy32r1
asm_cmpy32r1:
    CMPY32R1 .M1X   A5:A4, B5:B4, A5:A4
    NOP     4
    B       .S2     B3
    NOP     5

    .global asm_ccmpy32r1
asm_ccmpy32r1:
    CCMPY32R1 .M1X  A5:A4, B5:B4, A5:A4
    NOP     4
    B       .S2     B3
    NOP     5

    .global asm_daddsp
asm_daddsp:
    DADDSP  .L1X    A5:A4, B5:B4, A5:A4
    NOP     3
    B       .S2     B3
    NOP     5

    .global asm_dsubsp
asm_dsubsp:
    DSUBSP  .L1X    A5:A4, B5:B4, A5:A4
    NOP     3
    B       .S2     B3
    NOP     5

    .global asm_dmpysp
asm_dmpysp:
    DMPYSP  .M1X    A5:A4, B5:B4, A5:A4
    NOP     4
    B       .S2     B3
    NOP     5
