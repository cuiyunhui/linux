#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Run optional CBQRI inactive-entry integration tests on a QEMU host.

The initramfs must provide a root shell, mount, umount, grep and devmem.
AT sharing is established through MMIO because resctrl has no sharing ABI.
This exercises allocation state and Linux lifecycle, not bandwidth arbitration.
"""

import argparse
import base64
from dataclasses import dataclass
import os
from pathlib import Path
import pty
import re
import select
import subprocess
import time


COMMON = r"""
fail() { echo E2E_FAIL:$1; sleep 1; poweroff -f; exit 1; }
read_entry() {
    /sbin/devmem 0x04828018 64 "$1" >/dev/null || fail read_ctl
    ctl=$(/sbin/devmem 0x04828018 64) || fail read_status
    [ $(((ctl >> 32) & 127)) -eq 1 ] || fail bad_read_status_$ctl
    alloc=$(/sbin/devmem 0x04828020 64) || fail read_alloc
}
config_entry() {
    /sbin/devmem 0x04828020 64 "$2" >/dev/null || fail write_operand
    /sbin/devmem 0x04828018 64 "$1" >/dev/null || fail config_ctl
    ctl=$(/sbin/devmem 0x04828018 64) || fail config_status
    [ $(((ctl >> 32) & 127)) -eq 1 ] || fail bad_config_status_$ctl
}
assert_entry() {
    read_entry "$1"
    [ $((alloc)) -eq $(($2)) ] || fail entry_$1_expected_$2_actual_$alloc
}
assert_clean() {
    assert_entry 0x102 0
    assert_entry 0x122 0
}
assert_active_default() {
    assert_entry 0x102 0x00100000
    assert_entry 0x122 0x00100000
}
new_group() {
    mkdir /sys/fs/resctrl/$1 || fail create_$1
    assert_active_default
    echo 'MB:0=20' > /sys/fs/resctrl/$1/schemata || fail mb_$1
    echo 'MWEIGHT:0=7' > /sys/fs/resctrl/$1/schemata || fail weight_$1
}
mkdir -p /sys/fs/resctrl || fail mountpoint
mount -t resctrl none /sys/fs/resctrl || fail mount
caps=$(/sbin/devmem 0x04828000 64) || fail capabilities
[ $((caps)) -eq $((0x0000033300040011)) ] || fail caps_$caps
[ "$(cat /sys/fs/resctrl/info/MB/num_closids)" = 8 ] || fail closids
assert_entry 0x702 0
assert_entry 0x722 0
"""

LIFECYCLE = COMMON + r"""
new_group group_f
config_entry 0x121 0x80000000
assert_entry 0x122 0x80000000
sh -c 'while :; do :; done' &
worker=$!
echo "$worker" > /sys/fs/resctrl/group_f/tasks || fail assign_task
echo 0 > /sys/fs/resctrl/group_f/cpus_list || fail assign_cpu
grep -qx "$worker" /sys/fs/resctrl/group_f/tasks || fail task_membership
[ "$(cat /sys/fs/resctrl/group_f/cpus_list)" = 0 ] || fail cpu_membership
if rmdir /sys/fs/resctrl/group_f 2>/dev/null; then fail expected_failure; fi
[ -d /sys/fs/resctrl/group_f ] || fail group_lost
kill -0 "$worker" || fail worker_stopped
grep -qx "$worker" /sys/fs/resctrl/tasks || fail task_default
[ -z "$(cat /sys/fs/resctrl/group_f/cpus_list)" ] || fail cpu_not_detached
[ "$(cat /sys/fs/resctrl/cpus_list)" = 0-1 ] || fail cpu_not_default
assert_entry 0x102 0
assert_entry 0x122 0x80000000

# Read no schemata before these writes: reads would refresh stale caches.
echo 'MB:0=20' > /sys/fs/resctrl/group_f/schemata || fail restore_mb
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_f/schemata || fail restore_weight
assert_entry 0x102 0x007000CC
mkdir /sys/fs/resctrl/group_g || fail create_second
echo 'MB:0=10' > /sys/fs/resctrl/group_g/schemata || fail second_mb
assert_entry 0x202 0x00100066
assert_entry 0x102 0x007000CC
rmdir /sys/fs/resctrl/group_g || fail remove_second
rmdir /sys/fs/resctrl/group_f || fail retry_remove
assert_clean
kill "$worker" || fail stop_worker
wait "$worker" 2>/dev/null
echo E2E_STEP:partial_cleanup_cache_tasks_cpu

