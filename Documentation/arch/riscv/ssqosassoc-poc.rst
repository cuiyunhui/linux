.. SPDX-License-Identifier: GPL-2.0-only

Experimental supervisor QoS association
=======================================

This PoC builds on upstream Ssqosid support. It requires no CBQRI, cache
allocation or memory bandwidth controller driver. The CSR address, name and
encoding remain provisional.

Registers
---------

The existing ``srmcfg`` CSR at ``0x181`` continues to carry the task RCID
and MCID. The PoC adds one per-hart CSR, ``srmcfg_assoc`` at ``0x182``:

=========== ===========================
Bits        Field
=========== ===========================
11:0        RCID
12          RCID_EN
15:13       Reserved
27:16       MCID
28          MCID_EN
30:29       Reserved
31          ASSOC_EN
63:32       Reserved on RV64
=========== ===========================

In host S-mode with V=0 and ASSOC_EN=1, RCID_EN and MCID_EN independently
select the override IDs. A cleared per-ID enable inherits that ID from
``srmcfg``. U, M, VS and VU modes continue to use ``srmcfg``. An assigned
ID of zero is valid and does not mean inheritance.

Linux integration
-----------------

``riscv_qos_assoc_configure()`` programs a selected set of online harts.
Its caller holds the CPU hotplug read lock. Invalid IDs or inaccessible
CSRs are rejected before programming any hart. Startup, CPU offline,
reboot and kexec handover clear the new state independently of any
resource controller backend.

When a RISC-V backend selects ARCH_HAS_CPU_RESCTRL, this PoC provides the
PLZA v8 ``resctrl_arch_configure_kmode_global()`` hook. The backend calls
``riscv_qos_assoc_resctrl_init()`` before ``resctrl_init()`` to advertise
support. Plain linux-next currently has CPU Ssqosid support but no such
RISC-V resctrl backend, so the CPU tests do not expose resource groups or
report controller monitoring counters.

A backend can reuse the ordinary CTRL_MON and MON groups: a MON child
inherits its parent's RCID and has a distinct MCID. The CPU needs no
additional CSR per monitoring group.

Tests
-----

The ``riscv_qos_assoc`` KUnit suite exercises real CSR state in QEMU. It
covers independent enables, CPU masks, invalid IDs, ID zero, an empty
mask and CPU hotplug, restoring state after each test. No resource
controller is instantiated.

Use a QEMU build with the experimental ``x-ssqosassoc`` CPU property and
set SSQOSASSOC_OPENSBI to its OpenSBI firmware path. Then run::

  tools/testing/kunit/kunit.py run riscv_qos_assoc \
    --arch=riscv --cross_compile=<riscv-toolchain-prefix> \
    --qemu_config=tools/testing/kunit/qemu_configs/riscv_ssqosassoc.py \
    --kunitconfig=arch/riscv/kernel/tests/.kunitconfig.qos_assoc

The QEMU binary must be available through PATH. Set SSQOSASSOC_TRACE to
record ``riscv_qos_assoc_write`` events, or SSQOSASSOC_ENABLE=off to verify
safe skips on hardware without the new extension. The fixture disables
Smstateen, so firmware state-enable delegation is not tested here.
