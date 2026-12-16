#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Run optional CBQRI inactive-entry integration tests on a QEMU host.

The initramfs must provide a root shell, mount, umount, grep and devmem.
AT sharing is established through MMIO because resctrl has no sharing ABI.
This exercises allocation state and Linux lifecycle, not bandwidth arbitration.
"""

import argparse
import base64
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
new_group() {
    mkdir /sys/fs/resctrl/$1 || fail create_$1
    echo 'MB:0=20' > /sys/fs/resctrl/$1/schemata || fail mb_$1
    echo 'MWEIGHT:0=7' > /sys/fs/resctrl/$1/schemata || fail weight_$1
}
mkdir -p /sys/fs/resctrl || fail mountpoint
mount -t resctrl none /sys/fs/resctrl || fail mount
caps=$(/sbin/devmem 0x04828000 64) || fail capabilities
[ $((caps)) -eq $((0x0000033300040011)) ] || fail caps_$caps
[ "$(cat /sys/fs/resctrl/info/MB/num_closids)" = 8 ] || fail closids
echo 'MB:0=40' > /sys/fs/resctrl/schemata || fail root_mb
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
assert_entry 0x202 0x66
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
grep -Eq '(^|[[:space:]])MWEIGHT:0=0([[:space:]]|$)' \
    /sys/fs/resctrl/group_r/schemata || fail default_weight
assert_clean
echo 'MB:0=20' > /sys/fs/resctrl/group_r/schemata || fail reuse_mb
assert_entry 0x102 0xCC
assert_entry 0x122 0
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
assert_clean
echo 'MB:0=20' > /sys/fs/resctrl/group_r/schemata || fail remount_mb
assert_entry 0x102 0xCC
assert_entry 0x122 0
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
assert_clean
echo 'MB:0=20' > /sys/fs/resctrl/group_r/schemata || fail repeated_mb
assert_entry 0x102 0xCC
assert_entry 0x122 0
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
assert_entry 0x202 0x66
rmdir /sys/fs/resctrl/group_g || fail data_second_remove
rmdir /sys/fs/resctrl/group_f || fail data_retry_remove
assert_clean
echo E2E_STEP:data_cleanup_failure_retry
"""

CASES = [
    ('lifecycle', LIFECYCLE, 1, 1),
    ('unmount', UNMOUNT, 1, 1),
    ('repeated', REPEATED, 1, 3),
    ('data_failure', DATA_FAILURE, 0, 1),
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


def qemu_args(args, at, count):
    return [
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
        'nbwblks=1024,mrbwb=819,inactive-entry=on,'
        'mon_op_config_event=off,mon_op_read_counter=off,'
        'mon_evt_id_none=off,mon_evt_id_rdwr_count=off,'
        'mon_evt_id_rdonly_count=off,mon_evt_id_wronly_count=off,'
        f'fail-inactive-rcid=1,fail-inactive-at={at},'
        f'fail-inactive-count={count},mmio_base=0x04828000',
    ]


def run_case(args, name, script, at, count):
    marker = f'E2E_PASS:{name}'
    script += f'\necho {marker}\nsleep 1\npoweroff -f\n'
    master, slave = pty.openpty()
    try:
        process = subprocess.Popen(qemu_args(args, at, count), stdin=slave,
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
        r'Kernel panic|Oops -|BUG:|WARNING:|inactive readback failed|update failed',
        result,
    )
    failures = result.count('operation 1 failed with status=5')
    passed = passed and failures == count
    for line in result.splitlines():
        if line.startswith(('E2E_STEP:', 'E2E_FAIL:', 'E2E_PASS:')):
            print(line, flush=True)
    print(f'{name}: {"PASS" if passed else "FAIL"} ({log})', flush=True)
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('qemu', 'kernel', 'initrd', 'opensbi', 'firmware'):
        parser.add_argument('--' + option, required=True, type=Path)
    parser.add_argument('--output', type=Path, default=Path('cbqri-results'))
    parser.add_argument('--timeout', type=int, default=240)
    parser.add_argument('--case', choices=[case[0] for case in CASES])
    args = parser.parse_args()
    for option in ('qemu', 'kernel', 'initrd', 'opensbi', 'firmware'):
        path = getattr(args, option).resolve()
        if not path.is_file():
            parser.error(f'{option}: missing file {path}')
        setattr(args, option, path)
    args.output.mkdir(parents=True, exist_ok=True)
    for case in CASES:
        if args.case and args.case != case[0]:
            continue
        if not run_case(args, *case):
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
