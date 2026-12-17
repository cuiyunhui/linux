// SPDX-License-Identifier: GPL-2.0-only
#include <kunit/test.h>
#include <linux/cpu.h>
#include <linux/module.h>
#include <linux/smp.h>

#include <asm/csr.h>
#include <asm/qos_assoc.h>

struct assoc_test_ctx {
	unsigned long saved[NR_CPUS];
	unsigned long observed[NR_CPUS];
	struct cpumask saved_cpus;
	struct cpumask observed_cpus;
	int offline_cpu;
	bool saved_valid;
};

static void save_state(void *data)
{
	struct assoc_test_ctx *ctx = data;
	unsigned int cpu = smp_processor_id();

	ctx->saved[cpu] = csr_read(CSR_SRMCFG_ASSOC);
}

static void read_state(void *data)
{
	struct assoc_test_ctx *ctx = data;

	ctx->observed[smp_processor_id()] = csr_read(CSR_SRMCFG_ASSOC);
}

static void restore_state(void *data)
{
	struct assoc_test_ctx *ctx = data;

	csr_write(CSR_SRMCFG_ASSOC, ctx->saved[smp_processor_id()]);
}

static int configure(const struct cpumask *mask, u32 rcid, bool ctrl,
		     u32 mcid, bool mon, bool enable)
{
	int ret;

	cpus_read_lock();
	ret = riscv_qos_assoc_configure(mask, rcid, ctrl, mcid, mon, enable);
					cpus_read_unlock();
	return ret;
}

static void expect_state(struct kunit *test, const struct cpumask *selected,
			 unsigned long selected_value, unsigned long other_value)
{
	struct assoc_test_ctx *ctx = test->priv;
	unsigned int cpu;

	cpus_read_lock();
	cpumask_copy(&ctx->observed_cpus, cpu_online_mask);
	on_each_cpu(read_state, ctx, 1);
	cpus_read_unlock();
	for_each_cpu(cpu, &ctx->observed_cpus)
		KUNIT_EXPECT_EQ_MSG(test, ctx->observed[cpu],
				    cpumask_test_cpu(cpu, selected) ?
				    selected_value : other_value, "CPU %u", cpu);
}

static int assoc_test_init(struct kunit *test)
{
	struct assoc_test_ctx *ctx;
	int ret;
	bool supported;

	ctx = kunit_kzalloc(test, sizeof(*ctx), GFP_KERNEL);
	KUNIT_ASSERT_NOT_NULL(test, ctx);
	ctx->offline_cpu = -1;
	test->priv = ctx;
	cpus_read_lock();
	supported = riscv_qos_assoc_supported();
	if (!supported) {
		cpus_read_unlock();
		kunit_skip(test, "Ssqosassoc CSR is unavailable");
	}
	cpumask_copy(&ctx->saved_cpus, cpu_online_mask);
	on_each_cpu(save_state, ctx, 1);
	ctx->saved_valid = true;
	ret = riscv_qos_assoc_configure(cpu_online_mask, 0, false,
					0, false, false);
	cpus_read_unlock();
	return ret;
}

static void assoc_test_exit(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;
	struct cpumask restore_cpus;
	int ret;

	if (!ctx || !ctx->saved_valid)
		return;
	if (ctx->offline_cpu >= 0) {
		ret = add_cpu(ctx->offline_cpu);
		KUNIT_EXPECT_EQ_MSG(test, ret, 0, "restore CPU %d", ctx->offline_cpu);
	}
	cpus_read_lock();
	cpumask_and(&restore_cpus, &ctx->saved_cpus, cpu_online_mask);
	on_each_cpu_mask(&restore_cpus, restore_state, ctx, 1);
	cpus_read_unlock();
}

static void allocation_only(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;

	KUNIT_ASSERT_EQ(test, configure(&ctx->saved_cpus, 7, true,
					11, false, true), 0);
	expect_state(test, &ctx->saved_cpus, 0x800b1007UL, 0);
}

static void monitoring_only(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;

	KUNIT_ASSERT_EQ(test, configure(&ctx->saved_cpus, 7, false,
					11, true, true), 0);
	expect_state(test, &ctx->saved_cpus, 0x900b0007UL, 0);
}