mkdir /sys/fs/resctrl/group_r || fail create_reuse
grep -Eq '(^|[[:space:]])MB:0=0([[:space:]]|$)' \
    /sys/fs/resctrl/group_r/schemata || fail default_mb
grep -Eq '(^|[[:space:]])MWEIGHT:0=1([[:space:]]|$)' \
    /sys/fs/resctrl/group_r/schemata || fail default_weight
assert_active_default
echo 'MB:0=20' > /sys/fs/resctrl/group_r/schemata || fail reuse_mb
assert_entry 0x102 0x001000CC
assert_entry 0x122 0x00100000
rmdir /sys/fs/resctrl/group_r || fail remove_reuse
assert_clean
echo E2E_STEP:clean_same_value_reuse

new_group group_code
config_entry 0x121 0x80000000
assert_entry 0x122 0x80000000
rmdir /sys/fs/resctrl/group_code || fail remove_code_sharer
assert_clean
new_group group_data
config_entry 0x121 0x00700032
config_entry 0x101 0x90000000
assert_entry 0x102 0x90000000
rmdir /sys/fs/resctrl/group_data || fail remove_data_sharer
assert_clean
echo E2E_STEP:bidirectional_sharing_release

i=1
while [ $i -le 20 ]; do
    mkdir /sys/fs/resctrl/cycle || fail cycle_create_$i
    echo 'MB:0=20' > /sys/fs/resctrl/cycle/schemata || fail cycle_config_$i
    rmdir /sys/fs/resctrl/cycle || fail cycle_remove_$i
    i=$((i + 1))
done
assert_clean
echo E2E_STEP:twenty_cycles
"""

UNMOUNT = COMMON + r"""
new_group group_f
config_entry 0x121 0x80000000
assert_entry 0x122 0x80000000
umount /sys/fs/resctrl || fail unmount
mount -t resctrl none /sys/fs/resctrl || fail remount
mkdir /sys/fs/resctrl/group_r || fail create_after_remount
assert_active_default
echo 'MB:0=20' > /sys/fs/resctrl/group_r/schemata || fail remount_mb
assert_entry 0x102 0x001000CC
assert_entry 0x122 0x00100000
rmdir /sys/fs/resctrl/group_r || fail remove_after_remount
echo E2E_STEP:unmount_failure_recovered
"""

REPEATED = COMMON + r"""
new_group group_f
config_entry 0x121 0x80000000
umount /sys/fs/resctrl || fail repeated_unmount
i=1
while [ $i -le 2 ]; do
    if mount -t resctrl none /sys/fs/resctrl 2>/dev/null; then
        fail unsafe_mount_$i
    fi
    [ ! -e /sys/fs/resctrl/schemata ] || fail exposed_failed_mount_$i
    assert_entry 0x122 0x80000000
    i=$((i + 1))
