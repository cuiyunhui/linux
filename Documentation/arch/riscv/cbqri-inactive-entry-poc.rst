.. SPDX-License-Identifier: GPL-2.0

=========================================
CBQRI bandwidth inactive-entry PoC report
=========================================

Purpose
-------

This document records a functional proof of concept for the proposed CBQRI
bandwidth inactive-entry extension.  The extension defines the following
unique allocation as inactive::

  useShared = 0
  Rbwb      = 0
  Mweight   = 0

The ``sharedAT`` field has no effect when ``useShared`` is zero.  An
inactive entry is therefore fully determined by the three fields above.
The Linux PoC also clears ``sharedAT`` when it retires an entry so that
the stored register reads back as zero, but no hardware behavior depends
on that value.

A unique entry with ``Rbwb=0`` and ``Mweight>0`` remains active.  It reserves
no bandwidth and competes only for non-reserved or unused bandwidth according
to ``Mweight``; no minimum bandwidth is guaranteed.

The PoC validates the controller and operating-system control plane.  It does
not validate bandwidth performance and does not define an arbitration
algorithm.  The discovery value ``bc_capabilities.VER=0x11`` is provisional
and remains subject to ARC confirmation.

Source revisions
----------------

The recorded validation used these immutable revisions:

* Linux implementation:
  ``04134b28c53ad684e11be1777dcd1bfb6fb120bd``
  (``e1475c3393857fb8b14be827bacad2ba64deb2bf`` plus the ``sharedAT``
  cleanup)
* QEMU implementation and tests:
  ``861175df9d404fe434a8bf3275eb5c6104517236``
  (reset, shared-allocation diagnostics, and fault injection on top of
  ``37a1e8d97d31433cf4a454f4756d256f3b1755e1``)
* QEMU upstream base:
  ``1df256f5968e9f7c3c4533a1383b071c044a36d6``
* Proposal:
  ``9f518cd1b63c850678c4f4e3ea9425db4ccb5fca``

The QEMU branch replays the latest clean CBQRI and RQSC controller work from
Drew Fustini's public development branch on the upstream base above.  It does
not include monitoring simulation, Device Tree experiments, local scripts, or
WIP/NFU commits.  This test instantiates only a bandwidth controller, so the
experimental capacity-controller PPTT topology patches are not required.

The source branches are:

* https://github.com/cuiyunhui/qemu/tree/cbqri-inactive-entry-poc
* https://github.com/cuiyunhui/linux/tree/cbqri-inactive-entry-poc

Test environment
----------------

The test was run on an AArch64 host with:

* QEMU system emulation for ``riscv64-softmmu``;
* OpenSBI 1.8.1 from the QEMU source tree;
* EDK2 firmware;
* a RISC-V initramfs containing ``mount`` and ``devmem``; and
* GCC 15.2.1 and binutils 2.46 for the Linux build.

The Linux configuration enabled at least::

  CONFIG_RISCV_ISA_SSQOSID=y
  CONFIG_ACPI=y
  CONFIG_ARCH_HAS_CPU_RESCTRL=y
  CONFIG_PROC_CPU_RESCTRL=y
  CONFIG_RESCTRL_FS=y
  CONFIG_DEVMEM=y
  CONFIG_STRICT_DEVMEM=y
  CONFIG_IO_STRICT_DEVMEM=y

QEMU register-level validation
------------------------------

Build QEMU and the CBQRI qtest::

  ./configure \
    --python=/path/to/python3.12 \
    --target-list=riscv64-softmmu \
    --disable-docs \
    --disable-werror
  ninja -C build qemu-system-riscv64 tests/qtest/riscv-cbqri-test

Run the test::

  cd build
  QTEST_QEMU_BINARY=./qemu-system-riscv64 \
    tests/qtest/riscv-cbqri-test --tap -k

