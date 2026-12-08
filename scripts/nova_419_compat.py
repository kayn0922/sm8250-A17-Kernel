#!/usr/bin/env python3
"""Patch Nova APIs needed by this Linux 4.19 kernel tree."""
from pathlib import Path
import re
import urllib.request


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
# Linux 4.19 keeps tasklist_lock/init_task and task_pgrp/task_session in
# separate scheduler headers; Nova mainline gets them transitively.
p = Path('KernelSU/kernel/supercall/dispatch.c')
if not p.is_file():
    raise SystemExit(f'Nova dispatch.c missing at runtime: {p}')
s = p.read_text()
include_anchor = '#include <linux/thread_info.h>\n'
if s.count(include_anchor) != 1:
    raise SystemExit(f'dispatch include anchor count {s.count(include_anchor)}, expected 1')
if '#include <linux/sched/task.h>' not in s:
    s = replace_once(s, include_anchor,
                     include_anchor + '#include <linux/sched/task.h>\n#include <linux/sched/signal.h>\n',
                     'dispatch scheduler headers')
p.write_text(s)

p = Path('KernelSU/kernel/policy/allowlist.c')
if not p.is_file():
    raise SystemExit(f'Nova allowlist.c missing at runtime: {p}')
s = p.read_text()
if '#include <linux/sched/task.h>' not in s:
    s = replace_once(s, '#include <linux/rcupdate.h>\n', '#include <linux/rcupdate.h>\n#include <linux/sched/task.h>\n', 'allowlist task header')
s, count = re.subn(r'(?m)(task_work_add\([^,]+,\s*[^,]+,\s*)TWA_RESUME(\s*\))', r'\1true\2', s)
if count != 1 and 'task_work_add(tsk, cb, true)' not in s:
    raise SystemExit(f'allowlist task_work replacement count {count}, expected 1')
p.write_text(s)

# The mainline SELinux-hide feature is written against the >=5.10 struct
# selinux_policy and selinux_state.status_page/status_lock ABI. This 4.19 tree
# has neither, and BakaSU did not provide this feature either. Keep the public
# entry points as no-ops so the rest of Nova links, without faking any LSM
# state or weakening the SELinux policy engine used by root/manager.
p = Path('KernelSU/kernel/feature/selinux_hide.c')
if not p.is_file():
    raise SystemExit(f'Nova selinux_hide.c missing at runtime: {p}')
s = p.read_text(errors='replace')
if 'struct selinux_policy' in s:
    p.write_text('''#include "selinux_hide.h"

void ksu_selinux_hide_init(void) {}
void ksu_selinux_hide_exit(void) {}
void ksu_selinux_hide_drop_backup_if_unused(void) {}
void ksu_selinux_hide_handle_second_stage(void) {}
void ksu_selinux_hide_handle_post_fs_data(void) {}
''')
    print('Stubbed selinux_hide feature for Linux 4.19')

# Linux 4.19 task_work_add() takes bool notify, not TWA_RESUME. Sweep the whole
# Nova tree: mainline gained more callers outside policy/allowlist.c.
twa_files = 0
for src in sorted(Path('KernelSU/kernel').rglob('*')):
    if src.suffix not in ('.c', '.h') or not src.is_file():
        continue
    s = src.read_text(errors='replace')
    new_s, n = re.subn(r'(?m)(task_work_add\([^,]+,\s*[^,]+,\s*)TWA_RESUME(\s*\))', r'\1true\2', s)
    if n:
        src.write_text(new_s)
        twa_files += n
print(f'Replaced TWA_RESUME with true in {twa_files} task_work_add call(s)')

# ---------------------------------------------------------------------------
# Header layout: 5.x split helpers out of linux/kernel.h (and friends) into
# dedicated headers that this 4.19 tree simply does not have. Redirect the ones
# with a known 4.19 home, and abort with the complete list of anything unknown
# so one build reports every missing header instead of one per round.
# ---------------------------------------------------------------------------
INCLUDE_ROOTS = (
    Path('include'),
    Path('include/uapi'),
    Path('arch/arm64/include'),
    Path('arch/arm64/include/uapi'),
    Path('arch/arm64/include/generated'),
    Path('include/generated'),
    Path('include/generated/uapi'),
)
# Generated by Kbuild from asm-generic / the version makefile; they exist at
# build time even though there is no checked-in file under that exact path.
GENERATED_HEADERS = {
    'linux/version.h',
    'asm/unaligned.h',
}
INCLUDE_MAP = {
    'linux/minmax.h': ['linux/kernel.h'],
    'linux/container_of.h': ['linux/kernel.h'],
    'linux/align.h': ['linux/kernel.h'],
    'linux/math.h': ['linux/kernel.h'],
    'linux/compiler_attributes.h': ['linux/compiler_types.h', 'linux/compiler.h'],
    'linux/fortify-string.h': ['linux/string.h'],
    'linux/atomic/atomic.h': ['linux/atomic.h'],
    # 5.x-only split headers; 4.19 exposes the helpers from these old headers.
    'linux/hex.h': ['linux/kernel.h'],
    'linux/unaligned.h': ['asm/unaligned.h'],
}
inc_re = re.compile(r'#include\s+<(linux/[A-Za-z0-9_./-]+\.h)>')

def header_available(name):
    return name in GENERATED_HEADERS or any((root / name).is_file() for root in INCLUDE_ROOTS)

rewritten = 0
missing = {}
for src in sorted(Path('KernelSU/kernel').rglob('*')):
    if src.suffix not in ('.c', '.h') or not src.is_file():
        continue
    text = src.read_text(errors='replace')
    new_text = text
    for name in sorted(set(inc_re.findall(text))):
        if header_available(name):
            continue
        targets = INCLUDE_MAP.get(name)
        if not targets:
            missing.setdefault(name, []).append(str(src))
            continue
        new_text = new_text.replace(f'#include <{name}>', '\n'.join(f'#include <{t}>' for t in targets))
    if new_text != text:
        src.write_text(new_text)
        rewritten += 1