static void both_ids(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;

	KUNIT_ASSERT_EQ(test, configure(&ctx->saved_cpus, 7, true,
					11, true, true), 0);
	expect_state(test, &ctx->saved_cpus, 0x900b1007UL, 0);
}

static void disabled_preserves_configuration(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;

	KUNIT_ASSERT_EQ(test, configure(&ctx->saved_cpus, 7, true,
					11, true, false), 0);
	expect_state(test, &ctx->saved_cpus, 0x100b1007UL, 0);
}

static void cpu_mask_preserves_other_harts(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;
	unsigned int cpu = cpumask_first(&ctx->saved_cpus);

	KUNIT_ASSERT_EQ(test, configure(cpumask_of(cpu), 7, true,
					11, true, true), 0);
	expect_state(test, cpumask_of(cpu), 0x900b1007UL, 0);
}

static void invalid_rcid_does_not_write(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;

	KUNIT_EXPECT_EQ(test, configure(&ctx->saved_cpus, 0x1000, true,
					11, true, true), -EINVAL);
	expect_state(test, &ctx->saved_cpus, 0, 0);
}

static void invalid_mcid_does_not_write(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;

	KUNIT_EXPECT_EQ(test, configure(&ctx->saved_cpus, 7, true,
					0x1000, true, true), -EINVAL);
	expect_state(test, &ctx->saved_cpus, 0, 0);
}

static void zero_ids_are_assignments(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;

	KUNIT_ASSERT_EQ(test, configure(&ctx->saved_cpus, 0, true,
					0, true, true), 0);
	expect_state(test, &ctx->saved_cpus, 0x90001000UL, 0);
}

static void empty_cpu_mask_is_noop(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;
	struct cpumask empty;

	cpumask_clear(&empty);
	KUNIT_ASSERT_EQ(test, configure(&ctx->saved_cpus, 7, true,
					11, true, true), 0);
	KUNIT_ASSERT_EQ(test, configure(&empty, 3, true, 5, true, true), 0);
	expect_state(test, &ctx->saved_cpus, 0x900b1007UL, 0);
}

static void cpu_hotplug_resets_association(struct kunit *test)
{
	struct assoc_test_ctx *ctx = test->priv;
	unsigned int cpu = cpumask_next(cpumask_first(&ctx->saved_cpus),
				       &ctx->saved_cpus);
	int ret;

	if (cpu >= nr_cpu_ids)
		kunit_skip(test, "Two online CPUs are required");
	KUNIT_ASSERT_EQ(test, configure(&ctx->saved_cpus, 7, true,
					11, true, true), 0);
	ret = remove_cpu(cpu);
	KUNIT_ASSERT_EQ(test, ret, 0);
	ctx->offline_cpu = cpu;
	KUNIT_EXPECT_FALSE(test, cpu_online(cpu));
	ret = add_cpu(cpu);
	KUNIT_ASSERT_EQ(test, ret, 0);
	ctx->offline_cpu = -1;
	KUNIT_EXPECT_TRUE(test, cpu_online(cpu));
	expect_state(test, cpumask_of(cpu), 0, 0x900b1007UL);
}

static struct kunit_case assoc_cases[] = {
	KUNIT_CASE(allocation_only),
	KUNIT_CASE(monitoring_only),
	KUNIT_CASE(both_ids),
	KUNIT_CASE(disabled_preserves_configuration),
	KUNIT_CASE(cpu_mask_preserves_other_harts),
	KUNIT_CASE(invalid_rcid_does_not_write),
	KUNIT_CASE(invalid_mcid_does_not_write),
	KUNIT_CASE(zero_ids_are_assignments),
	KUNIT_CASE(empty_cpu_mask_is_noop),
	KUNIT_CASE(cpu_hotplug_resets_association),
	{}
};

static struct kunit_suite assoc_suite = {
	.name = "riscv_qos_assoc",
	.init = assoc_test_init,
	.exit = assoc_test_exit,
	.test_cases = assoc_cases,
};

kunit_test_suite(assoc_suite);

MODULE_IMPORT_NS("EXPORTED_FOR_KUNIT_TESTING");
MODULE_DESCRIPTION("Experimental RISC-V supervisor QoS association tests");
MODULE_LICENSE("GPL");
