/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Derived from Stijn-Jacobs/cdj-nxs2-qemu (hw/cdj/c6x/).
 * Modifications Copyright (C) 2026 kojimako.
 *
 * C66x core: a cycle-level interpreter.
 *
 * Timing model (see c6x_core.md). The C6000 exposes its pipeline to software
 * and the DSP image depends on it (load results are read exactly 5 cycles
 * later, 16x16 multiplies 2), so every register write lands at the cycle
 * binutils' operand table gives it
 * (E1 = cycle 1: single-cycle ops at 1, loads at 5, mpysp at 4, adddp 6/7) and
 * becomes readable the cycle after. A branch takes effect after five delay
 * slots, where a slot is one E1 advance: an execute packet or a NOP cycle
 * (NOP n, BNOP n, CALLP, ADDKPC n, PROT loads), never a stall.
 */
#include "c6x_priv.h"

#ifdef C6X_HCOUNT
uint64_t hc_handler[H_COUNT], hc_fop[32], hc_path[8], hc_gather[8];
/* Cycles per (kind, pc): 0 fast packet, 1 fast loop kernel (SPLOOP address),
 * 2 general cycle inside a loop, 3 general cycle outside one. */
#define HC_PCS 65536
typedef struct hc_pc_ent { uint32_t pc; uint8_t kind; uint8_t ii, dynlen; uint64_t n; } hc_pc_ent;
static hc_pc_ent hc_pcs[HC_PCS];
void hc_pc(uint32_t pc, uint8_t kind, int ii, int dynlen)
{
    uint32_t key = pc ^ ((uint32_t)kind << 30);
    unsigned s = (key * 2654435761u) >> 16;
    for (unsigned i = 0; i < HC_PCS; i++, s = (s + 1) & (HC_PCS - 1)) {
        hc_pc_ent *e = &hc_pcs[s];
        if (e->n && (e->pc != pc || e->kind != kind))
            continue;
        e->pc = pc; e->kind = kind; e->ii = ii; e->dynlen = dynlen; e->n++;
        return;
    }
}
/* Finished loops per SPLOOP address: invocations, iterations, cycles. */
typedef struct hc_loop_ent { uint32_t addr; uint64_t n, iters, cycles, hist[8]; } hc_loop_ent;
static hc_loop_ent hc_loops[4096];
void hc_loop(uint32_t addr, uint64_t iters, uint64_t cycles)
{
    unsigned s = (addr * 2654435761u) >> 20;
    for (unsigned i = 0; i < 4096; i++, s = (s + 1) & 4095) {
        hc_loop_ent *e = &hc_loops[s];
        if (e->n && e->addr != addr)
            continue;
        e->addr = addr; e->n++; e->iters += iters; e->cycles += cycles;
        e->hist[iters < 2 ? 0 : iters < 4 ? 1 : iters < 8 ? 2 : iters < 16 ? 3 : iters < 32 ? 4 : iters < 64 ? 5 : iters < 256 ? 6 : 7]++;
        return;
    }
}
#endif

