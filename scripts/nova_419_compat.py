#!/usr/bin/env python3
"""Patch Nova APIs needed by this Linux 4.19 kernel tree."""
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

p = Path('KernelSU/kernel/infra/su_mount_ns.c')
if not p.is_file():
    raise SystemExit(f'Nova su_mount_ns.c missing at runtime: {p}')
s = p.read_text()
old = '#include <uapi/linux/mount.h>'
new = '#include <linux/mount.h>'
if s.count(old) != 1:
    raise SystemExit(f'su_mount_ns header anchor count {s.count(old)}, expected 1')
p.write_text(s.replace(old, new, 1))

p = Path('KernelSU/kernel/manager/pkg_observer.c')
if not p.is_file():
    raise SystemExit(f'Nova pkg_observer.c missing at runtime: {p}')
s = p.read_text()
old_handler = '''static int ksu_handle_inode_event(struct fsnotify_mark *mark, u32 mask, struct inode *inode, struct inode *dir, const struct qstr *file_name, u32 cookie) {
    if (!file_name) return 0;
    if (mask & FS_ISDIR) return 0;
    if (file_name->len == 13 && !memcmp(file_name->name, "packages.list", 13)) {
        pr_info("packages.list detected: %d\\n", mask);
        ksu_defer_track_throne();
    }
    return 0;
}

static const struct fsnotify_ops ksu_ops = {
    .handle_inode_event = ksu_handle_inode_event,
};
'''
new_handler = '''#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 0, 0)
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

static const struct fsnotify_ops ksu_ops = {
    KSU_PKG_OBSERVER_OP,
};
'''
if s.count(old_handler) != 1:
    raise SystemExit(f'pkg_observer handler anchor count {s.count(old_handler)}, expected 1')
p.write_text(s.replace(old_handler, new_handler, 1))
print('Applied Linux 4.19 iopoll/remap/seccomp/mount/fsnotify compatibility patches')