if missing:
    detail = '; '.join(f'{k} (first used in {v[0]})' for k, v in sorted(missing.items()))
    raise SystemExit(f'Nova includes absent from this 4.19 tree: {detail}')
print(f'Redirected 5.x-only kernel headers in {rewritten} Nova file(s)')

# ---------------------------------------------------------------------------
# SELinux policy engine: 4.19 keeps the policy inside selinux_state.ss->policydb
# and protects it with policy_rwlock, while Nova mainline edits a >=5.10 style
# struct selinux_policy under policy_mutex. The upstream `builtin` branch ships
# the same rule engine with the pre-5.10 backend (flex_array policy db, old
# filename_trans, rwlock publication), so pin those two files instead of hand
# rewriting sensitive LSM policy code.
# ---------------------------------------------------------------------------
SELINUX_PIN = '4bec532dd447e2852aa8932afa768255350c103a'
SELINUX_BASE = f'https://raw.githubusercontent.com/SukiSU-Nova/SukiSU-Nova/{SELINUX_PIN}/kernel/selinux'

# `builtin` files carry no includes of their own: they are prepended here in the
# exact order Nova main uses, including lsm_audit.h (4.19 xfrm.h needs struct
# common_audit_data visible) and uapi/selinux.h (KSU_SEPOLICY_CMD_* constants).
RULES_PROLOGUE = '''#include <linux/version.h>
#include <linux/types.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/sched.h>
#include <linux/cpumask.h>
#include <linux/stop_machine.h>
#include <linux/rcupdate.h>
#include <linux/lockdep.h>
#include <linux/uaccess.h>
#include <linux/lsm_audit.h>

#include "uapi/selinux.h"
#include "klog.h"
#include "selinux.h"
#include "sepolicy.h"
#include "ss/services.h"
#include "xfrm.h"

#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0) && !defined(KSU_COMPAT_USE_SELINUX_STATE)
#define KSU_COMPAT_USE_SELINUX_STATE 1
#endif

'''

SEPOLICY_PROLOGUE = '''#include <linux/version.h>
#include <linux/types.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/mm.h>
#include <linux/vmalloc.h>
#include <linux/flex_array.h>
#include <linux/printk.h>
#include <linux/gfp.h>

#include "ss/avtab.h"
#include "ss/constraint.h"
#include "ss/ebitmap.h"
#include "ss/hashtab.h"
#include "ss/policydb.h"
#include "ss/services.h"
#include "ss/symtab.h"
#include "sepolicy.h"
#include "klog.h"

'''


def fetch(path):
    url = f'{SELINUX_BASE}/{path}'
    last = None
    for _ in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                if resp.status != 200:
                    raise SystemExit(f'SELinux source fetch {path} returned HTTP {resp.status}')
                return resp.read().decode('utf-8')
        except SystemExit:
            raise
        except Exception as exc:  # network hiccup: retry
            last = exc
    raise SystemExit(f'SELinux source fetch {path} failed: {last}')

rules_src = fetch('rules.c')
sepolicy_src = fetch('sepolicy.c')

for marker in ('ksu_get_policy_rwlock', 'get_policydb', 'apply_kernelsu_rules_fn'):
    if marker not in rules_src:
        raise SystemExit(f'builtin rules.c missing pre-5.10 backend marker {marker}')
for marker in ('flex_array_alloc(sizeof(struct ebitmap)', 'struct filename_trans key;', 'ksu_type_is_original'):
    if marker not in sepolicy_src:
        raise SystemExit(f'builtin sepolicy.c missing 4.19 backend marker {marker}')

# This tree builds with -Werror. apply_kernelsu_rules() declares the policy
# pointers unconditionally while only its >=5.10 branch uses them, so keep the
# declaration but tolerate it being unused on 4.19. The identical declaration
# inside handle_sepolicy() is already inside a >=5.10 guard and stays untouched.
apply_decl = 'void apply_kernelsu_rules(void)\n{\n    struct selinux_policy *pol, *old_pol;'
if rules_src.count(apply_decl) != 1:
    raise SystemExit(f'builtin rules.c apply_kernelsu_rules declaration anchor count {rules_src.count(apply_decl)}, expected 1')
rules_src = rules_src.replace(
    apply_decl,
    'void apply_kernelsu_rules(void)\n{\n    struct selinux_policy *pol __maybe_unused, *old_pol __maybe_unused;',
    1)

# Vendored LSM code keeps helpers for newer layouts; silence pure unused-variable
# noise for this directory only rather than editing sensitive policy logic.
p = Path('KernelSU/kernel/Kbuild')
if not p.is_file():
    raise SystemExit(f'Nova Kbuild missing at runtime: {p}')
s = p.read_text()
if '-Wno-unused-variable' not in s:
    anchor = 'ccflags-y += -Wno-declaration-after-statement -Wno-unused-function\n'
    s = replace_once(s, anchor, anchor + 'ccflags-y += -Wno-unused-variable\n', 'kbuild unused variable flag')
    p.write_text(s)

Path('KernelSU/kernel/selinux/rules.c').write_text(RULES_PROLOGUE + rules_src)
Path('KernelSU/kernel/selinux/sepolicy.c').write_text(SEPOLICY_PROLOGUE + sepolicy_src)
print(f'Replaced Nova SELinux layer with builtin@{SELINUX_PIN} pre-5.10 backend')
print('Applied Linux 4.19 cpu_spoof, file_wrapper, seccomp_cache, mount, fsnotify, allowlist, header and SELinux compatibility')