static const struct { const char *name; uint16_t h; } hmap[] = {
    { "nop", H_NOP }, { "idle", H_IDLE }, { "mfence", H_MFENCE },
    { "dint", H_DINT }, { "rint", H_RINT },
    { "swe", H_SWE }, { "swenr", H_SWE },
    { "abs", H_ABS }, { "abs2", H_ABS2 }, { "add", H_ADD }, { "addu", H_ADDU },
    { "sub", H_SUB }, { "subu", H_SUBU }, { "add2", H_ADD2 }, { "sub2", H_SUB2 },
    { "add4", H_ADD4 }, { "sub4", H_SUB4 },
    { "addab", H_ADDA }, { "addah", H_ADDA }, { "addaw", H_ADDA }, { "addad", H_ADDA },
    { "subab", H_SUBA }, { "subah", H_SUBA }, { "subaw", H_SUBA },
    { "addk", H_ADDK }, { "addkpc", H_ADDKPC },
    { "addsub", H_ADDSUB }, { "addsub2", H_ADDSUB2 }, { "saddsub", H_SADDSUB },
    { "saddsub2", H_SADDSUB2 },
    { "and", H_AND }, { "andn", H_ANDN }, { "or", H_OR }, { "xor", H_XOR },
    { "not", H_NOT }, { "neg", H_NEG }, { "mv", H_MV }, { "mvk", H_MVK },
    { "mvkl", H_MVK }, { "mvkh", H_MVKH }, { "mvklh", H_MVKH }, { "zero", H_ZERO },
    { "dmv", H_DMV }, { "mvc", H_MVC }, { "mvd", H_MVD },
    { "cmpeq", H_CMPEQ }, { "cmpgt", H_CMPGT }, { "cmpgtu", H_CMPGTU },
    { "cmplt", H_CMPLT }, { "cmpltu", H_CMPLTU },
    { "cmpeq2", H_CMPEQ2 }, { "cmpgt2", H_CMPGT2 }, { "cmplt2", H_CMPLT2 },
    { "cmpeq4", H_CMPEQ4 }, { "cmpgtu4", H_CMPGTU4 }, { "cmpltu4", H_CMPLTU4 },
    { "shl", H_SHL }, { "shr", H_SHR }, { "shru", H_SHRU }, { "sshl", H_SSHL },
    { "shr2", H_SHR2 }, { "shru2", H_SHRU2 }, { "sshvl", H_SSHVL }, { "sshvr", H_SSHVR },
    { "shlmb", H_SHLMB }, { "shrmb", H_SHRMB }, { "rotl", H_ROTL },
    { "clr", H_CLR }, { "set", H_SET }, { "ext", H_EXT }, { "extu", H_EXTU },
    { "sadd", H_SADD }, { "ssub", H_SSUB }, { "sat", H_SAT }, { "sadd2", H_SADD2 },
    { "ssub2", H_SSUB2 }, { "saddus2", H_SADDUS2 }, { "saddsu2", H_SADDSU2 },
    { "saddu4", H_SADDU4 },
    { "subc", H_SUBC }, { "subabs4", H_SUBABS4 }, { "norm", H_NORM }, { "lmbd", H_LMBD },
    { "bitc4", H_BITC4 }, { "bitr", H_BITR }, { "deal", H_DEAL }, { "shfl", H_SHFL },
    { "shfl3", H_SHFL3 }, { "xpnd2", H_XPND2 }, { "xpnd4", H_XPND4 },
    { "swap2", H_SWAP2 }, { "swap4", H_SWAP4 },
    { "avg2", H_AVG2 }, { "avgu4", H_AVGU4 }, { "max2", H_MAX2 }, { "maxu4", H_MAXU4 },
    { "min2", H_MIN2 }, { "minu4", H_MINU4 },
    { "pack2", H_PACK2 }, { "packh2", H_PACKH2 }, { "packhl2", H_PACKHL2 },
    { "packlh2", H_PACKLH2 }, { "packh4", H_PACKH4 }, { "packl4", H_PACKL4 },
    { "spack2", H_SPACK2 }, { "spacku4", H_SPACKU4 }, { "rpack2", H_RPACK2 },
    { "dpack2", H_DPACK2 }, { "dpackx2", H_DPACKX2 },
    { "unpkhu4", H_UNPKHU4 }, { "unpklu4", H_UNPKLU4 },
    { "mpy", H_MPY16 }, { "mpyu", H_MPY16 }, { "mpyus", H_MPY16 }, { "mpysu", H_MPY16 },
    { "mpyh", H_MPY16 }, { "mpyhu", H_MPY16 }, { "mpyhus", H_MPY16 }, { "mpyhsu", H_MPY16 },
    { "mpyhl", H_MPY16 }, { "mpyhlu", H_MPY16 }, { "mpyhslu", H_MPY16 },
    { "mpyhuls", H_MPY16 }, { "mpylh", H_MPY16 }, { "mpylhu", H_MPY16 },
    { "mpylshu", H_MPY16 }, { "mpyluhs", H_MPY16 },
    { "smpy", H_SMPY16 }, { "smpyh", H_SMPY16 }, { "smpyhl", H_SMPY16 }, { "smpylh", H_SMPY16 },
    { "mpy32", H_MPY32 }, { "mpy32u", H_MPY32 }, { "mpy32su", H_MPY32 }, { "mpy32us", H_MPY32 },
    { "mpyi", H_MPYI }, { "mpyid", H_MPYID },
    { "mpyhi", H_MPYHI }, { "mpyih", H_MPYHI }, { "mpyhir", H_MPYHIR }, { "mpyihr", H_MPYHIR },
    { "mpyli", H_MPYLI }, { "mpyil", H_MPYLI }, { "mpylir", H_MPYLIR }, { "mpyilr", H_MPYLIR },
    { "mpy2", H_MPY2 }, { "smpy2", H_SMPY2 }, { "mpysu4", H_MPYSU4 }, { "mpyu4", H_MPYU4 },
    { "mpyus4", H_MPYUS4 }, { "smpy32", H_SMPY32 }, { "mpy2ir", H_MPY2IR },
    { "dotp2", H_DOTP2 }, { "dotpn2", H_DOTPN2 }, { "dotprsu2", H_DOTPRSU2 },
    { "dotprus2", H_DOTPRSU2 }, { "dotpnrsu2", H_DOTPNRSU2 }, { "dotpnrus2", H_DOTPNRSU2 },
    { "dotpsu4", H_DOTPSU4 }, { "dotpus4", H_DOTPSU4 }, { "dotpu4", H_DOTPU4 },
    { "ddotp4", H_DDOTP4 }, { "ddotph2", H_DDOTPH2 }, { "ddotpl2", H_DDOTPL2 },
    { "ddotph2r", H_DDOTPH2R }, { "ddotpl2r", H_DDOTPL2R },
    { "cmpy", H_CMPY }, { "cmpyr", H_CMPYR }, { "cmpyr1", H_CMPYR1 },
    { "gmpy", H_GMPY }, { "gmpy4", H_GMPY4 }, { "xormpy", H_XORMPY },
    { "abssp", H_ABSSP }, { "absdp", H_ABSDP }, { "addsp", H_ADDSP }, { "adddp", H_ADDDP },
    { "subsp", H_SUBSP }, { "subdp", H_SUBDP }, { "mpysp", H_MPYSP }, { "mpydp", H_MPYDP },
    { "mpyspdp", H_MPYSPDP }, { "mpysp2dp", H_MPYSP2DP },
    { "cmpeqsp", H_CMPEQSP }, { "cmpgtsp", H_CMPGTSP }, { "cmpltsp", H_CMPLTSP },
    { "cmpeqdp", H_CMPEQDP }, { "cmpgtdp", H_CMPGTDP }, { "cmpltdp", H_CMPLTDP },
    { "intsp", H_INTSP }, { "intspu", H_INTSPU }, { "intdp", H_INTDP }, { "intdpu", H_INTDPU },
    { "spint", H_SPINT }, { "dpint", H_DPINT }, { "sptrunc", H_SPTRUNC }, { "dptrunc", H_DPTRUNC },
    { "spdp", H_SPDP }, { "dpsp", H_DPSP }, { "rcpsp", H_RCPSP }, { "rcpdp", H_RCPDP },
    { "rsqrsp", H_RSQRSP }, { "rsqrdp", H_RSQRDP },
    { "ldb", H_LOAD }, { "ldbu", H_LOAD }, { "ldh", H_LOAD }, { "ldhu", H_LOAD },
    { "ldw", H_LOAD }, { "ldnw", H_LOAD }, { "lddw", H_LOAD }, { "ldndw", H_LOAD },
    { "ll", H_LOAD }, { "cmtl", H_LOAD },
    { "stb", H_STORE }, { "sth", H_STORE }, { "stw", H_STORE }, { "stnw", H_STORE },
    { "stdw", H_STORE }, { "stndw", H_STORE }, { "sl", H_STORE },
    { "b", H_B }, { "bnop", H_BNOP }, { "callp", H_CALLP }, { "bdec", H_BDEC },
    { "bpos", H_BPOS },
    { "sploop", H_SPLOOP }, { "sploopd", H_SPLOOPD }, { "sploopw", H_SPLOOPW },
    { "spkernel", H_SPKERNEL }, { "spkernelr", H_SPKERNELR },
    { "spmask", H_SPMASK }, { "spmaskr", H_SPMASKR },
    { "faddsp", H_ADDSP }, { "fsubsp", H_SUBSP }, { "fadddp", H_ADDDP }, { "fsubdp", H_SUBDP },
    { "fmpydp", H_MPYDP }, { "dmvd", H_DMV },
    { "dadd", H_DADD }, { "dsub", H_DSUB }, { "dsadd", H_DSADD }, { "dssub", H_DSSUB },
    { "daddsp", H_DADDSP }, { "dsubsp", H_DSUBSP }, { "dmpysp", H_DMPYSP }, { "qmpysp", H_QMPYSP }, { "cmpysp", H_CMPYSP },
    { "mpyu2", H_MPYU2 }, { "land", H_LAND }, { "landn", H_LANDN }, { "lor", H_LOR },
    { "dinthsp", H_DINTHSP }, { "dinthspu", H_DINTHSPU }, { "dspint", H_DSPINT },
    { "dsadd2", H_DSADD2 }, { "davgnr2", H_DAVGNR2 }, { "unpkh2", H_UNPKH2 },
    { "dshl2", H_DSHL2 }, { "dcmpgt2", H_DCMPGT2 }, { "dmpy2", H_DMPY2 },
    { "qsmpy32r1", H_QSMPY32R1 },
    { "shl2", H_SHL2 }, { "dpackl4", H_DPACKL4 }, { "dccmpyr1", H_DCCMPYR1 },
    { "dintsp", H_DINTSP }, { "dintspu", H_DINTSPU },
    /* Additional C66x SPRUGH7 SIMD / complex / vector instructions */
    { "dadd2", H_DADD2 }, { "dsub2", H_DSUB2 }, { "dssub2", H_DSSUB2 },
    { "davg2", H_DAVG2 }, { "davgu4", H_DAVGU4 }, { "davgnru4", H_DAVGNRU4 },
    { "dmax2", H_DMAX2 }, { "dmin2", H_DMIN2 }, { "dmaxu4", H_DMAXU4 }, { "dminu4", H_DMINU4 },
    { "dcmpeq2", H_DCMPEQ2 }, { "dcmpeq4", H_DCMPEQ4 }, { "dcmpgtu4", H_DCMPGTU4 },
    { "dapys2", H_DAPYS2 },
    { "dshr", H_DSHR }, { "dshr2", H_DSHR2 }, { "dshru", H_DSHRU }, { "dshru2", H_DSHRU2 },
    { "dpackh2", H_DPACKH2 }, { "dpackhl2", H_DPACKHL2 }, { "dpackl2", H_DPACKL2 },
    { "dpacklh2", H_DPACKLH2 }, { "dpackh4", H_DPACKH4 }, { "dpacklh4", H_DPACKLH4 },
    { "dspacku4", H_DSPACKU4 }, { "dspinth", H_DSPINTH },
    { "dxpnd2", H_DXPND2 }, { "dxpnd4", H_DXPND4 },
    { "unpkbu4", H_UNPKBU4 }, { "unpkhu2", H_UNPKHU2 },
    { "crot90", H_CROT90 }, { "crot270", H_CROT270 },
    { "dcrot90", H_DCROT90 }, { "dcrot270", H_DCROT270 },
    { "dsmpy2", H_DSMPY2 }, { "dmpyu2", H_DMPYU2 }, { "dmpysu4", H_DMPYSU4 },
    { "qmpy32", H_QMPY32 },
    { "dotp4h", H_DOTP4H }, { "dotpsu4h", H_DOTPSU4H },
    { "dcmpy", H_DCMPY }, { "dccmpy", H_DCCMPY }, { "dcmpyr1", H_DCMPYR1 },
    { "cmpy32r1", H_CMPY32R1 }, { "ccmpy32r1", H_CCMPY32R1 },
    { "cmatmpy", H_CMATMPY }, { "ccmatmpy", H_CCMATMPY },
    { "cmatmpyr1", H_CMATMPYR1 }, { "ccmatmpyr1", H_CCMATMPYR1 },
};