done
mount -t resctrl none /sys/fs/resctrl || fail recovered_mount
mkdir /sys/fs/resctrl/group_r || fail repeated_reuse
assert_active_default
echo 'MB:0=20' > /sys/fs/resctrl/group_r/schemata || fail repeated_mb
assert_entry 0x102 0x001000CC
assert_entry 0x122 0x00100000
rmdir /sys/fs/resctrl/group_r || fail repeated_remove
echo E2E_STEP:mount_blocked_until_cleanup_succeeds
"""

DATA_FAILURE = COMMON + r"""
new_group group_f
config_entry 0x121 0x80000000
if rmdir /sys/fs/resctrl/group_f 2>/dev/null; then fail data_failure_missing; fi
[ -d /sys/fs/resctrl/group_f ] || fail data_failure_group_lost
assert_entry 0x102 0x007000CC
assert_entry 0x122 0x80000000
echo 'MB:0=20' > /sys/fs/resctrl/group_f/schemata || fail data_restore_mb
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_f/schemata || fail data_restore_weight
assert_entry 0x102 0x007000CC
mkdir /sys/fs/resctrl/group_g || fail data_second_group
echo 'MB:0=10' > /sys/fs/resctrl/group_g/schemata || fail data_second_mb
assert_entry 0x202 0x00100066
rmdir /sys/fs/resctrl/group_g || fail data_second_remove
rmdir /sys/fs/resctrl/group_f || fail data_retry_remove
assert_clean
echo E2E_STEP:data_cleanup_failure_retry
"""

DEFAULT = COMMON + r"""
mkdir /sys/fs/resctrl/group_default || fail create_default
assert_active_default
sh -c 'while :; do :; done' &
worker=$!
echo "$worker" > /sys/fs/resctrl/group_default/tasks || fail default_task
echo 0 > /sys/fs/resctrl/group_default/cpus_list || fail default_cpu
grep -qx "$worker" /sys/fs/resctrl/group_default/tasks || fail default_membership
kill -0 "$worker" || fail default_worker_dead
assert_active_default
echo 'MWEIGHT:0=9' > /sys/fs/resctrl/group_default/schemata || fail weight_all_at
assert_entry 0x102 0x00900000
assert_entry 0x122 0x00900000
echo 'MB:0=20' > /sys/fs/resctrl/group_default/schemata || fail hardlimit_bw
echo 'MWEIGHT:0=0' > /sys/fs/resctrl/group_default/schemata || fail hardlimit_weight
assert_entry 0x102 0xCC
assert_entry 0x122 0
echo 'MWEIGHT:0=1' > /sys/fs/resctrl/group_default/schemata || fail weight_reactivate
assert_entry 0x102 0x001000CC
assert_entry 0x122 0x00100000
rmdir /sys/fs/resctrl/group_default || fail default_remove
grep -qx "$worker" /sys/fs/resctrl/tasks || fail default_task_return
assert_clean
kill "$worker" || fail default_stop_worker
wait "$worker" 2>/dev/null
echo E2E_STEP:new_group_runs_without_explicit_bandwidth_configuration
"""

CREATE_FAILURE = COMMON + r"""
if mkdir /sys/fs/resctrl/group_bad 2>/dev/null; then fail create_fault_missing; fi
[ ! -e /sys/fs/resctrl/group_bad ] || fail failed_group_visible
assert_clean
mkdir /sys/fs/resctrl/group_recovered || fail create_after_rollback
assert_active_default
assert_entry 0x202 0
assert_entry 0x222 0
rmdir /sys/fs/resctrl/group_recovered || fail remove_after_rollback
assert_clean
echo E2E_STEP:partial_activation_rolled_back_before_id_release
"""

ROLLBACK_FAILURE = COMMON + r"""
if mkdir /sys/fs/resctrl/group_bad 2>/dev/null; then fail rollback_fault_missing; fi
[ ! -e /sys/fs/resctrl/group_bad ] || fail rollback_group_visible
assert_entry 0x102 0x00100000
assert_entry 0x122 0
i=1
while [ $i -le 2 ]; do
    mkdir /sys/fs/resctrl/group_other || fail allocate_other_id_$i
    assert_entry 0x202 0x00100000
    assert_entry 0x222 0x00100000
    assert_entry 0x102 0x00100000
    assert_entry 0x122 0
    rmdir /sys/fs/resctrl/group_other || fail remove_other_id_$i
    i=$((i + 1))
done
mkdir /sys/fs/resctrl/group_recovered || fail recover_pending_id
assert_active_default
assert_entry 0x202 0
assert_entry 0x222 0
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_recovered/schemata || fail recovered_weight
assert_entry 0x102 0x00700000
assert_entry 0x122 0x00700000
rmdir /sys/fs/resctrl/group_recovered || fail remove_recovered_id
assert_clean
echo E2E_STEP:rollback_failure_quarantines_id_until_successful_retry
"""

NO_AT = COMMON + r"""
mkdir /sys/fs/resctrl/group_default || fail create_without_at
assert_entry 0x102 0x00100000
echo 'MWEIGHT:0=9' > /sys/fs/resctrl/group_default/schemata || fail no_at_weight
assert_entry 0x102 0x00900000
rmdir /sys/fs/resctrl/group_default || fail no_at_remove
assert_entry 0x102 0
echo E2E_STEP:non_differentiated_controller_default_and_cleanup
"""

ROOT_CACHE = COMMON.split('mkdir -p /sys/fs/resctrl')[0] + r"""
mkdir -p /sys/fs/resctrl || fail root_mountpoint
mount -t resctrl none /sys/fs/resctrl || fail root_mount
echo 'MB:0=8' > /sys/fs/resctrl/schemata || fail root_update
assert_entry 0x002 0x00100050
assert_entry 0x022 0x80000000
echo E2E_STEP:root_bandwidth_cache_uses_block_units
"""

LEGACY = COMMON.replace('0x0000033300040011', '0x0000033300040010').replace(
    'assert_entry 0x702 0\nassert_entry 0x722 0\n', '') + r"""
