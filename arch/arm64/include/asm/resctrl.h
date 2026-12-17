/* SPDX-License-Identifier: GPL-2.0 */
#include <linux/arm_mpam.h>

static inline int resctrl_arch_init_ctrl(u32 closid)
{
	return 0;
}

static inline int resctrl_arch_prepare_ctrls(void)
{
	return 0;
}

static inline int resctrl_arch_release_ctrl(u32 closid)
{
	return 0;
}