/* ------------------------------------------------------------------------ */



/* C6X_HCOUNT builds only: where execution goes, printed by c6x_free. */

/* ------------------------------------------------------------------------ */
/* record (c6x_record_open; read back by c6xreplay.c)                       */


/* ------------------------------------------------------------------------ */
/* API                                                                       */


c6x_core *c6x_new(const c6x_bus *bus)
{
    c6x_core *c = line_alloc(sizeof(*c));
    if (!c)
        return NULL;
    if (bus)
        c->bus = *bus;
    unsigned n = c6x_opcode_count();
    for (unsigned i = 0; i < 2256; i++) {
        if (i >= n && i < 2000)
            continue;
        const char *name = c6x_opcode_name(i);
        c->htab[i] = H_UNIMP;
        for (unsigned k = 0; k < sizeof hmap / sizeof hmap[0]; k++)
            if (!strcmp(hmap[k].name, name)) {
                c->htab[i] = hmap[k].h;
                break;
            }
    }
    c6x_reset(c, 0);
    jit_init(c);
    /* C6X_IDLE_ISR_FAST=1: handlers keep the fast store paths while the
     * busy-wait skip is armed (idle_page_stored). */
    const char *isrf = getenv("C6X_IDLE_ISR_FAST");
    c->idle_isr_fast = isrf && strcmp(isrf, "0");
    return c;
}

