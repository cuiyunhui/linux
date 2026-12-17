.. SPDX-License-Identifier: GPL-2.0

======================================
CBQRI bandwidth allocation lifecycle
======================================

CBQRI bandwidth controllers provide allocation entries for each resource
control ID (RCID) and supported access type (AT). The RISC-V resctrl
implementation exposes the DATA reservation as ``MB`` and the per-RCID
competition weight as ``MWEIGHT``. This implementation is a proof of concept
for an extension under review; its discovery encoding and weight ABI still
require upstream agreement.

Allocation states
-----------------

For an independent allocation (``useShared=0``), ``Rbwb`` is its reservation
in bandwidth blocks and ``Mweight`` controls competition for non-reserved
or unused bandwidth:

======================  ======================  ==========================
Rbwb                    Mweight                 State
======================  ======================  ==========================
positive                positive                Reserved, weighted active
positive                zero                    Hard-limit active
zero                    positive                Non-reserved-only active
zero                    zero                    Inactive
======================  ======================  ==========================

An inactive entry consumes no reserved budget and does not compete through
its weight. ``sharedAT`` is ignored when ``useShared=0``. Software may clear
it for readability, but its WARL readback is not an inactive-state condition.
The extension requires that an inactive allocation must not permanently
block a request; it does not guarantee a minimum bandwidth or response time.

On controllers supporting the extension, unused non-root RCIDs are kept
independently inactive. Creating a control group initializes every supported
AT to ``Rbwb=0, Mweight=1, useShared=0`` before task or CPU assignment is
available. The default group, RCID 0, remains active and uses the same
unreserved default when the extension is supported. On legacy controllers,
the default group uses the minimum positive reservation.

The nonzero default weight gives a new group eligibility to compete. Its
share depends on other competing RCIDs and the available non-reserved
bandwidth, so workloads requiring a reservation must configure ``MB``.

Configuration
-------------

Create a group and inspect its initial configuration::

  mount -t resctrl none /sys/fs/resctrl
  mkdir /sys/fs/resctrl/workload
  cat /sys/fs/resctrl/workload/schemata

For an extension-capable controller, the new group reports ``MB=0`` and
``MWEIGHT=1``. A task can be assigned immediately::

  echo <pid> > /sys/fs/resctrl/workload/tasks

Configure a DATA reservation and competition weight as needed::

  echo 'MB:0=20' > /sys/fs/resctrl/workload/schemata
  echo 'MWEIGHT:0=7' > /sys/fs/resctrl/workload/schemata

``MB`` is converted from percentage to reserved blocks using ``NBWBLKS``.
The exposed range fits the ``NBWBLKS`` and ``MRBWB`` limits of every
controller, and its granularity is the smallest positive percentage that
represents a bandwidth block. Requests round up to the next step, capped at
the maximum allowed percentage. The controller checks the allocation
against the sum of unique reservations. The default group and new groups
start with the minimum legal reservation (zero when the extension is
supported), so the default group does not consume the shared reservation
budget.

``MWEIGHT`` remains configurable from zero to 255. Zero is a valid
hard-limit setting when a unique AT has a positive reservation. Weight
updates are applied to all unique AT entries for the RCID, preserving
their reservation and sharing fields. An AT with no reservation becomes
inactive when its weight is set to zero.

The group default is separate from the minimum legal value: supporting
``MWEIGHT=0`` does not require newly created groups to start inactive.
Controllers that do not support the inactive extension use legal positive
reservations. Zero reservations are exposed only if all allocation-capable
bandwidth controllers support the extension.

Controller discovery
--------------------

RQSC controller and resource records are traversed using their encoded
lengths. This PoC binds one processor-cache ID or memory proximity domain
per controller. Multiple descriptors of the same locator are accepted;
controllers describing different locators or unsupported resource types
are skipped. Malformed record lengths cause discovery to fail.

Sharing
-------

