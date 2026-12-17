# SPDX-License-Identifier: GPL-2.0

CFLAGS = -g -Wall -O2 -D_FORTIFY_SOURCE=2
CFLAGS += $(KHDR_INCLUDES)

TEST_GEN_PROGS := resctrl_tests

# Optional host integration test; run with explicit QEMU and firmware paths.
TEST_FILES := cbqri-inactive-entry.py

LOCAL_HDRS += $(wildcard *.h)

include ../lib.mk
CFLAGS += -I$(top_srcdir)/tools/include

$(OUTPUT)/resctrl_tests: $(wildcard *.c)