void c6x_free(c6x_core *c)
{
    if (!c)
        return;
    c6x_record_close(c);
    jit_free(c);
    kstats_dump_fwd();
#ifdef C6X_HCOUNT
    fprintf(stderr, "paths: fast-packet %llu nop-run %llu spl-fast %llu general %llu | general with "
            "spl active %llu, entry/idle/drain %llu, ifr set but nothing deliverable %llu\n",
            (unsigned long long)hc_path[0], (unsigned long long)hc_path[1], (unsigned long long)hc_path[2],
            (unsigned long long)hc_path[3], (unsigned long long)hc_path[5], (unsigned long long)hc_path[6],
            (unsigned long long)hc_path[7]);
    for (unsigned i = 0; i < 32; i++)
        if (hc_fop[i])
            fprintf(stderr, "fop %2u %llu\n", i, (unsigned long long)hc_fop[i]);
    for (unsigned i = 0; i < H_COUNT; i++)
        if (hc_handler[i])
            fprintf(stderr, "handler %3u %llu\n", i, (unsigned long long)hc_handler[i]);
    fprintf(stderr, "gather: pkc hit %llu, block fallback %llu, uncached cross-block %llu, uncached long %llu\n",
            (unsigned long long)hc_gather[0], (unsigned long long)hc_gather[1],
            (unsigned long long)hc_gather[2], (unsigned long long)hc_gather[3]);
    for (unsigned i = 0; i < 4096; i++)
        if (hc_loops[i].n)
            fprintf(stderr, "loop 0x%08x runs %llu iters %llu cycles %llu hist <2:%llu <4:%llu <8:%llu <16:%llu "
                    "<32:%llu <64:%llu <256:%llu more:%llu\n", hc_loops[i].addr, (unsigned long long)hc_loops[i].n,
                    (unsigned long long)hc_loops[i].iters, (unsigned long long)hc_loops[i].cycles,
                    (unsigned long long)hc_loops[i].hist[0], (unsigned long long)hc_loops[i].hist[1],
                    (unsigned long long)hc_loops[i].hist[2], (unsigned long long)hc_loops[i].hist[3],
                    (unsigned long long)hc_loops[i].hist[4], (unsigned long long)hc_loops[i].hist[5],
                    (unsigned long long)hc_loops[i].hist[6], (unsigned long long)hc_loops[i].hist[7]);
    for (unsigned i = 0; i < HC_PCS; i++)
        if (hc_pcs[i].n)
            fprintf(stderr, "pc %u 0x%08x ii %u dynlen %u %llu\n", hc_pcs[i].kind, hc_pcs[i].pc,
                    hc_pcs[i].ii, hc_pcs[i].dynlen, (unsigned long long)hc_pcs[i].n);
#endif
    for (unsigned i = 0; i < c->nram; i++) {
        ramreg *r = &c->ram[i];
        if (r->fpp) {
            for (uint32_t p = 0; p <= r->size >> FP_PAGE_SHIFT; p++) {
                if (!r->fpp[p])
                    continue;
                for (unsigned f = 0; f < 1u << (FP_PAGE_SHIFT - 5); f++)
                    line_free(r->fpp[p][f]);
                free(r->fpp[p]);
            }
            free(r->fpp);
        }
        int shared = 0;
        for (unsigned j = 0; j < i; j++)
            shared |= c->ram[j].codepage == r->codepage;
        if (!shared)
            free(r->codepage);
    }
    line_free(c);
}

