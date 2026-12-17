#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Test the experimental Ssqosassoc PoC with the resctrl kernel_mode ABI.

Requires a root-shell initramfs and OpenSBI/EDK2 firmware. The firmware
fixture does not test state-enable delegation. QEMU validates identity
selection and CSR state, not bandwidth arbitration or performance.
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
fail() { echo E2E_FAIL:$1; poweroff -f; exit 1; }
check() {
    printf '\nE2E_CHECK:%s:%s:%s\n' "$1" "$2" "$3"
    read ack < /dev/tty || fail trace_ack
    [ "$ack" = OK ] || fail trace_$1
}
mkdir -p /sys/fs/resctrl || fail mountpoint
mount -t resctrl -o debug resctrl /sys/fs/resctrl || fail mount
echo "E2E_ONLINE:$(cat /sys/devices/system/cpu/online)"
grep -qx '\[inherit_user\]' /sys/fs/resctrl/info/kernel_mode || fail default
"""

FEATURE = COMMON + r"""
check boot 0 0
grep -q '^global_enable_per_cpu:' /sys/fs/resctrl/info/kernel_mode || fail support
echo 'MB:0=40' > /sys/fs/resctrl/schemata || fail root_bandwidth
mkdir /sys/fs/resctrl/k /sys/fs/resctrl/u || fail groups
echo 'MB:0=30' > /sys/fs/resctrl/k/schemata || fail bandwidth
echo 'MWEIGHT:0=7' > /sys/fs/resctrl/k/schemata || fail weight
echo $$ > /sys/fs/resctrl/u/tasks || fail user_task
cid=$(cat /sys/fs/resctrl/k/ctrl_hw_id) || fail cid
mid=$(cat /sys/fs/resctrl/k/mon_hw_id) || fail mid
base=$((cid | (mid << 16)))
ctrl=$(printf '%x' $((base | 0x80001000)))
mon=$(printf '%x' $((base | 0x90000000)))
both=$(printf '%x' $((base | 0x90001000)))
disabled=$(printf '%x' $((base | 0x10001000)))
echo "E2E_IDS:ctrl=$cid:mon=$mid"
echo 'global_enable_per_cpu:ctrl=assign;mon=inherit;group=k/' \
    > /sys/fs/resctrl/info/kernel_mode || fail ctrl
check ctrl "$ctrl" "$ctrl"
echo 'global_enable_per_cpu:ctrl=inherit;mon=assign;group=k/' \
    > /sys/fs/resctrl/info/kernel_mode || fail mon
check mon "$mon" "$mon"
echo 'global_enable_per_cpu:ctrl=assign;mon=assign;group=k/' \
    > /sys/fs/resctrl/info/kernel_mode || fail both
check both "$both" "$both"
echo 0 > /sys/fs/resctrl/k/kmode_cpus_list || fail mask
check cpu_mask "$both" "$disabled"
echo 'global_enable_per_cpu:ctrl=assign;mon=assign;group=k/' \
    > /sys/fs/resctrl/info/kernel_mode || fail no_op
[ "$(cat /sys/fs/resctrl/k/kmode_cpus_list)" = 0 ] || fail no_op_mask
check no_op "$both" "$disabled"
echo > /sys/fs/resctrl/k/kmode_cpus_list || fail empty_mask
check empty_mask "$disabled" "$disabled"
echo 0-1 > /sys/fs/resctrl/k/kmode_cpus_list || fail full_mask
check full_mask "$both" "$both"
echo 0 > /sys/devices/system/cpu/cpu1/online || fail offline
check offline "$both" 0
echo 1 > /sys/devices/system/cpu/cpu1/online || fail online
check online "$both" "$both"
echo shareable > /sys/fs/resctrl/k/mode || fail same_group_mode
echo inherit_user > /sys/fs/resctrl/info/kernel_mode || fail inherit
check inherit 0 0
[ ! -e /sys/fs/resctrl/k/kmode_cpus_list ] || fail hidden_mask
echo 'global_enable_per_cpu:ctrl=assign;mon=assign;group=k/' \
    > /sys/fs/resctrl/info/kernel_mode || fail reactivate
