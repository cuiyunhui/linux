# SPDX-License-Identifier: GPL-2.0-only
"""Test experimental supervisor QoS association without resource controllers."""

from ..qemu_config import QemuArchParams
import os

opensbi = os.environ.get('SSQOSASSOC_OPENSBI',
                         '/usr/share/qemu/opensbi-riscv64-generic-fw_dynamic.bin')
enabled = os.environ.get('SSQOSASSOC_ENABLE', 'on')
trace = os.environ.get('SSQOSASSOC_TRACE')
params = ['-machine', 'virt', '-cpu',
          'max,ssqosid=on,smstateen=off,x-ssqosassoc=' + enabled,
          '-smp', '2', '-bios', opensbi]
if trace:
    params += ['-trace', 'enable=riscv_qos_assoc_write,file=' + trace]

QEMU_ARCH = QemuArchParams(
    linux_arch='riscv',
    kconfig='CONFIG_ARCH_VIRT=y\nCONFIG_SERIAL_8250=y\n'
            'CONFIG_SERIAL_8250_CONSOLE=y\nCONFIG_SERIAL_OF_PLATFORM=y\n'
            'CONFIG_SERIAL_EARLYCON_RISCV_SBI=y\n',
    qemu_arch='riscv64',
    kernel_path='arch/riscv/boot/Image',
    kernel_command_line='console=ttyS0 earlycon=sbi loglevel=7',
    extra_qemu_params=params,
)