Expected result::

  1..11
  ok 1 /riscv64/riscv/cbqri/inactive-failure
  ok 2 /riscv64/riscv/cbqri/code-shares-data
  ok 3 /riscv64/riscv/cbqri/data-shares-code
  ok 4 /riscv64/riscv/cbqri/undefined-sharing
  ok 5 /riscv64/riscv/cbqri/reset
  ok 6 /riscv64/riscv/cbqri/legacy-reset
  ok 7 /riscv64/riscv/cbqri/reset-without-at
  ok 8 /riscv64/riscv/cbqri/legacy-rejects-zero-rbwb
  ok 9 /riscv64/riscv/cbqri/inactive-entry
  ok 10 /riscv64/riscv/cbqri/access-types
  ok 11 /riscv64/riscv/cbqri/code-only-access-type

The tests cover:

* CBQRI 1.0 rejection of a zero-``Rbwb`` unique allocation;
* discovery of the provisional inactive-entry version;
* active-to-inactive and inactive-to-active transitions;
* release and reallocation of the controller-wide reserved budget;
* acceptance and readback of an active ``Rbwb=0, Mweight>0`` entry;
* an inactive entry with a non-zero ignored ``sharedAT`` field;
* independent DATA and CODE entries;
* a controller supporting CODE but not DATA;
* reset of non-zero RCIDs to independent inactive entries, including the
  legacy and no-AT configurations;
* effective-allocation diagnostics for CODE->DATA and DATA->CODE sharing,
  including inactive targets, reactivation, and undefined aliases; and
* a one-shot injected CONFIG_LIMIT failure used by the Linux retry test.

Linux end-to-end validation
---------------------------

QEMU configuration
------------------

The bandwidth controller was instantiated with::

  -device riscv.cbqri.bandwidth,\
  max_mcids=256,max_rcids=8,nbwblks=1024,mrbwb=819,\
  inactive-entry=on,\
  mon_op_config_event=off,mon_op_read_counter=off,\
  mon_evt_id_none=off,mon_evt_id_rdwr_count=off,\
  mon_evt_id_rdonly_count=off,mon_evt_id_wronly_count=off,\
  mmio_base=0x04828000

The kernel command line included ``iomem=relaxed`` so that ``devmem`` could be
used to inspect the emulated controller during validation.

Discovery
~~~~~~~~~

The guest reported::

  RQSC controllers: total=1 cache=0 bw=1
  CBQRI controllers: total=1 cache=0 bw=1
  exposed: alloc=1 mon=0 cdp_l2=0 cdp_l3=0

The capability register at ``0x04828000`` returned::

  0x0000033300040011

The low byte is the provisional version ``0x11``.  ``NBWBLKS`` is 1024 and
``MRBWB`` is 819.

Initial inactive state
~~~~~~~~~~~~~~~~~~~~~~

The resctrl filesystem was mounted and reported eight control IDs::

  mkdir -p /sys/fs/resctrl
  mount -t resctrl none /sys/fs/resctrl
  cat /sys/fs/resctrl/info/MB/num_closids

The root group started active::

  MWEIGHT:0=255
       MB:0=80

After reducing the root reservation and creating a child group::

  echo 'MB:0=40' > /sys/fs/resctrl/schemata
  mkdir /sys/fs/resctrl/group_a
  cat /sys/fs/resctrl/group_a/schemata

the new group started inactive::

  MWEIGHT:0=0
       MB:0=0

Activation and readback
~~~~~~~~~~~~~~~~~~~~~~~

The group was activated with::

  echo 'MB:0=20' > /sys/fs/resctrl/group_a/schemata
  echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_a/schemata

``READ_LIMIT`` for RCID 1 and DATA returned::

  0x00000000007000CC

This corresponds to ``Mweight=7`` and ``Rbwb=204``.  A separate CODE entry was
configured as ``Mweight=3, Rbwb=50`` and read back as::

  0x0000000000300032

Retirement and reuse
~~~~~~~~~~~~~~~~~~~~