mkdir /sys/fs/resctrl/group_legacy || fail legacy_create
assert_entry 0x102 0x0010000A
assert_entry 0x122 0x0010000A
echo 'MWEIGHT:0=0' > /sys/fs/resctrl/group_legacy/schemata || fail legacy_hardlimit
assert_entry 0x102 0xA
assert_entry 0x122 0xA
echo 'MB:0=20' > /sys/fs/resctrl/group_legacy/schemata || fail legacy_bw
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_legacy/schemata || fail legacy_weight
assert_entry 0x102 0x007000CC
assert_entry 0x122 0x0070000A
rmdir /sys/fs/resctrl/group_legacy || fail legacy_remove
mkdir /sys/fs/resctrl/group_reuse || fail legacy_reuse
assert_entry 0x102 0x0010000A
assert_entry 0x122 0x0010000A
rmdir /sys/fs/resctrl/group_reuse || fail legacy_remove_reuse
echo E2E_STEP:legacy_allocations_remain_valid_without_zero_reservations
"""

MULTI = COMMON + r"""
assert_other() {
    /sbin/devmem 0x04829018 64 "$1" >/dev/null || fail other_read_ctl
    ctl=$(/sbin/devmem 0x04829018 64) || fail other_status
    [ $(((ctl >> 32) & 127)) -eq 1 ] || fail other_status_$ctl
    alloc=$(/sbin/devmem 0x04829020 64) || fail other_alloc
    [ $((alloc)) -eq $(($2)) ] || fail other_entry_$1_actual_$alloc
}
if mkdir /sys/fs/resctrl/group_bad 2>/dev/null; then fail multi_fault_missing; fi
[ ! -e /sys/fs/resctrl/group_bad ] || fail multi_failed_group_visible
assert_entry 0x102 0x00100000
assert_entry 0x122 0
assert_other 0x102 0
assert_other 0x122 0
mkdir /sys/fs/resctrl/group_other || fail multi_other_id
assert_entry 0x202 0x00100000
assert_entry 0x222 0x00100000
assert_other 0x202 0x00100000
assert_other 0x222 0x00100000
assert_entry 0x102 0x00100000
assert_other 0x102 0
rmdir /sys/fs/resctrl/group_other || fail multi_remove_other
mkdir /sys/fs/resctrl/group_recovered || fail multi_recover
assert_active_default
assert_other 0x102 0x00100000
assert_other 0x122 0x00100000
echo 'MWEIGHT:0=7;1=9' > /sys/fs/resctrl/group_recovered/schemata || fail multi_weight
read_entry 0x102
first_weight=$alloc
[ $((first_weight)) -eq $((0x00700000)) ] || \
    [ $((first_weight)) -eq $((0x00900000)) ] || fail multi_first_weight
assert_entry 0x122 "$first_weight"
if [ $((first_weight)) -eq $((0x00700000)) ]; then other_weight=0x00900000;
else other_weight=0x00700000; fi
assert_other 0x102 "$other_weight"
assert_other 0x122 "$other_weight"
rmdir /sys/fs/resctrl/group_recovered || fail multi_remove_recovered
assert_clean
assert_other 0x102 0
assert_other 0x122 0
echo E2E_STEP:multi_controller_partial_setup_and_pending_id_recovery
"""

CUSTOM = COMMON + r"""
mkdir /sys/fs/resctrl/group_custom || fail custom_create
assert_active_default
assert_entry 0x1C2 0x00100000
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_custom/schemata || fail custom_weight
assert_entry 0x102 0x00700000
assert_entry 0x122 0x00700000
assert_entry 0x1C2 0x00700000
config_entry 0x1C1 0x80000000
assert_entry 0x1C2 0x80000000
rmdir /sys/fs/resctrl/group_custom || fail custom_remove
assert_clean
assert_entry 0x1C2 0
mkdir /sys/fs/resctrl/group_reuse || fail custom_reuse
assert_active_default
assert_entry 0x1C2 0x00100000
rmdir /sys/fs/resctrl/group_reuse || fail custom_remove_reuse
assert_entry 0x1C2 0
echo E2E_STEP:all_supported_access_types_are_initialized_and_retired
"""

MIXED = LEGACY.split('mkdir /sys/fs/resctrl/group_legacy')[0] + r"""
echo 'MB:0=40;1=40' > /sys/fs/resctrl/schemata || fail mixed_root_budget
mkdir /sys/fs/resctrl/group_mixed || fail mixed_create
if echo 'MB:0=0;1=0' > /sys/fs/resctrl/group_mixed/schemata 2>/dev/null; then
    fail mixed_zero_reservation_accepted