/* Host buffers are identified by the index of their first mapping, which is
 * stable within a core: L2 and its alias share one. */
uint32_t rec_host_id(const c6x_core *c, const ramreg *r)
{
    for (unsigned i = 0; i < c->nram; i++)
        if (c->ram[i].host == r->host && c->ram[i].size == r->size)
            return i;
    return 0;
}

uint64_t c6x_state_hash(const c6x_core *c)
{
    uint64_t h = 1469598103934665603ull;
    const uint8_t *p = (const uint8_t *)c->reg;
    for (size_t i = 0; i < sizeof c->reg; i++)
        h = (h ^ p[i]) * 1099511628211ull;
    p = (const uint8_t *)c->cr;
    for (size_t i = 0; i < sizeof c->cr; i++)
        h = (h ^ p[i]) * 1099511628211ull;
    h = (h ^ c->pc) * 1099511628211ull;
    h = (h ^ c->ifr) * 1099511628211ull;
    return h;
}

int c6x_record_open(c6x_core *c, const char *path)
{
    if (!path || !*path)
        return 0;
    c->rec = fopen(path, "ab");
    if (!c->rec)
        return -1;
    setvbuf(c->rec, NULL, _IOFBF, 1 << 20);
    rec_head(c, REC_NEW);
    c->rec_hash_at = 0;
    return 0;
}

void c6x_record_close(c6x_core *c)
{
    if (c->rec)
        fclose(c->rec);
    c->rec = NULL;
}

void c6x_map_ram(c6x_core *c, uint32_t base, uint32_t size, uint8_t *host)
{
    if (c->nram >= 8)
        return;
    if (c->rec) {
        uint32_t id = c->nram;
        for (unsigned i = 0; i < c->nram; i++)
            if (c->ram[i].host == host && c->ram[i].size == size)
                id = i;
        rec_head(c, REC_MAP);
        fwrite(&base, 4, 1, c->rec);
        fwrite(&size, 4, 1, c->rec);
        fwrite(&id, 4, 1, c->rec);
    }
    uint8_t *cp = NULL;
    for (unsigned i = 0; i < c->nram; i++)
        if (c->ram[i].host == host && c->ram[i].size == size)
            cp = c->ram[i].codepage;
    if (!cp)
        cp = calloc((size >> FP_PAGE_SHIFT) + 1, 1);
    c->ram[c->nram++] = (ramreg){ base, size, host, NULL, cp };
}

