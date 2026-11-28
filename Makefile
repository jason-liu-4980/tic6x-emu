# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 kojimako.
# Standalone TI C6000 (TMS320C66x / C674x / C64x+) cycle-accurate DSP emulator

O        ?= build
CC       ?= cc
UNAME_S  := $(shell uname -s)
UNAME_M  := $(shell uname -m)
PYTHON   ?= python3

# Auto-detect glib gmodule-2.0 for optional C-JIT loading (set USE_GLIB=0 to disable)
GLIB_CFLAGS := $(shell pkg-config --cflags gmodule-2.0 2>/dev/null)
GLIB_LIBS   := $(shell pkg-config --libs gmodule-2.0 2>/dev/null)
USE_GLIB    ?= $(if $(GLIB_LIBS),1,0)

ifeq ($(UNAME_S)-$(UNAME_M),Darwin-arm64)
ARCH_FLAGS ?= -mcpu=native
else
ARCH_FLAGS ?= -march=native
endif
LTO_FLAGS ?= -flto

CFLAGS ?= -O3 -g -Wall -Wextra -Wno-unused-parameter -Wno-missing-field-initializers
CFLAGS += $(ARCH_FLAGS) $(LTO_FLAGS) -std=gnu11 -Icore -ffp-contract=off -frounding-math -pthread
CFLAGS += -DC6X_JIT_TOOLS=\"$(abspath tools)\" -DC6X_JIT_LIBDIR=\"$(abspath $(O))\" -DC6X_JIT_PYTHON=\"$(PYTHON)\"

CORE_COMMON = \
	core/c6x_decode.c \
	core/c6x_core.c \
	core/c6x_mem.c \
	core/c6x_exec.c \
	core/c6x_step.c

ifeq ($(USE_GLIB),1)
CFLAGS      += -DC6X_ENABLE_JIT=1 $(GLIB_CFLAGS)
CORE_SRCS    = $(CORE_COMMON) core/c6x_jit.c
EXTRA_LIBS   = $(GLIB_LIBS)
else
CFLAGS      += -DC6X_ENABLE_JIT=0
CORE_SRCS    = $(CORE_COMMON) core/c6x_jit_stub.c
EXTRA_LIBS   =
endif

CORE_OBJS = $(patsubst core/%.c,$(O)/%.o,$(CORE_SRCS))
HDRS      = $(wildcard core/*.h core/binutils/*.h)

.PHONY: all clean test ext-test vm-test c66x-test c674x-test c64xp-test cgt-test

all: $(O)/libc6x.so $(O)/c6xdis $(O)/ext_test

$(O):
	mkdir -p $(O)

$(O)/%.o: core/%.c $(HDRS) | $(O)
	$(CC) $(CFLAGS) -fPIC -c $< -o $@

$(O)/libc6x.so: $(CORE_OBJS) | $(O)
	$(CC) $(CFLAGS) -fPIC -shared $(CORE_OBJS) -o $@ -lm $(EXTRA_LIBS)
ifeq ($(UNAME_S),Darwin)
	ln -sf libc6x.so $(O)/libc6x.dylib
endif

$(O)/c6xdis: tools/c6xdis.c $(O)/c6x_decode.o | $(O)
	$(CC) $(CFLAGS) $^ -o $@

$(O)/ext_test: tests/ext_test.c $(CORE_OBJS) | $(O)
	$(CC) $(CFLAGS) $^ -o $@ -lm $(EXTRA_LIBS)

ext-test: $(O)/ext_test
	$(O)/ext_test

vm-test: all
	TIC6X_LIB=$(abspath $(O)/libc6x.so) TIC6X_DIS=$(abspath $(O)/c6xdis) $(PYTHON) tests/run_vm_tests.py

c66x-test: all
	TIC6X_LIB=$(abspath $(O)/libc6x.so) TIC6X_DIS=$(abspath $(O)/c6xdis) $(PYTHON) tests/run_c66x_tests.py

c674x-test: all
	TIC6X_LIB=$(abspath $(O)/libc6x.so) TIC6X_DIS=$(abspath $(O)/c6xdis) $(PYTHON) tests/run_c674x_tests.py

c64xp-test: all
	TIC6X_LIB=$(abspath $(O)/libc6x.so) TIC6X_DIS=$(abspath $(O)/c6xdis) $(PYTHON) tests/run_c64xp_tests.py

# Unit and VM tests (no TI toolchain required)
test: ext-test vm-test

# TI C6000 CGT ELF32 tests for C66x, C674x, and C64x+ (requires TI_CGT_C6000)
cgt-test: c66x-test c674x-test c64xp-test

clean:
	rm -rf $(O)