fi
assert_entry 0x102 0x0010000A
assert_entry 0x122 0x0010000A
/sbin/devmem 0x04829018 64 0x102 >/dev/null || fail mixed_read
alloc=$(/sbin/devmem 0x04829020 64) || fail mixed_alloc
[ $((alloc)) -eq $((0x0010000A)) ] || fail mixed_other_allocation
rmdir /sys/fs/resctrl/group_mixed || fail mixed_remove
assert_entry 0x102 0x0010000A
assert_entry 0x122 0x0010000A
assert_other 0x102 0
assert_other 0x122 0
echo E2E_STEP:mixed_controllers_use_legal_nonzero_reservations
"""

@dataclass(frozen=True)
class Case:
    name: str
    script: str
    inactive_at: int = 1
    inactive_count: int = 0
    active_at: int = 1
    active_count: int = 0
    active_rbwb: int = 0xffffffff
    active_mweight: int = 0xffffffff
    after_update: bool = False
    no_at: bool = False
    legacy: bool = False
    nbwblks: int = 1024
    mrbwb: int = 819
    multi: bool = False
    custom: bool = False
    rqsc_resources: int = 1
    budget_failures: int = 0


UPDATE_FAILURE = COMMON + r"""
mkdir /sys/fs/resctrl/group_update || fail update_create
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_update/schemata || fail update_weight
if echo 'MB:0=20' > /sys/fs/resctrl/group_update/schemata 2>/dev/null; then
    fail update_fault_missing
fi
assert_entry 0x102 0x007000CC
assert_entry 0x122 0x00700000
echo 'MB:0=0' > /sys/fs/resctrl/group_update/schemata || fail update_restore
assert_entry 0x102 0x00700000
mkdir /sys/fs/resctrl/group_other || fail update_other
echo 'MB:0=40' > /sys/fs/resctrl/group_other/schemata || fail released_budget
assert_entry 0x202 0x00100199
rmdir /sys/fs/resctrl/group_other || fail update_remove_other
rmdir /sys/fs/resctrl/group_update || fail update_remove
assert_clean
echo E2E_STEP:failed_update_cannot_hide_changed_hardware_behind_old_cache
"""


WEIGHT_READ_RETRY = COMMON + r"""
mkdir /sys/fs/resctrl/group_weight || fail weight_create
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_weight/schemata || fail weight_initial
if echo 'MWEIGHT:0=9' > /sys/fs/resctrl/group_weight/schemata 2>/dev/null; then
    fail weight_fault_missing
fi
assert_entry 0x102 0x00900000
assert_entry 0x122 0x00700000
grep -Eq '(^|[[:space:]])MWEIGHT:0=9([[:space:]]|$)' \
    /sys/fs/resctrl/group_weight/schemata || fail weight_partial_read
echo 'MWEIGHT:0=9' > /sys/fs/resctrl/group_weight/schemata || fail weight_retry
assert_entry 0x102 0x00900000
assert_entry 0x122 0x00900000
rmdir /sys/fs/resctrl/group_weight || fail weight_remove
assert_clean
echo E2E_STEP:schemata_read_preserves_partial_weight_retry
"""

WEIGHT_ACTIVE_AT = COMMON + r"""
mkdir /sys/fs/resctrl/group_weight || fail active_at_create
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_weight/schemata || fail active_at_weight
config_entry 0x101 0
assert_entry 0x102 0
assert_entry 0x122 0x00700000
grep -Eq '(^|[[:space:]])MWEIGHT:0=7([[:space:]]|$)' \
    /sys/fs/resctrl/group_weight/schemata || fail active_at_read
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/group_weight/schemata || fail active_at_reactivate
assert_entry 0x102 0x00700000
assert_entry 0x122 0x00700000
rmdir /sys/fs/resctrl/group_weight || fail active_at_remove
assert_clean
echo E2E_STEP:inactive_data_does_not_hide_independent_active_code
"""

LIMITS = COMMON.replace('0x0000033300040011', '0x000001F40003E811') + r"""
mkdir /sys/fs/resctrl/group_limits || fail limits_create
if echo 'MB:0=51' > /sys/fs/resctrl/group_limits/schemata 2>/dev/null; then
    fail over_limit_accepted
