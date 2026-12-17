// SPDX-License-Identifier: GPL-2.0-only
#include <linux/cpu.h>
#include <linux/errno.h>
#include <linux/init.h>
#include <linux/percpu.h>
#include <linux/reboot.h>
#include <linux/smp.h>

#include <asm/asm-extable.h>
#include <asm/barrier.h>
#include <asm/cpufeature.h>
#include <asm/csr.h>
#include <asm/qos_assoc.h>

static DEFINE_PER_CPU(bool, qos_assoc_available);
static bool boot_assoc_available;
static unsigned int qos_boot_cpu;

static void qos_probe_local(bool *assoc)
{
	*assoc = false;
#ifdef CONFIG_MMU
	if (riscv_isa_extension_available(NULL, SSQOSASSOC)) {
		long error = -EOPNOTSUPP;

		/* ISA discovery does not imply firmware has delegated this state. */
		asm volatile("1: csrw " __stringify(CSR_SRMCFG_ASSOC) ", zero\n"
			     "li %0, 0\n"
			     "2:\n"
			     _ASM_EXTABLE(1b, 2b)
			     : "+r" (error) : : "memory");
		*assoc = !error;
	}
#endif
}

void __init riscv_qos_boot_reset(void)
{
	qos_boot_cpu = raw_smp_processor_id();
	/* Per-CPU areas have not been allocated yet. */
	qos_probe_local(&boot_assoc_available);
}

void riscv_qos_cpu_init(void)
{
	bool assoc;

	qos_probe_local(&assoc);
	this_cpu_write(qos_assoc_available, assoc);
}

bool riscv_qos_assoc_available(unsigned int cpu)
{
	return per_cpu(qos_assoc_available, cpu);
}

bool riscv_qos_assoc_supported(void)
{
	unsigned int cpu;

	if (!riscv_isa_extension_available(NULL, SSQOSASSOC))
		return false;
	for_each_online_cpu(cpu)
		if (!riscv_qos_assoc_available(cpu))
			return false;
	return true;
}

void riscv_qos_cpu_release(void)
{
	if (this_cpu_read(qos_assoc_available))
		csr_write(CSR_SRMCFG_ASSOC, 0);
	/* Handover must not leave earlier requests using a recycled identity. */
	mb();
}

static void qos_release_one(void *unused)
{
	riscv_qos_cpu_release();
}

static int qos_reboot(struct notifier_block *nb, unsigned long action, void *data)
{
	on_each_cpu(qos_release_one, NULL, 1);
	return NOTIFY_DONE;
}

static struct notifier_block qos_reboot_notifier = {
	.notifier_call = qos_reboot,
};

static int __init qos_cpu_state_init(void)
{
	per_cpu(qos_assoc_available, qos_boot_cpu) = boot_assoc_available;
	return register_reboot_notifier(&qos_reboot_notifier);
}
arch_initcall(qos_cpu_state_init);