static inline uint32_t csr_reset_value(const c6x_core *c)
{
    /* CSR: CPU_ID = 0x15 (C66x), 0x14 (C674x), 0x10 (C64x+); EN = 1 (little-endian). */
    switch (c->isa) {
    case C6X_ISA_C674X: return 0x14000100u;
    case C6X_ISA_C64XP: return 0x10000100u;
    default:            return 0x15000100u;
    }
}

void c6x_reset(c6x_core *c, uint32_t pc)
{
    if (c->rec) {
        /* The program is already in RAM when the chip is reset: keep it. */
        static const uint8_t zero[4096];
        for (unsigned i = 0; i < c->nram; i++) {
            ramreg *r = &c->ram[i];
            uint32_t id = rec_host_id(c, r);
            if (id != i)
                continue;
            for (uint32_t off = 0; off + 4096 <= r->size; off += 4096) {
                if (!memcmp(r->host + off, zero, 4096))
                    continue;
                rec_head(c, REC_PAGE);
                fwrite(&id, 4, 1, c->rec);
                fwrite(&off, 4, 1, c->rec);
                fwrite(r->host + off, 1, 4096, c->rec);
            }
        }
        rec_head(c, REC_RESET);
        fwrite(&pc, 4, 1, c->rec);
    }
    memset(c->reg, 0, sizeof c->reg);
    memset(c->cr, 0, sizeof c->cr);
    memset(c->wqn, 0, sizeof c->wqn);
    c->imm_n = 0;
    c->wmask = 0;
    memset(&c->spl, 0, sizeof c->spl);
    c->cr[CR_CSR] = csr_reset_value(c);
    c->cr[CR_TSR] = 0;                  /* supervisor, GIE off */
    c->cr[CR_IER] = 1;
    c->ifr = 0;
    c->efr = 0;
    c->pc = pc;
    c->mcnop = 0;
    c->pm_resume_at = 0;
    c->spl_irq_pending = 0;
    c->int_entry = 0;
    c->idle = 0;
    c->nbr = 0;
    c->branch_block = 0;
    c->npst = 0;
    c->isr_depth = 0;
    if (c->idle_isr_disarmed) {
        c->idle_isr_disarmed = 0;
        c->idle_armed = 1;
    }
    c->idle_fp = 0;
    c->idle_ret_pending = 0;
}

void c6x_set_irq(c6x_core *c, int line, int level)
{
    uint32_t bit = 1u << line;
    if (c->rec) {
        uint8_t l = (uint8_t)line, v = level != 0;
        rec_head(c, REC_IRQ);
        fwrite(&l, 1, 1, c->rec);
        fwrite(&v, 1, 1, c->rec);
    }
    if (level && !(c->irq_level & bit)) {
        c->ifr |= bit;
        c->irq_level |= bit;
        if (line >= 0 && line < 16)
            c->st.irq_edges[line]++;
    } else if (!level) {
        c->irq_level &= ~bit;
    }
}

static void hook_sync_state(c6x_core *c)
{
    if (c->nhooks == 1) {
        for (unsigned i = 0; i < NHOOK; i++) {
            if (c->hooks[i].fn) {
                c->hook_single_pc = c->hooks[i].pc;
                break;
            }
        }
    }
    /* Re-verify JIT regions against the updated hook set. */
    memset(c->pkc, 0, sizeof c->pkc);
    c->nxpk = 0;
    c->code_gen++;
    c->spl.kr_checked = 0;
}

void c6x_hook_pc(c6x_core *c, uint32_t pc, c6x_hook_fn fn, void *opaque)
{
    if (!fn) {
        c6x_unhook_pc(c, pc);
        return;
    }
    for (unsigned i = 0; i < NHOOK; i++) {
        unsigned k = (pc / 2 + i) & (NHOOK - 1);
        if (!c->hooks[k].fn || c->hooks[k].pc == pc) {
            if (!c->hooks[k].fn)
                c->nhooks++;
            c->hooks[k] = (hook){ pc, fn, opaque };
            hook_sync_state(c);
            return;
        }
    }
}