fi
assert_active_default
echo 'MB:0=10' > /sys/fs/resctrl/group_limits/schemata || fail limits_valid
assert_entry 0x102 0x00100064
rmdir /sys/fs/resctrl/group_limits || fail limits_remove
assert_clean
echo E2E_STEP:bandwidth_range_respects_controller_block_limit
"""

RQSC_MULTIPLE = COMMON + MULTI[len(COMMON):].split('if mkdir', 1)[0] + r"""
mkdir /sys/fs/resctrl/group_rqsc || fail rqsc_create
echo 'MWEIGHT:0=7;1=7' > /sys/fs/resctrl/group_rqsc/schemata || fail rqsc_domains
assert_entry 0x102 0x00700000
assert_entry 0x122 0x00700000
assert_other 0x102 0x00700000
assert_other 0x122 0x00700000
rmdir /sys/fs/resctrl/group_rqsc || fail rqsc_remove
assert_clean
assert_other 0x102 0
assert_other 0x122 0
echo E2E_STEP:variable_rqsc_records_find_both_controllers
"""

ROOT_DEFAULT = COMMON + r"""
assert_entry 0x002 0x00100000
assert_entry 0x022 0x80000000
mkdir /sys/fs/resctrl/group_a || fail root_default_a
echo 'MB:0=40' > /sys/fs/resctrl/group_a/schemata || fail root_default_a_bw
assert_entry 0x102 0x00100199
mkdir /sys/fs/resctrl/group_b || fail root_default_b
echo 'MB:0=40' > /sys/fs/resctrl/group_b/schemata || fail root_default_b_bw
assert_entry 0x202 0x00100199
mkdir /sys/fs/resctrl/group_c || fail root_default_c
if echo 'MB:0=40' > /sys/fs/resctrl/group_c/schemata 2>/dev/null; then
    fail root_default_c_bw
fi
rmdir /sys/fs/resctrl/group_a || fail root_default_a_remove
rmdir /sys/fs/resctrl/group_b || fail root_default_b_remove
rmdir /sys/fs/resctrl/group_c || fail root_default_c_remove
assert_clean
assert_entry 0x202 0
assert_entry 0x222 0
assert_entry 0x302 0
assert_entry 0x322 0
echo E2E_STEP:root_default_leaves_budget_for_groups
"""

GRANULARITY = COMMON.replace('0x0000033300040011', '0x0000000800001011') + r"""
assert_entry 0x002 0x00100000
mkdir /sys/fs/resctrl/group_gran || fail gran_create
assert_active_default
echo 'MB:0=1' > /sys/fs/resctrl/group_gran/schemata || fail gran_one
assert_entry 0x102 0x00100001
grep -Eq '(^|[[:space:]])MB:0=7([[:space:]]|$)' \
    /sys/fs/resctrl/group_gran/schemata || fail gran_one_readback
echo 'MB:0=50' > /sys/fs/resctrl/group_gran/schemata || fail gran_max
assert_entry 0x102 0x00100008
grep -Eq '(^|[[:space:]])MB:0=50([[:space:]]|$)' \
    /sys/fs/resctrl/group_gran/schemata || fail gran_max_readback
if echo 'MB:0=57' > /sys/fs/resctrl/group_gran/schemata 2>/dev/null; then
    fail gran_over_max
fi
echo 'MB:0=0' > /sys/fs/resctrl/group_gran/schemata || fail gran_zero
assert_entry 0x102 0x00100000
rmdir /sys/fs/resctrl/group_gran || fail gran_remove
assert_clean
echo E2E_STEP:bandwidth_percentage_granularity_matches_blocks
"""

FULL_RESERVATION = COMMON.replace('0x0000033300040011', '0x0000001000001011') + r"""
mkdir /sys/fs/resctrl/group_full || fail full_create
assert_active_default
schema=/sys/fs/resctrl/group_full/schemata
echo 'MB:0=100' > "$schema" || fail full_limit
assert_entry 0x102 0x00100010
grep -Eq '(^|[[:space:]])MB:0=100([[:space:]]|$)' "$schema" || fail full_readback
echo 'MB:0=0' > "$schema" || fail full_release
assert_active_default
echo 'MB:0=99' > "$schema" || fail full_roundup
assert_entry 0x102 0x00100010
if echo 'MB:0=101' > "$schema" 2>/dev/null; then
    fail full_over_max
