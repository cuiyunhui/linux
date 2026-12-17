/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef _ASM_RISCV_QOS_ASSOC_H
#define _ASM_RISCV_QOS_ASSOC_H

#include <linux/types.h>

struct cpumask;

void riscv_qos_boot_reset(void);
void riscv_qos_cpu_init(void);
void riscv_qos_cpu_release(void);
bool riscv_qos_assoc_available(unsigned int cpu);
bool riscv_qos_assoc_supported(void);
int riscv_qos_assoc_configure(const struct cpumask *mask,
			      u32 rcid, bool assign_ctrl,
			      u32 mcid, bool assign_mon, bool enable);

#ifdef CONFIG_ARCH_HAS_CPU_RESCTRL
void riscv_qos_assoc_resctrl_init(void);
#else
static inline void riscv_qos_assoc_resctrl_init(void) { }
#endif

#endif