void c6x_unhook_pc(c6x_core *c, uint32_t pc)
{
    unsigned mask = NHOOK - 1;
    unsigned k = 0;
    int found = 0;
    for (unsigned i = 0; i < NHOOK; i++) {
        k = (pc / 2 + i) & mask;
        if (!c->hooks[k].fn)
            return;
        if (c->hooks[k].pc == pc) {
            found = 1;
            break;
        }
    }
    if (!found)
        return;
    c->hooks[k] = (hook){ 0 };
    c->nhooks--;
    /* Backward-shift subsequent cluster entries so find_hook stays valid. */
    unsigned hole = k;
    for (unsigned step = 1; step < NHOOK; step++) {
        unsigned j = (hole + step) & mask;
        if (!c->hooks[j].fn)
            break;
        unsigned home = (c->hooks[j].pc / 2) & mask;
        if (((j - home) & mask) >= ((j - hole) & mask)) {
            c->hooks[hole] = c->hooks[j];
            c->hooks[j] = (hook){ 0 };
            hole = j;
            step = 0;
        }
    }
    hook_sync_state(c);
}


uint32_t c6x_get_pc(const c6x_core *c) { return c->pc; }
void c6x_set_pc(c6x_core *c, uint32_t pc) { c->pc = pc; c->nbr = 0; c->mcnop = 0; }
uint32_t c6x_get_reg(const c6x_core *c, unsigned r) { return r < C6X_NREGS ? c->reg[r] : 0; }
void c6x_set_reg(c6x_core *c, unsigned r, uint32_t v) { if (r < C6X_NREGS) c->reg[r] = v; }
uint32_t c6x_trap_pc(const c6x_core *c) { return c->trap_pc; }
void c6x_get_stats(const c6x_core *c, c6x_stats *out) { *out = c->st; }
void c6x_set_trace(c6x_core *c, c6x_trace_fn fn, void *opaque) { c->trace = fn; c->trace_opaque = opaque; }
uint32_t c6x_get_exec_pc(const c6x_core *c) { return c->exec_pc; }
uint64_t c6x_get_cycle(const c6x_core *c) { return c->cycle; }

void c6x_set_idle_loop(c6x_core *c, uint32_t head_pc, uint32_t stack_lo,
                        uint32_t stack_hi, int allow_bus_reads)
{
    c->idle_head = head_pc;
    c->idle_slo = stack_lo;
    c->idle_shi = stack_hi;
    c->idle_allow_reads = allow_bus_reads;
    c->idle_armed = 0;
    c->idle_isr_disarmed = 0;
    c->idle_fx = 0;
    c->idle_fp = 0;
    c->idle_isr_hit = 0;
    c->idle_ret_pending = 0;
    idle_rs_clear(c);
}

void c6x_idle_idempotent_write(c6x_core *c, uint32_t addr)
{
    if (c->idle_nidem < IDLE_IDEM)
        c->idle_idem[c->idle_nidem++] = addr;
}

void c6x_skip_cycles(c6x_core *c, uint64_t n)
{
    if (c->rec) {
        rec_head(c, REC_SKIP);
        fwrite(&n, 8, 1, c->rec);
    }
    /* Writes in flight land first, in order, as if the cycles had run. */
    for (unsigned d = 0; d < WQ_SLOTS && n; d++) {
        commit_writes(c);
        c->cycle++;
        n--;
    }
    c->cycle += n;
    c->st.cycles = c->cycle;
}

void c6x_get_idle_info(const c6x_core *c, c6x_idle_info *out) { *out = c->idle_info; }

/* At the loop head: close the iteration that just ended, open the next one.
 * Returns 1 when the ended iteration was a fixed point. */
int idle_check(c6x_core *c)
{
    int idle = 0;
    if (c->idle_armed) {
        c6x_idle_info *ii = &c->idle_info;
        uint8_t why = c->idle_fx;
        if (!why && (c->idle_isr_hit || c->isr_depth))
            why = 4;
        if (c->idle_isr_hit)
            ii->isr_store_hits++;
        if (!why && memcmp(c->reg, c->idle_reg, sizeof c->reg))
            why = 5;
        if (!why)
            for (unsigned s = 0; s < WQ_SLOTS; s++)
                if (c->wqn[s])
                    why = 7;
        ii->iterations++;
        ii->last_iter_cycles = (uint32_t)(c->cycle - c->idle_head_cycle);
        ii->last_reason = why;
        ii->last_addr = c->idle_fx_addr;
        ii->last_pc = c->idle_fx_pc;
        if (!why) {
            ii->idle_hits++;
            idle = 1;
        }
    }
    /* The words a fixed-point pass reads stay in the set; a pass that did
     * something starts it over. */
    if (!idle)
        idle_rs_clear(c);
    c->idle_fp = idle;
    c->idle_armed = 1;
    c->idle_isr_disarmed = 0;
    c->idle_fx = 0;
    c->idle_isr_hit = 0;
    c->idle_head_cycle = c->cycle;
    c->idle_head_irqs = c->st.interrupts;
    memcpy(c->idle_reg, c->reg, sizeof c->reg);
    return idle;
}