rmdir /sys/fs/resctrl/k || fail remove
check remove 0 0
grep -qx '\[inherit_user\]' /sys/fs/resctrl/info/kernel_mode || fail removed_mode
mkdir /sys/fs/resctrl/k || fail reuse
mkdir /sys/fs/resctrl/k/mon_groups/m || fail mon_group
cid=$(cat /sys/fs/resctrl/k/ctrl_hw_id) || fail mon_cid
mid=$(cat /sys/fs/resctrl/k/mon_groups/m/mon_hw_id) || fail mon_mid
both=$(printf '%x' $((cid | (mid << 16) | 0x90001000)))
echo 'global_enable_per_cpu:ctrl=assign;mon=assign;group=k/m/' \
    > /sys/fs/resctrl/info/kernel_mode || fail child
check child "$both" "$both"
mv /sys/fs/resctrl/k/mon_groups/m /sys/fs/resctrl/k/mon_groups/renamed || fail rename
grep -q 'group=k/renamed/' /sys/fs/resctrl/info/kernel_mode || fail renamed_path
rmdir /sys/fs/resctrl/k/mon_groups/renamed || fail remove_child
check remove_child 0 0
echo 'global_enable_per_cpu:ctrl=assign;mon=assign;group=k/' \
    > /sys/fs/resctrl/info/kernel_mode || fail unmount_mode
umount /sys/fs/resctrl || fail unmount
check unmount 0 0
mount -t resctrl -o debug resctrl /sys/fs/resctrl || fail remount
grep -qx '\[inherit_user\]' /sys/fs/resctrl/info/kernel_mode || fail remount_mode
echo 'global_enable_per_cpu:ctrl=assign;mon=assign;group=/' \
    > /sys/fs/resctrl/info/kernel_mode || fail shutdown_mode
check shutdown_active 90001000 90001000
"""

LEGACY = COMMON + r"""
[ "$(cat /sys/fs/resctrl/info/kernel_mode)" = '[inherit_user]' ] || fail legacy
if echo 'global_enable_per_cpu:ctrl=assign;mon=assign;group=/' \
    > /sys/fs/resctrl/info/kernel_mode 2>/dev/null; then fail unsupported; fi
