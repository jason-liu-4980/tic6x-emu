/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Copyright (C) 2026 kojimako.
 *
 * Raw binary disassembler for TMS320C66x / C674x / C64x+.
 *
 * Usage:
 *   c6xdis [--stats] [--isa c66x|c674x|c64x+] <raw_binary> [base_addr_hex] [max_bytes]
 */
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "c6x_decode.h"

typedef struct {
    const uint8_t *buf;
    uint32_t base;
    uint32_t size;
} RawImg;

static int raw_read_fp(void *opaque, uint32_t fp_addr, uint8_t fp[32])
{
    const RawImg *img = opaque;
    if (fp_addr < img->base || fp_addr - img->base + 32 > img->size)
        return -1;
    memcpy(fp, img->buf + (fp_addr - img->base), 32);
    return 0;
}

int main(int argc, char **argv)
{
    int stats_only = 0;
    unsigned isa_mode = C6X_DECODE_C66X;
    int argi = 1;
    while (argi < argc && argv[argi][0] == '-') {
        if (strcmp(argv[argi], "--stats") == 0) {
            stats_only = 1;
            argi++;
        } else if (strcmp(argv[argi], "--isa") == 0 && argi + 1 < argc) {
            argi++;
            if (strcmp(argv[argi], "c66x") == 0)
                isa_mode = C6X_DECODE_C66X;
            else if (strcmp(argv[argi], "c674x") == 0)
                isa_mode = C6X_DECODE_C674X;
            else if (strcmp(argv[argi], "c64x+") == 0 || strcmp(argv[argi], "c64xp") == 0)
                isa_mode = C6X_DECODE_C64XP;
            else {
                fprintf(stderr, "Unknown --isa '%s' (expected c66x, c674x, or c64x+)\n", argv[argi]);
                return 1;
            }
            argi++;
        } else {
            fprintf(stderr, "Usage: %s [--stats] [--isa c66x|c674x|c64x+] <raw_binary> [base_addr_hex] [max_bytes]\n", argv[0]);
            return 1;
        }
    }
    if (argi >= argc) {
        fprintf(stderr, "Usage: %s [--stats] [--isa c66x|c674x|c64x+] <raw_binary> [base_addr_hex] [max_bytes]\n", argv[0]);
        return 1;
    }

    const char *path = argv[argi++];
    uint32_t base = argi < argc ? (uint32_t)strtoul(argv[argi++], NULL, 0) : 0x00800000u;
    uint32_t limit = argi < argc ? (uint32_t)strtoul(argv[argi++], NULL, 0) : 0u;

    FILE *f = fopen(path, "rb");
    if (!f) {
        perror(path);
        return 1;
    }
    fseek(f, 0, SEEK_END);
    long fsz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (fsz <= 0) {
        fclose(f);
        fprintf(stderr, "Empty or unreadable file: %s\n", path);
        return 1;
    }
    uint8_t *buf = malloc((size_t)fsz);
    if (!buf || fread(buf, 1, (size_t)fsz, f) != (size_t)fsz) {
        free(buf);
        fclose(f);
        fprintf(stderr, "Failed to read %s\n", path);
        return 1;
    }
    fclose(f);

    RawImg img = { buf, base, (uint32_t)fsz };
    uint32_t end = base + (limit && limit < (uint32_t)fsz ? limit : (uint32_t)fsz);
    uint32_t addr = base;
    unsigned long n_insns = 0, n_hdr = 0, n_unk = 0, n_compact = 0;

    while (addr < end) {
        c6x_insn in;
        char text[160];
        int step = c6x_decode_isa(raw_read_fp, &img, addr, &in, text, sizeof(text), isa_mode);
        if (step <= 0)
            step = 4;
        if (in.opc == -2) {
            n_hdr++;
            if (!stats_only)
                printf("%08x  %08x          %s\n", addr, in.opcode, text);
        } else if (in.opc < 0) {
            n_unk++;
            if (!stats_only)
                printf("%08x  %08x  UNK     %s\n", addr, in.opcode, text);
        } else {
            n_insns++;
            if (in.compact)
                n_compact++;
            if (!stats_only) {
                bool par = c6x_prev_parallel(raw_read_fp, &img, addr);
                if (in.size == 2)
                    printf("%08x      %04x  %s%s\n", addr, in.opcode & 0xffffu, par ? "|| " : "   ", text);
                else
                    printf("%08x  %08x  %s%s\n", addr, in.opcode, par ? "|| " : "   ", text);
            }
        }
        addr += (uint32_t)step;
    }

    if (stats_only) {
        unsigned long tot = n_insns + n_unk;
        printf("file=%s size=%ld base=0x%08x insns=%lu compact=%lu headers=%lu unknown=%lu coverage=%.4f%%\n",
               path, fsz, base, n_insns, n_compact, n_hdr, n_unk,
               tot ? 100.0 * (double)n_insns / (double)tot : 100.0);
    }

    free(buf);
    return n_unk ? 2 : 0;
}