#define SNAP_SPAN(first, last)     { offsetof(c6x_core, first),       offsetof(c6x_core, last) + sizeof(((c6x_core *)0)->last) - offsetof(c6x_core, first) }

static const struct { size_t off, len; } snap_spans[] = {
    SNAP_SPAN(cycle, pm_resume_at),
    SNAP_SPAN(br, st),
    SNAP_SPAN(wq, wq),
    SNAP_SPAN(efr, spl_irq_ret),
};

int c6x_quiet(const c6x_core *c)
{
    return !c->spl.active && !c->spl_irq_pending && !c->isr_depth && !c->int_entry;
}

size_t c6x_save(const c6x_core *c, uint8_t *buf)
{
    size_t at = 0;

    for (size_t i = 0; i < sizeof snap_spans / sizeof snap_spans[0]; i++) {
        if (buf)
            memcpy(buf + at, (const uint8_t *)c + snap_spans[i].off, snap_spans[i].len);
        at += snap_spans[i].len;
    }
    return at;
}

void c6x_load(c6x_core *c, const uint8_t *buf)
{
    for (size_t i = 0; i < sizeof snap_spans / sizeof snap_spans[0]; i++) {
        memcpy((uint8_t *)c + snap_spans[i].off, buf, snap_spans[i].len);
        buf += snap_spans[i].len;
    }
    memset(&c->spl, 0, sizeof c->spl);
    for (unsigned i = 0; i < c->nram; i++)
        c6x_invalidate(c, c->ram[i].base, c->ram[i].size);
    c6x_set_idle_loop(c, c->idle_head, c->idle_slo, c->idle_shi, c->idle_allow_reads);
}

void c6x_watch_writes(c6x_core *c, uint32_t lo, uint32_t hi, c6x_watch_fn fn, void *opaque)
{
    c->watch_lo = lo;
    c->watch_hi = hi;
    c->watch_fn = fn;
    c->watch_opaque = opaque;
}



uint32_t c6x_get_creg(const c6x_core *c, unsigned crlo)
{
    return ctrl_read((c6x_core *)c, crlo, c->pc & ~31u);
}

void c6x_set_creg(c6x_core *c, unsigned crlo, uint32_t v) { ctrl_write_now(c, crlo, v); }

static int dbg_read_fp(void *opaque, uint32_t fp_addr, uint8_t fp[32])
{
    c6x_core *c = opaque;
    uint8_t *p = ram_ptr(c, fp_addr, 32);
    if (p) {
        memcpy(fp, p, 32);
        return 0;
    }
    if (!c->bus.read)
        return -1;
    for (unsigned i = 0; i < 32; i += 4) {
        uint32_t w = c->bus.read(c->bus.opaque, fp_addr + i, 4);
        memcpy(fp + i, &w, 4);
    }
    return 0;
}

int c6x_disasm_at(c6x_core *c, uint32_t addr, char *buf, size_t len)
{
    c6x_insn in;
    if (!c || !buf || !len)
        return -1;
    buf[0] = '\0';
    return c6x_decode_isa(dbg_read_fp, c, addr, &in, buf, (unsigned)len,
                          c6x_isa_decode_mode(c->isa));
}

uint32_t c6x_mem_read_dbg(c6x_core *c, uint32_t addr, unsigned size)
{
    if (!c)
        return 0;
    return mem_read(c, addr, size);
}

void c6x_mem_write_dbg(c6x_core *c, uint32_t addr, uint32_t val, unsigned size)
{
    if (!c)
        return;
    mem_write(c, addr, val, size, 0, c->pc);
}

void c6x_set_rcp_exact(c6x_core *c, int exact)
{
    if (c)
        c->rcp_exact = exact ? 1 : 0;
}

void c6x_set_isa(c6x_core *c, c6x_isa isa)
{
    if (!c)
        return;
    uint8_t next = (isa == C6X_ISA_C674X || isa == C6X_ISA_C64XP)
                   ? (uint8_t)isa : (uint8_t)C6X_ISA_C66X;
    c->isa = next;
    c->cr[CR_CSR] = (c->cr[CR_CSR] & 0x00FFFFFFu) | (csr_reset_value(c) & 0xFF000000u);
    for (unsigned i = 0; i < c->nram; i++)
        c6x_invalidate(c, c->ram[i].base, c->ram[i].size);
}

c6x_isa c6x_get_isa(const c6x_core *c)
{
    if (!c)
        return C6X_ISA_C66X;
    if (c->isa == C6X_ISA_C674X)
        return C6X_ISA_C674X;
    if (c->isa == C6X_ISA_C64XP)
        return C6X_ISA_C64XP;
    return C6X_ISA_C66X;
}