Sharing aliases another AT of the same RCID. For example, CODE can use the
DATA allocation through ``useShared=1, sharedAT=0``. Its own reservation and
weight are ignored. A target must be a unique allocation; self-sharing or
sharing a target that is itself shared remains undefined by the base spec.

If DATA becomes inactive, CODE continues to use that inactive allocation.
CODE's stored alias remains unchanged and follows DATA if it is reactivated.
``READ_LIMIT`` reports the stored entry rather than replacing its sharing
fields with the effective target values. Aliases consume no additional
reserved bandwidth.

The current resctrl ABI does not provide an AT sharing command. New groups
use independent defaults; the integration test establishes aliases through
MMIO to exercise their retirement without adding a sharing ABI.

Failure handling and reuse
-------------------------

The inactive cleanup guarantees below apply to allocation-capable bandwidth
controllers that support the extension. On mixed setups, inactive-capable
controllers are cleaned independently while legacy controllers retain legal
positive reservations and their existing retirement behavior.

Group initialization must finish before task or CPU assignment is exposed.
If configuration partly succeeds and later setup fails, all affected
entries are cleaned before the RCID is returned to the free pool. A cleanup
failure keeps the ID pending even though the failed group's directory is
removed. Subsequent allocations retry pending IDs; an ID is reusable only
after verified cleanup succeeds.

Removing a group first moves its tasks and CPU defaults back to the default
group. Software then clears all supported AT entries in every affected
controller to independent inactive allocations. A cleanup error leaves the
group and RCID allocated for retry. Tasks and CPU assignments have already
moved to the default group, so they must be reassigned if the group is used
again.

A dedicated initialization operation sets all supported AT entries to
known independent defaults before ordinary resctrl configuration.
Ordinary weight updates preserve existing sharing. If a weight update
partly fails, schemata reports an active independent AT weight while
keeping the cache invalid until all independent entries agree.

Controller caches are invalidated before configuration and cleanup.
This ensures that a configuration write following partial cleanup
reaches hardware even when
the requested value matches the previous cached value. Caches are reset
after all entries in that controller have been verified inactive.

Unmount cannot propagate every controller cleanup failure. Before each new
mount initializes its ID pool, software verifies and clears all non-root
entries. If cleanup still fails, mounting returns an error and the IDs
cannot be allocated. Successful preparation removes any old aliases before
reuse. This does not imply that an allocation operation drains requests.

Integration validation
----------------------

The optional host-side test is::

  tools/testing/selftests/resctrl/cbqri-inactive-entry.py

Run it with explicit QEMU, kernel, initramfs and firmware paths::

  python3 tools/testing/selftests/resctrl/cbqri-inactive-entry.py \
      --qemu /path/to/qemu-system-riscv64 \
      --kernel /path/to/Image \
      --initrd /path/to/rootfs.cpio \
      --opensbi /path/to/fw_dynamic.bin \
      --firmware /path/to/edk2-riscv-code.fd \
      --output /path/to/results

The initramfs must provide a root shell, ``mount``, ``umount``, ``grep`` and
``devmem``. The test CPU enables Ssqosid and disables Smstateen so the
supplied firmware need not delegate the SRMCFG state-enable bit.

Coverage includes default-group and new-group reservation defaults,
percentage granularity, full reservations, weight updates across ATs,
task and CPU migration, sharing release, mixed-controller cleanup,
partial activation rollback,
failed rollback quarantine, pending-ID recovery, teardown and remount
failure, repeated cleanup failures, non-differentiated controllers, legacy
allocations, mixed and multiple controllers, custom AT initialization
and cleanup, partial update retry after schemata reads, inactive DATA
with independent active CODE, controller range limits and bandwidth-cache
block units and RQSC resource descriptors.

The runner checks allocation readback, expected fault counts and completion
markers, and rejects unexpected kernel failures. These are control-plane
and Linux lifecycle tests; they do not validate a physical bandwidth
arbiter, request throughput, device ID lifetime or firmware delegation.
