.. SPDX-License-Identifier: GPL-2.0

=========================================
CBQRI bandwidth inactive-entry PoC report
=========================================

Purpose and scope
-----------------

This proof of concept validates the proposed CBQRI bandwidth inactive-entry
control plane and the Linux resource-group lifecycle. A unique entry is
inactive when::

  useShared = 0
  Rbwb      = 0
  Mweight   = 0

``sharedAT`` is ignored with ``useShared=0``. Linux clears it for tidy stored
state, but does not require a particular WARL readback of that ignored field.
An active entry with ``Rbwb=0, Mweight>0`` reserves no bandwidth and competes
for non-reserved or unused bandwidth without a guaranteed minimum.

The PoC checks reset, sharing state, budget accounting, cleanup, error
recovery and RCID reuse. It does not model bandwidth arbitration or measure
performance. ``bc_capabilities.VER=0x11`` remains a provisional discovery
value, subject to ARC confirmation.

Source revisions
----------------

The 2026-12-16 validation used these immutable revisions:

* Linux implementation and integration test:
  ``131fd6b648ebea842e79164529b03df2900fa27c``.
  The recovery implementation is in ``f32384f2d3675aea18ef5e07be5d3795033bc381``;
  the integration script is in ``223fabc3725eead15e25c4c8d05603eb6bf38680``.
* QEMU implementation and qtest:
  ``084af6bdbb994eace8498383674ff8ef56223acc``.
* Proposal clarification:
  ``65d332bf5c60283788319c2a4b90f0319b9e5c86``.

Public branches:

* https://github.com/cuiyunhui/linux/tree/cbqri-inactive-entry-poc
* https://github.com/cuiyunhui/qemu/tree/cbqri-inactive-entry-poc
* https://github.com/cuiyunhui/riscv-cbqri/tree/proposal/bw-inactive-entry-extension

Test environment
----------------

The test ran on an AArch64 host using QEMU riscv64 system emulation, GCC
15.2.1, binutils 2.46, OpenSBI 1.7, EDK2 and an initramfs with a root shell,
``mount``, ``umount``, ``grep`` and ``devmem``. Linux enabled::

  CONFIG_RISCV_ISA_SSQOSID=y
  CONFIG_ACPI=y
  CONFIG_ARCH_HAS_CPU_RESCTRL=y
  CONFIG_PROC_CPU_RESCTRL=y
  CONFIG_RESCTRL_FS=y
  CONFIG_DEVMEM=y
  CONFIG_STRICT_DEVMEM=y
  CONFIG_IO_STRICT_DEVMEM=y

The guest uses ``-cpu max,ssqosid=on,smstateen=off``. Ssqosid is explicitly
enabled for task scheduling to access ``srmcfg``. Smstateen is disabled so
the supplied firmware need not delegate the SRMCFG state-enable bit. This
run does not validate firmware state-enable delegation.

QEMU register-level validation
-----------------------------

Build with Python 3.12 or newer::

  ./configure --python=/path/to/python3.12 \
      --target-list=riscv64-softmmu --disable-docs --disable-werror
  ninja -C build qemu-system-riscv64 tests/qtest/riscv-cbqri-test
  cd build
  QTEST_QEMU_BINARY=./qemu-system-riscv64 tests/qtest/riscv-cbqri-test

All 12 tests passed. Coverage includes:

* legacy rejection of zero-reserved unique entries;
* all four unique allocation states and reserved-budget release;
* independent DATA and CODE entries, including CODE-only controllers;
* reset of every nonzero RCID to independent inactive entries;
* CODE sharing DATA and DATA sharing CODE, target inactivation and
  reactivation, preservation of stored sharing fields, and budget accounting;
* undefined self-sharing, unsupported targets and shared targets; and
* one-shot and repeated cleanup failure injection.

Read-only QOM properties report ``effective-allocation[rcid][at]``. They
resolve an alias to its target for these tests. ``READ_LIMIT`` still returns
the stored entry, including its ``useShared`` and ``sharedAT`` fields.
These diagnostics do not arbitrate request streams.

Linux integration validation
----------------------------

The public script is::

  tools/testing/selftests/resctrl/cbqri-inactive-entry.py

