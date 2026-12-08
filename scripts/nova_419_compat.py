#!/usr/bin/env python3
"""Patch Nova APIs needed by this Linux 4.19 kernel tree."""
from pathlib import Path
import re


def replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise SystemExit(f'{label} anchor count {count}, expected 1')
    return text.replace(old, new, 1)


# KernelSU Nova cpu_spoof uses clocksource.vdso_clock_mode, introduced after 4.19.
p = Path('KernelSU/kernel/extension/cpu_spoof.c')
if not p.is_file():
    raise SystemExit(f'Nova cpu_spoof.c missing at runtime: {p}')
s = p.read_text()
pattern = r'(?ms)^\s*\{\s*struct clocksource \*\*curr_cs_ptr\s*=.*?^\s*\}\s*\n\s*\{\s*enum vdso_clock_mode \*vd_default\s*=.*?^\s*\}\s*'
s, count = re.subn(pattern, lambda m: '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)\n' + m.group(0) + '#endif\n', s)
if count != 1:
    # Already guarded by an earlier invocation is considered a clean state.
    if '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)' not in s or 'vdso_clock_mode' in s:
        raise SystemExit(f'cpu_spoof vDSO clocksource block match count {count}, expected 1')
p.write_text(s)

# Linux 4.19 lacks file_operations.iopoll, REMAP_FILE_DEDUP and
# file_operations.remap_file_range. Guard both callback definitions and use sites.
p = Path('KernelSU/kernel/infra/file_wrapper.c')
if not p.is_file():
    raise SystemExit(f'Nova file_wrapper.c missing at runtime: {p}')
s = p.read_text()
if '    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n' in s:
    s = replace_once(s, '    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n', '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)\n    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n#endif\n', 'iopoll assignment')
if 'static int ksu_wrapper_iopoll(' in s and '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)\nstatic int ksu_wrapper_iopoll(' not in s:
    marker = '#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0)\nstatic int ksu_wrapper_iopoll'
    s = replace_once(s, marker, '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)\n' + marker, 'iopoll callback start')
    end_marker = '\n#endif\n\n#if LINUX_VERSION_CODE < KERNEL_VERSION(6, 6, 0)\nstatic int ksu_wrapper_iterate'
    s = replace_once(s, end_marker, '\n#endif\n#endif\n\n#if LINUX_VERSION_CODE < KERNEL_VERSION(6, 6, 0)\nstatic int ksu_wrapper_iterate', 'iopoll callback end')
if '    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n' in s:
    s = replace_once(s, '    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n', '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)\n    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n#endif\n', 'remap assignment')
if 'static loff_t ksu_wrapper_remap_file_range(' in s and '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)\nstatic loff_t ksu_wrapper_remap_file_range(' not in s:
    marker = 'static loff_t ksu_wrapper_remap_file_range('
    s = replace_once(s, marker, '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)\n' + marker, 'remap callback start')
    end_marker = '\n}\n\nstatic int ksu_wrapper_fadvise'
    s = replace_once(s, end_marker, '\n}\n#endif\n\nstatic int ksu_wrapper_fadvise', 'remap callback end')
p.write_text(s)

# Linux 4.19 does not define SECCOMP_ARCH_NATIVE_NR; use its native syscall bound.
p = Path('KernelSU/kernel/infra/seccomp_cache.c')
if not p.is_file():
    raise SystemExit(f'Nova seccomp_cache.c missing at runtime: {p}')
s = p.read_text()
if '#ifndef SECCOMP_ARCH_NATIVE_NR' not in s:
    s = replace_once(s, '#include <linux/seccomp.h>\n', '#include <linux/seccomp.h>\n#include <asm/unistd.h>\n#ifndef SECCOMP_ARCH_NATIVE_NR\n#define SECCOMP_ARCH_NATIVE_NR NR_syscalls\n#endif\n', 'seccomp native syscall fallback')
p.write_text(s)
print('Applied Linux 4.19 cpu_spoof, file_wrapper and seccomp_cache compatibility')