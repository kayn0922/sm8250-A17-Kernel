#!/usr/bin/env python3
"""Fix Linux 4.19 link symbols still referenced by pinned Nova mainline."""
from pathlib import Path


def replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise SystemExit(f'{label} anchor count {count}, expected 1')
    return text.replace(old, new, 1)


# Nova mainline declares path_mount(), which this 4.19 namespace layer does not
# provide. Keep the same call site but route it through do_mount() with a kernel
# path string under KERNEL_DS, matching the 4.19 user-path mount API.
p = Path('KernelSU/kernel/infra/su_mount_ns.c')
if not p.is_file():
    raise SystemExit(f'Nova su_mount_ns.c missing at runtime: {p}')
s = p.read_text()
s = s.replace('#include <uapi/linux/mount.h>', '#include <linux/mount.h>')
if '#include <linux/uaccess.h>' not in s:
    s = replace_once(
        s,
        '#include <linux/syscalls.h>\n',
        '#include <linux/syscalls.h>\n#include <linux/uaccess.h>\n',
        'su_mount_ns uaccess header',
    )
path_mount_decl = """extern int path_mount(const char *dev_name, struct path *path, const char *type_page, unsigned long flags,
                      void *data_page);"""
mount_shim = """#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 0, 0)
/* 4.19 has do_mount(user path) but no path_mount(struct path). */
extern long do_mount(const char *dev_name, const char __user *dir_name,
                     const char *type_page, unsigned long flags, void *data_page);

static int ksu_path_mount_419(const char *dev_name, struct path *path,
                              const char *type_page, unsigned long flags,
                              void *data_page)
{
    char *dir_buf, *dir_name;
    mm_segment_t old_fs;
    int ret;

    dir_buf = kmalloc(PATH_MAX, GFP_KERNEL);
    if (!dir_buf)
        return -ENOMEM;

    dir_name = d_path(path, dir_buf, PATH_MAX);
    if (IS_ERR(dir_name)) {
        ret = PTR_ERR(dir_name);
        kfree(dir_buf);
        return ret;
    }

    old_fs = get_fs();
    set_fs(KERNEL_DS);
    ret = do_mount(dev_name, (const char __user *)dir_name, type_page, flags, data_page);
    set_fs(old_fs);

    kfree(dir_buf);
    return ret;
}
#else
""" + path_mount_decl + """
#define ksu_path_mount_419 path_mount
#endif"""
if s.count(path_mount_decl) == 1:
    s = s.replace(path_mount_decl, mount_shim, 1)
elif 'ksu_path_mount_419' not in s:
    raise SystemExit(f'su_mount_ns path_mount declaration count {s.count(path_mount_decl)}, expected 1')
call = 'int pm_ret = path_mount(NULL, &root_path, NULL, MS_PRIVATE | MS_REC, NULL);'
if s.count(call) == 1:
    s = s.replace(call, 'int pm_ret = ksu_path_mount_419(NULL, &root_path, NULL, MS_PRIVATE | MS_REC, NULL);', 1)
elif 'ksu_path_mount_419(NULL, &root_path' not in s:
    raise SystemExit(f'su_mount_ns path_mount call count {s.count(call)}, expected 1')
p.write_text(s)

# Nova mainline calls seccomp_filter_release(); 4.19 provides the equivalent
# task-reference release as put_seccomp_filter().
p = Path('KernelSU/kernel/policy/app_profile.c')
if not p.is_file():
    raise SystemExit(f'Nova app_profile.c missing at runtime: {p}')
s = p.read_text()
release_decl = 'void seccomp_filter_release(struct task_struct *tsk);'
release_compat = """#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0)
/* 4.19 keeps seccomp filter release as put_seccomp_filter(tsk). */
extern void put_seccomp_filter(struct task_struct *tsk);
#define seccomp_filter_release(tsk) put_seccomp_filter(tsk)
#else
void seccomp_filter_release(struct task_struct *tsk);
#endif"""
if s.count(release_decl) == 1:
    s = s.replace(release_decl, release_compat, 1)
elif 'put_seccomp_filter' not in s:
    raise SystemExit(f'app_profile seccomp_filter_release declaration count {s.count(release_decl)}, expected 1')
p.write_text(s)

print('Mapped Nova path_mount and seccomp_filter_release callers to Linux 4.19 APIs')
