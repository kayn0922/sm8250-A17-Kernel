#!/usr/bin/env python3
"""Patch Nova APIs needed by this Linux 4.19 kernel tree."""
from pathlib import Path


def replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise SystemExit(f'{label} anchor count {count}, expected 1')
    return text.replace(old, new, 1)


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
    s = replace_once(s, old, new, 'file_wrapper')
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

p = Path('KernelSU/kernel/infra/su_mount_ns.c')
if not p.is_file():
    raise SystemExit(f'Nova su_mount_ns.c missing at runtime: {p}')
s = p.read_text()
s = replace_once(s, '#include <uapi/linux/mount.h>', '#include <linux/mount.h>', 'su_mount_ns header')
p.write_text(s)

p = Path('KernelSU/kernel/manager/pkg_observer.c')
if not p.is_file():
    raise SystemExit(f'Nova pkg_observer.c missing at runtime: {p}')
s = p.read_text()
handler_start = 'static int ksu_handle_inode_event('
ops_start = 'static const struct fsnotify_ops ksu_ops = {'
if s.count(handler_start) != 1 or s.count(ops_start) != 1:
    raise SystemExit(f'pkg_observer markers: handler={s.count(handler_start)}, ops={s.count(ops_start)}; expected 1 each')
start = s.index(handler_start)
ops = s.index(ops_start)
if ops <= start:
    raise SystemExit('pkg_observer handler/ops order unexpected')
compat_handlers = '''#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 0, 0)
static int ksu_handle_event(struct fsnotify_group *group, struct inode *inode, u32 mask,
                            const void *data, int data_type, const unsigned char *file_name,
                            u32 cookie, struct fsnotify_iter_info *iter_info) {
    if (!file_name || (mask & FS_ISDIR)) return 0;
    if (!strcmp((const char *)file_name, "packages.list")) {
        pr_info("packages.list detected: %u\\n", mask);
        ksu_defer_track_throne();
    }
    return 0;
}
#define KSU_PKG_OBSERVER_OP .handle_event = ksu_handle_event
#else
static int ksu_handle_inode_event(struct fsnotify_mark *mark, u32 mask, struct inode *inode, struct inode *dir, const struct qstr *file_name, u32 cookie) {
    if (!file_name) return 0;
    if (mask & FS_ISDIR) return 0;
    if (file_name->len == 13 && !memcmp(file_name->name, "packages.list", 13)) {
        pr_info("packages.list detected: %d\\n", mask);
        ksu_defer_track_throne();
    }
    return 0;
}
#define KSU_PKG_OBSERVER_OP .handle_inode_event = ksu_handle_inode_event
#endif

'''
s = s[:start] + compat_handlers + s[ops:]
ops = s.index(ops_start)
ops_end = s.index('};', ops) + 2
ops_block = s[ops:ops_end]
if '.handle_inode_event = ksu_handle_inode_event' not in ops_block or ops_block.count('.handle_inode_event = ksu_handle_inode_event') != 1:
    raise SystemExit('pkg_observer fsnotify ops field anchor mismatch')
s = s[:ops] + '''static const struct fsnotify_ops ksu_ops = {
    KSU_PKG_OBSERVER_OP,
};''' + s[ops_end:]
if s.count('KSU_PKG_OBSERVER_OP') != 3:
    raise SystemExit(f'pkg_observer selector count {s.count("KSU_PKG_OBSERVER_OP")}, expected 3')
p.write_text(s)

p = Path('KernelSU/kernel/policy/allowlist.c')
if not p.is_file():
    raise SystemExit(f'Nova allowlist.c missing at runtime: {p}')
s = p.read_text()
marker = 'void ksu_persistent_allow_list() {'
include = '#include <linux/sched/task.h>\n'
if s.count(marker) != 1:
    raise SystemExit(f'allowlist function anchor count {s.count(marker)}, expected 1')
if s.count(include) != 0:
    raise SystemExit('allowlist task header already present; refusing duplicate patch')
s = s.replace(marker, include + marker, 1)
s = replace_once(s, 'task_work_add(tsk, cb, TWA_RESUME)', 'task_work_add(tsk, cb, true)', 'allowlist task_work notify')
p.write_text(s)
print('Applied Linux 4.19 iopoll/remap/seccomp/mount/fsnotify/task_work compatibility patches')
