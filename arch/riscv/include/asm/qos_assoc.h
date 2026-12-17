/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef _ASM_RISCV_QOS_ASSOC_H
#define _ASM_RISCV_QOS_ASSOC_H

#include <linux/types.h>

void riscv_qos_boot_reset(void);
void riscv_qos_cpu_init(void);
void riscv_qos_cpu_release(void);
bool riscv_qos_assoc_available(unsigned int cpu);
bool riscv_qos_assoc_supported(void);

#endif