fi
assert_entry 0x102 0x00100010
rmdir /sys/fs/resctrl/group_full || fail full_remove
assert_clean
echo E2E_STEP:bandwidth_percentage_reaches_full_reservation
"""

CASES = [
    Case('default', DEFAULT),
    Case('root_default', ROOT_DEFAULT, budget_failures=1),
    Case('granularity', GRANULARITY, nbwblks=16, mrbwb=8),
    Case('full_reservation', FULL_RESERVATION, nbwblks=16, mrbwb=16),
    Case('rqsc_multiple', RQSC_MULTIPLE, multi=True, rqsc_resources=2),
    Case('lifecycle', LIFECYCLE, inactive_count=1),
    Case('unmount', UNMOUNT, inactive_count=1),
    Case('repeated', REPEATED, inactive_count=3),
    Case('data_failure', DATA_FAILURE, inactive_at=0, inactive_count=1),
    Case('create_failure', CREATE_FAILURE, active_count=1),
    Case('rollback_failure', ROLLBACK_FAILURE, inactive_at=0, inactive_count=3, active_count=1),
    Case('no_at', NO_AT, no_at=True),
    Case('root_cache', ROOT_CACHE, nbwblks=1000, mrbwb=800),
    Case('legacy', LEGACY, legacy=True),
    Case('multi', MULTI, inactive_at=0, inactive_count=2, active_count=1, multi=True),
    Case('mixed', MIXED, legacy=True, multi=True),
    Case('custom', CUSTOM, custom=True),
    Case('weight_read_retry', WEIGHT_READ_RETRY, active_count=1,
         active_mweight=9),
    Case('weight_active_at', WEIGHT_ACTIVE_AT),
    Case('limits', LIMITS, nbwblks=1000, mrbwb=500),
    Case('update_failure', UPDATE_FAILURE, active_at=0, active_count=1,
         active_rbwb=204, after_update=True),
]


def clean_console(data):
    text = data.decode('utf-8', errors='replace').replace('\r', '')
    return re.sub(r'\x1b\[[0-9;=?]*[A-Za-z]', '', text)


def write_all(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def send_test(fd, script):
    encoded = base64.b64encode(script.encode()).decode()
    commands = ['stty -echo', 'mkdir -p /tmp', ': > /tmp/cbqri-test.b64']
    commands.extend(
        f'echo {encoded[offset:offset + 512]} >> /tmp/cbqri-test.b64'
        for offset in range(0, len(encoded), 512)
    )
    commands.append('base64 -d /tmp/cbqri-test.b64 | sh')
    for command in commands:
        write_all(fd, command.encode() + b'\n')
        time.sleep(0.02)


def qemu_args(args, case):
    at, count = case.inactive_at, case.inactive_count
    active_count, no_at = case.active_count, case.no_at
    legacy, nbwblks, mrbwb = case.legacy, case.nbwblks, case.mrbwb
    multi, custom = case.multi, case.custom
    result = [
        str(args.qemu), '-M', 'virt,pflash0=pflash0,acpi=on',
        # The supplied firmware need not delegate the SRMCFG state-enable bit.
        '-cpu', 'max,ssqosid=on,smstateen=off', '-smp', '2', '-m', '2G',
        '-nographic',
        '-no-reboot',
        '-kernel', str(args.kernel), '-initrd', str(args.initrd),
        '-append', 'root=/dev/ram rw console=ttyS0 earlycon=sbi loglevel=4 '
        'rdinit=/init iomem=relaxed', '-bios', str(args.opensbi),
        '-blockdev', f'node-name=pflash0,driver=file,read-only=on,'
        f'filename={args.firmware}', '-device',
        'riscv.cbqri.bandwidth,id=bw,max_mcids=256,max_rcids=8,'
        f'nbwblks={nbwblks},mrbwb={mrbwb},'
        f'inactive-entry={"off" if legacy else "on"},'
        'mon_op_config_event=off,mon_op_read_counter=off,'
        'mon_evt_id_none=off,mon_evt_id_rdwr_count=off,'
        'mon_evt_id_rdonly_count=off,mon_evt_id_wronly_count=off,'
        f'fail-inactive-rcid=1,fail-inactive-at={at},'
        f'fail-inactive-count={count},fail-active-rcid=1,'
        f'fail-active-at={case.active_at},fail-active-rbwb={case.active_rbwb},'
        f'fail-active-mweight={case.active_mweight},'
        f'fail-active-after-update={"on" if case.after_update else "off"},'
        f'fail-active-count={active_count},mmio_base=0x04828000,'
        f'rqsc-resource-copies={case.rqsc_resources}'
        + (',at_data=off,at_code=off' if no_at else '')
        + (',at_custom=on' if custom else ''),
    ]
    if multi:
        result += ['-device',
                   'riscv.cbqri.bandwidth,id=bw2,max_mcids=256,max_rcids=8,'
                   'nbwblks=1024,mrbwb=819,inactive-entry=on,'
                   'mon_op_config_event=off,mon_op_read_counter=off,'
                   'mon_evt_id_none=off,mon_evt_id_rdwr_count=off,'
                   'mon_evt_id_rdonly_count=off,mon_evt_id_wronly_count=off,'
                   f'fail-inactive-rcid=1,fail-inactive-at={at},'
                   'fail-inactive-count=0,fail-active-rcid=1,'
                   'fail-active-at=1,fail-active-count=0,'
                   f'mmio_base=0x04829000,rqsc-resource-copies={case.rqsc_resources}']
    return result


def run_case(args, case):
    name, script = case.name, case.script
    count, active_count = case.inactive_count, case.active_count
    marker = f'E2E_PASS:{name}'
    script += f'\necho {marker}\nsleep 1\npoweroff -f\n'
    master, slave = pty.openpty()
    try:
        process = subprocess.Popen(qemu_args(args, case), stdin=slave,
                                   stdout=slave, stderr=slave, close_fds=True)
    except Exception:
        os.close(master)
        raise
    finally:
        os.close(slave)
    output = bytearray()
    log = args.output / f'{name}.log'
    transcript = log.open('wb')
    sent_enter = False
    sent_test = False
    deadline = time.monotonic() + args.timeout
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 1)
            if ready:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    break
                if not data:
                    break
                output.extend(data)
                transcript.write(data)
                transcript.flush()
            current = clean_console(output[-131072:])
            if not sent_enter and 'Please press Enter' in current:
                write_all(master, b'\n')
                sent_enter = True
            if not sent_test and re.search(r'(?:^|\n)[^\n]{0,100}# $', current):
                send_test(master, script)
                sent_test = True
            if re.search(r'^' + re.escape(marker) + r'$', current, re.M):
                break
            if re.search(r'^E2E_FAIL:', current, re.M):
                break
            if 'Kernel panic' in current or 'Oops -' in current:
                break
    finally:
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        while select.select([master], [], [], 0)[0]:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            output.extend(data)
            transcript.write(data)
        os.close(master)
        transcript.close()
    result = clean_console(output)
    log.write_text(result)
    passed = bool(re.search(r'^' + re.escape(marker) + r'$', result, re.M))
    passed = passed and not re.search(r'^E2E_FAIL:', result, re.M)
    passed = passed and not re.search(
        r'Kernel panic|Oops -|BUG:|WARNING:|inactive readback failed',
        result,
    )
    failures = result.count('operation 1 failed with status=5')
    expected = count + active_count + case.budget_failures
    passed = passed and failures == expected
    passed = passed and result.count("update failed (err=") <= active_count
    for line in re.findall(r'E2E_(?:STEP|FAIL|PASS):[^\n]+', result):
        print(line, flush=True)
    print(f'{name}: {"PASS" if passed else "FAIL"} ({log})', flush=True)
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('qemu', 'kernel', 'initrd', 'opensbi', 'firmware'):
        parser.add_argument('--' + option, required=True, type=Path)
    parser.add_argument('--output', type=Path, default=Path('cbqri-results'))
    parser.add_argument('--timeout', type=int, default=240)
    parser.add_argument('--case', choices=[case.name for case in CASES])
    args = parser.parse_args()
    for option in ('qemu', 'kernel', 'initrd', 'opensbi', 'firmware'):
        path = getattr(args, option).resolve()
        if not path.is_file():
            parser.error(f'{option}: missing file {path}')
        setattr(args, option, path)
    args.output.mkdir(parents=True, exist_ok=True)
    for case in CASES:
        if args.case and args.case != case.name:
            continue
        if not run_case(args, case):
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
