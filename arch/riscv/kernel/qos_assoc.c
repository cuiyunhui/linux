// SPDX-License-Identifier: GPL-2.0-only
#include <kunit/visibility.h>
#include <linux/bitfield.h>
#include <linux/cpu.h>
#include <linux/cpuhotplug.h>
#include <linux/errno.h>
#include <linux/init.h>
#include <linux/percpu.h>
#include <linux/reboot.h>
#ifdef CONFIG_ARCH_HAS_CPU_RESCTRL
#include <linux/resctrl.h>
#endif
#include <linux/smp.h>

#include <asm/asm-extable.h>
#include <asm/barrier.h>
#include <asm/cpufeature.h>
#include <asm/csr.h>
#include <asm/qos_assoc.h>

static DEFINE_PER_CPU(bool, qos_assoc_available);
static bool boot_assoc_available;
static unsigned int qos_boot_cpu;
static bool qos_assoc_initialized;
static bool qos_kmode_registered;

static bool qos_probe_local(void)
{
#ifdef CONFIG_MMU
	long error = -EOPNOTSUPP;

	if (!riscv_isa_extension_available(NULL, SSQOSASSOC))
		return false;

	/* ISA discovery does not imply firmware has delegated this state. */
	asm volatile("1: csrw " __stringify(CSR_SRMCFG_ASSOC) ", zero\n"
		     "li %0, 0\n"
		     "2:\n"
		     _ASM_EXTABLE(1b, 2b)
		     : "+r" (error) : : "memory");
	return !error;
#else
	return false;
#endif
}

void __init riscv_qos_boot_reset(void)
{
	qos_boot_cpu = raw_smp_processor_id();
	/* Per-CPU areas have not been allocated yet. */
	boot_assoc_available = qos_probe_local();
}

void riscv_qos_cpu_init(void)
{
	this_cpu_write(qos_assoc_available, qos_probe_local());
}

bool riscv_qos_assoc_available(unsigned int cpu)
{
	return per_cpu(qos_assoc_available, cpu);
}

bool riscv_qos_assoc_supported(void)
{
	unsigned int cpu;

	lockdep_assert_cpus_held();
	if (!IS_ENABLED(CONFIG_RISCV_ISA_SSQOSASSOC) ||
	    !qos_assoc_initialized)
		return false;
	for_each_online_cpu(cpu)
		if (!riscv_qos_assoc_available(cpu))
			return false;
	return true;
}
EXPORT_SYMBOL_IF_KUNIT(riscv_qos_assoc_supported);

static void qos_set_assoc(void *data)
{
	csr_write(CSR_SRMCFG_ASSOC, *(u32 *)data);
	/* Configuration writes must complete before the caller returns. */
	mb();
}

/* The caller holds cpus_read_lock(); every selected CPU must be online. */
int riscv_qos_assoc_configure(const struct cpumask *mask,
			      u32 rcid, bool assign_ctrl,
			      u32 mcid, bool assign_mon, bool enable)
{
	unsigned int cpu;
	u32 value;

	lockdep_assert_cpus_held();
	if (!IS_ENABLED(CONFIG_RISCV_ISA_SSQOSASSOC) ||
	    !qos_assoc_initialized)
		return -EOPNOTSUPP;
	if (rcid > FIELD_MAX(SRMCFG_RCID_MASK) ||
	    mcid > FIELD_MAX(SRMCFG_MCID_MASK) ||
	    !cpumask_subset(mask, cpu_online_mask))
		return -EINVAL;
	for_each_cpu(cpu, mask)
		if (!riscv_qos_assoc_available(cpu))
			return -EOPNOTSUPP;

	value = FIELD_PREP(SRMCFG_RCID_MASK, rcid) |
		FIELD_PREP(SRMCFG_MCID_MASK, mcid);
	if (assign_ctrl)
		value |= SRMCFG_ASSOC_RCID_EN;
	if (assign_mon)
		value |= SRMCFG_ASSOC_MCID_EN;
	if (enable)
		value |= SRMCFG_ASSOC_EN;
	on_each_cpu_mask(mask, qos_set_assoc, &value, 1);
	return 0;
}
EXPORT_SYMBOL_IF_KUNIT(riscv_qos_assoc_configure);

void riscv_qos_cpu_release(void)
{
	if (this_cpu_read(qos_assoc_available))
		csr_write(CSR_SRMCFG_ASSOC, 0);
	/* Order the reset before stopping or handing off this hart. */
	mb();
}

static int qos_assoc_online(unsigned int cpu)
{
	riscv_qos_cpu_init();
	if (qos_kmode_registered && !riscv_qos_assoc_available(cpu))
		return -EOPNOTSUPP;
	return 0;
}

static int qos_assoc_offline(unsigned int cpu)
{
	riscv_qos_cpu_release();
	this_cpu_write(qos_assoc_available, false);
	return 0;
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
	int state, ret;

	per_cpu(qos_assoc_available, qos_boot_cpu) = boot_assoc_available;
	if (!riscv_isa_extension_available(NULL, SSQOSASSOC))
		return 0;
	state = cpuhp_setup_state(CPUHP_AP_ONLINE_DYN, "riscv/qos_assoc:online",
				  qos_assoc_online, qos_assoc_offline);
	if (state < 0)
		return state;
	ret = register_reboot_notifier(&qos_reboot_notifier);
	if (ret) {
		cpuhp_remove_state(state);
		return ret;
	}
	qos_assoc_initialized = true;
	return 0;
}
arch_initcall(qos_cpu_state_init);

#ifdef CONFIG_ARCH_HAS_CPU_RESCTRL
void resctrl_arch_configure_kmode_global(const struct cpumask *mask,
					 u32 closid, bool assign_ctrl,
					 u32 rmid, bool assign_mon, bool enable)
{
	WARN_ON_ONCE(riscv_qos_assoc_configure(mask, closid, assign_ctrl,
					       rmid, assign_mon, enable));
}

/* A resctrl backend calls this before resctrl_init(). */
void riscv_qos_assoc_resctrl_init(void)
{
	cpus_read_lock();
	if (riscv_qos_assoc_supported()) {
		resctrl_set_kmode_support(RESCTRL_GLOBAL_ENABLE_PER_CPU);
		qos_kmode_registered = true;
	}
	cpus_read_unlock();
}
#endif /* CONFIG_ARCH_HAS_CPU_RESCTRL */
