#!/usr/bin/env python3
"""Guard Nova file_operations callbacks unavailable in Linux 4.19."""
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
        raise SystemExit(f'compatibility patch anchor count {count}, expected 1: {old[:90]!r}')
    s = s.replace(old, new, 1)
p.write_text(s)
print('Applied Linux 4.19 guards for iopoll and >=5.3 remap callbacks')