echo E2E_STEP:legacy_inherit_only
"""


def console_text(data):
    value = data.decode(errors='replace').replace('\r', '')
    return re.sub(r'\x1b\[[0-9;=?]*[A-Za-z]', '', value)


def write_all(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def send_script(fd, script):
    encoded = base64.b64encode(script.encode()).decode()
    commands = ['stty -echo', 'mkdir -p /tmp', ': > /tmp/ssqosassoc.b64']
    commands.extend(f'echo {encoded[i:i + 512]} >> /tmp/ssqosassoc.b64'
                    for i in range(0, len(encoded), 512))
    commands.append('base64 -d /tmp/ssqosassoc.b64 | sh')
    for command in commands:
        write_all(fd, command.encode() + b'\n')
        time.sleep(0.02)


def csr_state(path):
    values = {}
    for hart, value in re.findall(r'riscv_qos_assoc_write hart:(\d+), '
                                 r'value:0x([0-9a-fA-F]+)', path.read_text()):
        values[int(hart)] = int(value, 16)
    return values


def run_case(args, name):
    trace = args.output / f'{name}.trace'
    trace.write_text('')
    cpu = 'max,ssqosid=on,smstateen=off,x-ssqosassoc='
    cpu += 'off' if name == 'legacy' else 'on'
    command = [str(args.qemu), '-M', 'virt,pflash0=pflash0,acpi=on',
               '-cpu', cpu, '-smp', '2', '-m', '2G', '-nographic', '-no-reboot',
               '-kernel', str(args.kernel), '-initrd', str(args.initrd),
               '-append', 'root=/dev/ram rw console=ttyS0 earlycon=sbi '
               'loglevel=4 rdinit=/init iomem=relaxed',
               '-bios', str(args.opensbi), '-blockdev',
               f'node-name=pflash0,driver=file,read-only=on,filename={args.firmware}',
               '-device', 'riscv.cbqri.bandwidth,id=bw,max_rcids=8,max_mcids=16,'
               'nbwblks=1024,mrbwb=819,inactive-entry=on,mmio_base=0x04828000',
               '-trace', 'enable=riscv_qos_assoc_write', '-trace', f'file={trace}']
    master, slave = pty.openpty()
    try:
        process = subprocess.Popen(command, stdin=slave, stdout=slave,
                                   stderr=slave, close_fds=True)
    except Exception:
        os.close(master)
        raise
    finally:
        os.close(slave)
    output = bytearray()
    transcript = (args.output / f'{name}.log').open('wb')
    sent_script = False
    sent_enter = False
    checked = set()
    errors = []
    deadline = time.monotonic() + args.timeout
    script = LEGACY if name == 'legacy' else FEATURE
    script += f'\necho E2E_PASS:{name}\nsleep 1\npoweroff -f\n'
    try:
        while time.monotonic() < deadline:
            if select.select([master], [], [], 1)[0]:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    break
                if not data:
                    break
                output.extend(data)
                transcript.write(data)
                transcript.flush()
            current = console_text(output)
            if not sent_enter and 'Please press Enter' in current:
                write_all(master, b'\n')
                sent_enter = True
            if not sent_script and re.search(r'(?:^|\n)[^\n]{0,100}# $', current):
                send_script(master, script)
                sent_script = True
            for phase, first, second in re.findall(
                    r'^E2E_CHECK:([^:]+):([0-9a-f]+):([0-9a-f]+)$', current, re.M):
                if phase in checked:
                    continue
                checked.add(phase)
                expected = {0: int(first, 16), 1: int(second, 16)}
                actual = csr_state(trace)
                passed = actual == expected
                print(f'{name}/{phase}: {"PASS" if passed else "FAIL"} '
                      f'expected={expected} actual={actual}', flush=True)
                if not passed:
                    errors.append(phase)
                write_all(master, b'OK\n' if passed else b'FAIL\n')
            if re.search(r'^E2E_FAIL:|Kernel panic|Oops -', current, re.M):
                break
            if process.poll() is not None:
                break
    finally:
        if process.poll() is None:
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
    result = console_text(output)
    (args.output / f'{name}.log').write_text(result)
    passed = (f'E2E_PASS:{name}' in result and process.returncode == 0
              and not errors and not re.search(
                  r'E2E_FAIL:|Kernel panic|Oops -|BUG:|WARNING:', result))
    if name == 'feature':
        passed = passed and csr_state(trace) == {0: 0, 1: 0}
    else:
        passed = passed and not csr_state(trace)
    print(f'{name}: {"PASS" if passed else "FAIL"} ({args.output})', flush=True)
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('qemu', 'kernel', 'initrd', 'opensbi', 'firmware'):
        parser.add_argument('--' + option, required=True, type=Path)
    parser.add_argument('--output', type=Path, default=Path('ssqosassoc-results'))
    parser.add_argument('--case', choices=('feature', 'legacy'))
    parser.add_argument('--timeout', type=int, default=240)
    args = parser.parse_args()
    for option in ('qemu', 'kernel', 'initrd', 'opensbi', 'firmware'):
        path = getattr(args, option).resolve()
        if not path.is_file():
            parser.error(f'{option}: missing file {path}')
        setattr(args, option, path)
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    for name in (args.case,) if args.case else ('feature', 'legacy'):
        if not run_case(args, name):
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