After removing the group::

  rmdir /sys/fs/resctrl/group_a

``READ_LIMIT`` returned zero for both RCID 1 entries::

  DATA: 0x0000000000000000
  CODE: 0x0000000000000000

A new group reused RCID 1.  Writing the same ``MB=20`` value used by the old
group produced ``Rbwb=0xCC`` again.  This verifies that hardware state and the
Linux control-value cache were both updated during retirement.

Sharing lifecycle validation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Because the current resctrl ABI has no interface to create an AT-to-AT
sharing relation, the guest test writes ``BC_BW_ALLOC`` and
``BC_ALLOC_CTL`` through ``devmem`` to establish the relation, then drives
group creation and removal through resctrl.

Four scenarios ran in one guest boot:

* CODE->DATA sharing followed by group removal.  The driver retired DATA
  first and CODE second; both ``READ_LIMIT`` values returned zero, so the
  alias was released.
* An injected one-shot CONFIG_LIMIT failure on the CODE retirement.  The
  ``rmdir`` failed, the group remained present, DATA was already inactive,
  and CODE still held ``useShared=1``.  A second group was created and
  received RCID 2, proving that RCID 1 had not been freed.  Removing the
  second group and retrying the first ``rmdir`` succeeded.
* Reuse of RCID 1 after a successful release.  The new group reported
  ``MB:0=0`` and ``MWEIGHT:0=0``, both AT entries read zero, and activating
  it wrote the expected ``Rbwb`` value.
* DATA->CODE sharing followed by group removal.  DATA was retired first;
  clearing ``useShared`` and ``sharedAT`` made the final readback zero.

The guest printed ``E2E_PASS:inactive_sharing_lifecycle``.

Repeated lifecycle test
~~~~~~~~~~~~~~~~~~~~~~~

The following sequence completed 20 times::

  i=1
  while [ $i -le 20 ]; do
      mkdir /sys/fs/resctrl/cycle || break
      echo 'MB:0=20' > /sys/fs/resctrl/cycle/schemata || break
      rmdir /sys/fs/resctrl/cycle || break
      i=$((i + 1))
  done
  echo CYCLES_COMPLETED=$((i - 1))

The result was::

  CYCLES_COMPLETED=20

The final DATA and CODE entries were both zero.  Apart from the intentionally
injected one-shot failure, the kernel log contained no ``failed with status``,
``update failed``, or ``inactive readback failed`` messages.

Recorded result
---------------

The following checks passed:

* QEMU build on the recorded upstream base;
* QEMU register-level tests: 11/11;
* Linux RISC-V Image build with GCC 15.2.1;
* ARM64 MPAM/resctrl build of the common release hook;
* RQSC and CBQRI discovery;
* inactive group creation;
* DATA and CODE cleanup;
* same-value RCID reuse;
* 20 repeated create/configure/remove/reuse cycles;
* bidirectional sharing release on group removal;
* RCID retention and retry after an injected cleanup failure; and
* clean RCID reuse after release.

Artifact hashes from the recorded run::

  99f1dbc0d041a7d58d834cba24397bec5fcb0b91b4e72716c997557d0a48328a  qemu-system-riscv64
  d9deadb40b857244803a8d093afbf5fb55588c780373d14ed3b09351215a1d39  Linux Image
  49bdf7b939bda11321132d1042bf99d7324fb190f1feef423171fed3573f8705  OpenSBI firmware
  ba4f670d3fb251a247b664199ebf35ae55c1e80de7f2e3db15a44a93a5c221fa  initramfs
  c3b779f86671c0cadf9cbdb274917a20210aeceb6f58b42d68406cdddfa48869  EDK2 firmware

Limitations
-----------

The PoC does not implement or validate a cycle-accurate bandwidth arbiter and
makes no performance claim.  The QEMU sharing model exposes effective
allocations only through a read-only QOM diagnostic; it does not arbitrate
between competing request streams.
