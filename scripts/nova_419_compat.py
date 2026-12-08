#!/usr/bin/env python3
"""Patch Nova APIs needed by this Linux 4.19 kernel tree."""
from pathlib import Path
import re


def replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise SystemExit(f'{label} anchor count {count}, expected 1')
    return text.replace(old, new, 1)


# cpu_spoof uses fields absent from the target 4.19 clocksource ABI.
p = Path('KernelSU/kernel/extension/cpu_spoof.c')
if not p.is_file():
    raise SystemExit(f'Nova cpu_spoof.c missing at runtime: {p}')
s = p.read_text()
start_marker = '                {\n                    struct clocksource **curr_cs_ptr ='
end_marker = '                {\n                    unsigned long *caps ='
if start_marker in s and '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)\n' + start_marker not in s:
    if s.count(start_marker) != 1 or s.count(end_marker) != 1:
        raise SystemExit('cpu_spoof clocksource block anchors mismatch')
    s = replace_once(s, start_marker, '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)\n' + start_marker, 'cpu_spoof clocksource start')
    s = replace_once(s, end_marker, '#endif\n\n' + end_marker, 'cpu_spoof clocksource end')
p.write_text(s)

# Linux 4.19 lacks file_operations.iopoll, REMAP_FILE_DEDUP and remap_file_range.
p = Path('KernelSU/kernel/infra/file_wrapper.c')
if not p.is_file():
    raise SystemExit(f'Nova file_wrapper.c missing at runtime: {p}')
s = p.read_text()
if '    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n' in s:
    s = replace_once(s, '    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n', '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 1, 0)\n    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n#endif\n', 'iopoll assignment')
if 'static int ksu_wrapper_iopoll(' in s and '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 1, 0)\nstatic int ksu_wrapper_iopoll(' not in s:
    marker = '#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0)\nstatic int ksu_wrapper_iopoll'
    s = replace_once(s, marker, '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 1, 0)\n' + marker, 'iopoll callback start')
    end_marker = '\n#endif\n\n#if LINUX_VERSION_CODE < KERNEL_VERSION(6, 6, 0)\nstatic int ksu_wrapper_iterate'
    s = replace_once(s, end_marker, '\n#endif\n#endif\n\n#if LINUX_VERSION_CODE < KERNEL_VERSION(6, 6, 0)\nstatic int ksu_wrapper_iterate', 'iopoll callback end')
if '    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n' in s:
    s = replace_once(s, '    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n', '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 3, 0)\n    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n#endif\n', 'remap assignment')
if 'static loff_t ksu_wrapper_remap_file_range(' in s and '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 3, 0)\nstatic loff_t ksu_wrapper_remap_file_range(' not in s:
    s = replace_once(s, '// no REMAP_FILE_DEDUP: use file_in', '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 3, 0)\n// no REMAP_FILE_DEDUP: use file_in', 'remap callback start')
    s = replace_once(s, '\nstatic int ksu_wrapper_fadvise(', '\n#endif\nstatic int ksu_wrapper_fadvise(', 'remap callback end')
p.write_text(s)

# Linux 4.19 does not define SECCOMP_ARCH_NATIVE_NR.
p = Path('KernelSU/kernel/infra/seccomp_cache.c')
if not p.is_file():
    raise SystemExit(f'Nova seccomp_cache.c missing at runtime: {p}')
s = p.read_text()
if '#ifndef SECCOMP_ARCH_NATIVE_NR' not in s:
    s = replace_once(s, '#include <linux/seccomp.h>\n', '#include <linux/seccomp.h>\n#include <asm/unistd.h>\n#ifndef SECCOMP_ARCH_NATIVE_NR\n#define SECCOMP_ARCH_NATIVE_NR NR_syscalls\n#endif\n', 'seccomp native syscall fallback')
p.write_text(s)

# 4.19 mount constants are provided by linux/fs.h; the upstream UAPI path is absent.
p = Path('KernelSU/kernel/infra/su_mount_ns.c')
if not p.is_file():
    raise SystemExit(f'Nova su_mount_ns.c missing at runtime: {p}')
s = replace_once(p.read_text(), '#include <uapi/linux/mount.h>', '#include <linux/mount.h>', 'su_mount_ns header')
p.write_text(s)

# 4.19 fsnotify_ops uses handle_event. Replace only the handler/ops section with
# the verified ABI-selected callbacks for this pinned Nova source layout.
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
if ops_block.count('.handle_inode_event = ksu_handle_inode_event') != 1:
    raise SystemExit('pkg_observer fsnotify ops field anchor mismatch')
s = s[:ops] + 'static const struct fsnotify_ops ksu_ops = {\n    KSU_PKG_OBSERVER_OP,\n};' + s[ops_end:]
p.write_text(s)

# Linux 4.19 task_work_add takes bool notify; include declaration for put_task_struct.
p = Path('KernelSU/kernel/policy/allowlist.c')
if not p.is_file():
    raise SystemExit(f'Nova allowlist.c missing at runtime: {p}')
s = p.read_text()
if '#include <linux/sched/task.h>' not in s:
    first_include = re.search(r'(?m)^#include [^\\n]+\\n', s)
    if not first_include:
        raise SystemExit('allowlist include block anchor missing')
    s = s[:first_include.end()] + '#include <linux/sched/task.h>\\n' + s[first_include.end():]
s, count = re.subn(r'(?m)(task_work_add\\([^,]+,\\s*[^,]+,\\s*)TWA_RESUME(\\s*\\))', r'\\1true\\2', s)
if count != 1 and 'task_work_add(tsk, cb, true)' not in s:
    raise SystemExit(f'allowlist task_work replacement count {count}, expected 1')
p.write_text(s)
print('Applied Linux 4.19 cpu_spoof, file_wrapper, seccomp_cache, mount, fsnotify and allowlist compatibility')