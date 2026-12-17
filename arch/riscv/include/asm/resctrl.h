/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef _ASM_RISCV_RESCTRL_H
#define _ASM_RISCV_RESCTRL_H

#include <linux/riscv_qos.h>

int resctrl_arch_init_ctrl(u32 closid);

int resctrl_arch_prepare_ctrls(void);
int resctrl_arch_release_ctrl(u32 closid);

#endif /* _ASM_RISCV_RESCTRL_H */