It is an optional host test, installed as a selftest auxiliary file. It
requires explicit paths and is not part of the default guest selftest run.
After building the kernel and QEMU, run::

  python3 tools/testing/selftests/resctrl/cbqri-inactive-entry.py \
      --qemu /path/to/qemu-system-riscv64 \
      --kernel /path/to/Image \
      --initrd /path/to/rootfs.cpio \
      --opensbi /path/to/fw_dynamic.bin \
      --firmware /path/to/edk2-riscv-code.fd \
      --output /path/to/results

The script boots four disposable guests. The controller exposes eight
RCIDs, ``NBWBLKS=1024``, ``MRBWB=819`` and capability value
``0x0000033300040011`` at ``0x04828000``. The kernel command line includes
``iomem=relaxed`` for register inspection.

The current resctrl ABI does not express AT sharing. The test establishes
the relation through ``devmem``, then uses resctrl for configuration and
group removal. This does not add a userspace sharing interface.

The four scenarios passed:

* ``lifecycle``: a running task and CPU 0 are assigned to a group. A CODE
  cleanup failure occurs after DATA has become inactive. The group and
  RCID remain allocated; the task stays alive and moves to the default
  group, and CPU 0 returns to the default CPU mask. Without first reading
  schemata, writing the old ``MB=20, MWEIGHT=7`` restores DATA to
  ``0x007000CC``. A second group receives RCID 2, and retrying removal
  succeeds. The same guest checks clean same-value reuse, both sharing
  directions and 20 create/configure/remove cycles.
* ``unmount``: teardown fails to clear CODE. The next mount clears the
  remaining alias before enabling the ID pool. A new group uses RCID 1
  with both AT entries zero; reactivation leaves CODE independent.
* ``repeated``: one teardown failure is followed by two unsuccessful
  remounts. Each mount remains unavailable while cleanup fails. The next
  mount succeeds and permits clean RCID reuse.
* ``data_failure``: cleanup fails on the first AT. The group and RCID
  remain allocated, the old values can be reprogrammed, and retry succeeds.

Each result log contains ``E2E_PASS:<scenario>``. The runner also requires
the expected number of injected errors and rejects kernel panics, oopses,
warnings and unexpected update or readback failures.

Recovery implementation
-----------------------

``cbqri_bc_release_ctrl()`` invalidates the affected controller's cached
bandwidth configuration before issuing cleanup operations. Successful
cleanup resets its caches to zero. If an operation fails after hardware has
changed, the next configuration write reaches hardware instead of being
skipped as an unchanged value.

``rdtgroup_rmdir_ctrl()`` moves tasks and CPU defaults back to the default
group before calling ``resctrl_arch_release_ctrl()``. An error preserves
the group and its RCID for retry. All supported AT entries are made unique
inactive entries before successful removal frees that identifier.

``resctrl_arch_prepare_ctrls()`` checks every nonzero bandwidth entry before
each resctrl mount initializes the ID pool. This recovers state left by a
failed teardown. If cleanup still fails, the mount returns an error and
cannot allocate IDs. RCID 0 is left active. The new hook is a no-op on x86
and arm64; their existing allocation lifecycle is unchanged.

The final Linux Image and QEMU built successfully. The common resctrl
directory also compiled for ARM64 with MPAM enabled and x86 with CPU resctrl
enabled.

Recorded artifact hashes
------------------------

The final run recorded::

  6693ed9010b8c65fff0fc120a9979050d3af9af1f5f15b6b154b1b2942f940ac  qemu-system-riscv64
  517a523c69d037e06ab4ea56567cd7abb615085e1fe5794f3b355050db6185df  Linux Image
  49bdf7b939bda11321132d1042bf99d7324fb190f1feef423171fed3573f8705  OpenSBI firmware
  ba4f670d3fb251a247b664199ebf35ae55c1e80de7f2e3db15a44a93a5c221fa  initramfs
  c3b779f86671c0cadf9cbdb274917a20210aeceb6f58b42d68406cdddfa48869  EDK2 firmware

Limitations
-----------

This validates allocation control and Linux lifecycle on an emulated
bandwidth controller. It does not validate a physical bandwidth arbiter,
request throughput, firmware state-enable delegation or a new resctrl
sharing ABI. The inactive forward-progress rule remains a specification
requirement, not a measured bandwidth guarantee.
