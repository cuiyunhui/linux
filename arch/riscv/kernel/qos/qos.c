// SPDX-License-Identifier: GPL-2.0-only
#include <linux/slab.h>
#include <linux/err.h>
#include <linux/cpu.h>
#include <linux/cpumask.h>
#include <linux/riscv_qos.h>
#include <linux/smp.h>

#include <asm/csr.h>
#include <asm/qos.h>
#include <asm/qos_assoc.h>

#include "internal.h"

/* cached value of srmcfg csr for each cpu */
DEFINE_PER_CPU(u32, cpu_srmcfg);
DEFINE_PER_CPU(u32, cpu_srmcfg_default);

static void qos_set_kernel_assoc(void *data)
{
	unsigned int cpu = smp_processor_id();
	u32 value = *(u32 *)data;

	if (WARN_ON_ONCE(!riscv_qos_assoc_available(cpu)))
		return;
	csr_write(CSR_SRMCFG_ASSOC, value);
	/* Configuration updates are rare; privilege transitions need no fence. */
	mb();
}

void resctrl_arch_configure_kmode_global(const struct cpumask *cpu_mask,
					 u32 closid, bool assign_ctrl,
					 u32 rmid, bool assign_mon,
					 bool enable)
{
	u32 value;

	if (WARN_ON_ONCE((closid & ~SRMCFG_RCID_MASK) ||
			 (rmid & ~SRMCFG_MCID_MASK)))
		return;
	value = closid | (rmid << SRMCFG_MCID_SHIFT);
	if (assign_ctrl)
		value |= SRMCFG_ASSOC_RCID_EN;
	if (assign_mon)
		value |= SRMCFG_ASSOC_MCID_EN;
	if (enable)
		value |= SRMCFG_ASSOC_EN;
	on_each_cpu_mask(cpu_mask, qos_set_kernel_assoc, &value, 1);
}

static int __init qos_arch_late_init(void)
{
	int err;

	if (!riscv_isa_extension_available(NULL, SSQOSID))
		return -ENODEV;

	err = qos_resctrl_setup();
	if (err != 0)
		return err;

	cpuhp_setup_state(CPUHP_AP_ONLINE_DYN, "qos:online", qos_resctrl_online_cpu,
			  qos_resctrl_offline_cpu);

	return err;
}
late_initcall(qos_arch_late_init);
