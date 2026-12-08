#!/usr/bin/env python3
"""Guard Nova file_operations and seccomp helpers for Linux 4.19."""
from pathlib import Path

p = Path('KernelSU/kernel/infra/file_wrapper.c')
if not p.is_file():
    raise SystemExit(f'Nova file_wrapper.c missing at runtime: {p}')
s = p.read_text()
edits = [
    ('#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0)\nstatic int ksu_wrapper_iopoll', '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 1, 0)\n#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0)\nstatic int ksu_wrapper_iopoll'),
    ('    return orig->f_op->iopoll(kiocb, spin);\n}\n#endif', '    return orig->f_op->iopoll(kiocb, spin);\n}\n#endif\n#endif'),
    ('    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n', '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 1, 0)\n    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n#endif\n'),
    ('// no REMAP_FILE_DEDUP: use file_in', '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 3, 0)\n// no REMAP_FILE_DEDUP: use file_in'),
    ('static int ksu_wrapper_fadvise(', '#endif\nstatic int ksu_wrapper_fadvise('),
    ('    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n', '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 3, 0)\n    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n#endif\n'),
]
for old, new in edits:
    count = s.count(old)
    if count != 1:
        raise SystemExit(f'file_wrapper patch anchor count {count}, expected 1: {old[:90]!r}')
    s = s.replace(old, new, 1)
p.write_text(s)

p = Path('KernelSU/kernel/infra/seccomp_cache.c')
if not p.is_file():
    raise SystemExit(f'Nova seccomp_cache.c missing at runtime: {p}')
s = p.read_text()
anchor = 'struct action_cache {'
replacement = '#include <asm/unistd.h>\n#ifndef SECCOMP_ARCH_NATIVE_NR\n#define SECCOMP_ARCH_NATIVE_NR NR_syscalls\n#endif\n\n' + anchor
if s.count(anchor) != 1:
    raise SystemExit(f'seccomp_cache patch anchor count {s.count(anchor)}, expected 1')
if 'SECCOMP_ARCH_NATIVE_NR NR_syscalls' in s:
    raise SystemExit('seccomp compatibility fallback already present; refusing duplicate patch')
p.write_text(s.replace(anchor, replacement, 1))
print('Applied Linux 4.19 guards: iopoll/remap callbacks and seccomp native syscall bound')
