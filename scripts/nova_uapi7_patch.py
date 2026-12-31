#!/usr/bin/env python3
"""Backport Nova UAPI 7 (UID policy snapshots + change notifications) onto the
pinned `builtin-new` Nova source used by the isolated enuma kernel build.

Why this exists:
  * `builtin-new` (pinned 5a3ec4145059ed2c4f22c70a16a28a616e104c33) ships
    KERNEL_SU_UAPI_VERSION 6.  Zygisk Next 1.5.4+ requires UAPI >= 7 with
    UID policy snapshot + change-notification support, and the 35203-7
    manager / ksud already speak the UAPI 7 ioctls.
  * `nova main` implements UAPI 7 in 61ccef57929f51c58d4cc4ba1c839ca5a416c069
    (kernel: Add UID policy snapshots and change notifications #4067), but
    switching the whole tree to main is not viable on this 4.19 device.
  * So this script applies only the UAPI 7 kernel-side changes, adapted to
    builtin-new's unity build (single ksu.o, shared headers in ksu.c).

Usage:
    python3 scripts/nova_uapi7_patch.py kernel/KernelSU

The script is idempotent and verifies every anchor; it exits non-zero if any
anchor is missing or any replacement does not land, so a half-patched tree is
never passed to the compiler.
"""
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else "KernelSU").resolve()

if not ROOT.is_dir():
    raise SystemExit("Nova source dir not found: %s" % ROOT)

SUPERCALL_H = "kernel/include/uapi/supercall.h"
ALLOWLIST_H = "kernel/policy/allowlist.h"
ALLOWLIST_C = "kernel/policy/allowlist.c"
UID_POLICY_H = "kernel/policy/uid_policy.h"
UID_POLICY_C = "kernel/policy/uid_policy.c"
MANAGER_IDENTITY_H = "kernel/manager/manager_identity.h"
THRONE_TRACKER_C = "kernel/manager/throne_tracker.c"
DISPATCH_C = "kernel/supercall/dispatch.c"
KSU_C = "kernel/ksu.c"


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8", errors="surrogateescape")


def write(rel, text):
    p = ROOT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", errors="surrogateescape")


def fail(msg):
    print("[uapi7][FATAL] %s" % msg)
    sys.exit(1)


def sub(text, old, new, tag):
    n = text.count(old)
    if n != 1:
        fail("%s: anchor count %d (expected 1)" % (tag, n))
    return text.replace(old, new, 1)


def span_replace(text, start, end, new, tag):
    i = text.find(start)
    if i < 0:
        fail("%s: start anchor missing" % tag)
    if text.find(start, i + 1) >= 0:
        fail("%s: start anchor not unique" % tag)
    j = text.find(end, i)
    if j < 0:
        fail("%s: end anchor missing" % tag)
    j += len(end)
    return text[:i] + new + text[j:]


UID_POLICY_H_TEXT = """\
#ifndef __KSU_H_UID_POLICY
#define __KSU_H_UID_POLICY

#include <linux/mutex.h>
#include <linux/types.h>
#include <linux/uaccess.h>

/* Serializes profile and manager changes with snapshots. */
extern struct mutex ksu_uid_policy_mutex;

u64 ksu_uid_policy_generation(void);
/* Caller holds ksu_uid_policy_mutex. Wake readers after releasing it. */
void ksu_uid_policy_changed(void);
void ksu_uid_policy_notify(void);

int ksu_uid_policy_get_snapshot(void __user *arg);
int ksu_uid_policy_get_event_fd(void __user *arg);

#endif
"""

# Unity build: included from kernel/ksu.c after kernel_includes.h and the
# uapi/policy headers, so no #include lines are needed here.
UID_POLICY_C_TEXT = """\
/*
 * UID policy snapshots and change notifications (KernelSU UAPI 7).
 * Backported from SukiSU-Nova main 61ccef57929f51c58d4cc4ba1c839ca5a416c069
 * to the pinned builtin-new tree; unity build (included from kernel/ksu.c).
 */

DEFINE_MUTEX(ksu_uid_policy_mutex);
static atomic64_t policy_generation = ATOMIC64_INIT(1);
static DECLARE_WAIT_QUEUE_HEAD(policy_wait);

struct uid_policy_reader {
\tstruct mutex read_mutex;
\tatomic64_t generation;
};

u64 ksu_uid_policy_generation(void)
{
\treturn atomic64_read(&policy_generation);
}

void ksu_uid_policy_changed(void)
{
\tlockdep_assert_held(&ksu_uid_policy_mutex);
\tatomic64_inc(&policy_generation);
}

void ksu_uid_policy_notify(void)
{
\twake_up_interruptible_poll(&policy_wait, EPOLLIN | EPOLLRDNORM);
}

int ksu_uid_policy_get_snapshot(void __user *arg)
{
\tstruct ksu_get_uid_policy_snapshot_cmd cmd;
\tstruct ksu_uid_policy *entries = NULL;
\tu32 capacity;
\tint ret;

\tif (copy_from_user(&cmd, arg, sizeof(cmd)))
\t\treturn -EFAULT;
\tif (cmd.reserved[0] || cmd.reserved[1] || cmd.reserved[2])
\t\treturn -EINVAL;

\t/* The profile table has at most U16_MAX entries. Bound user allocations. */
\tcapacity = min_t(u32, cmd.capacity, U16_MAX);
\tif (capacity) {
\t\tentries = kvmalloc_array(capacity, sizeof(*entries), GFP_KERNEL);
\t\tif (!entries)
\t\t\treturn -ENOMEM;
\t}

\tret = ksu_get_uid_policy_snapshot(&cmd, entries);
\tif (!ret && cmd.count && copy_to_user(u64_to_user_ptr(cmd.entries), entries, cmd.count * sizeof(*entries)))
\t\tret = -EFAULT;
\tif ((!ret || ret == -ENOSPC) && copy_to_user(arg, &cmd, sizeof(cmd)))
\t\tret = -EFAULT;

\tkvfree(entries);
\treturn ret;
}

static bool uid_policy_reader_ready(struct uid_policy_reader *reader)
{
\treturn ksu_uid_policy_generation() != atomic64_read(&reader->generation);
}

static ssize_t uid_policy_read(struct file *file, char __user *buf, size_t count, loff_t *ppos)
{
\tstruct uid_policy_reader *reader = file->private_data;
\tstruct ksu_uid_policy_event event;
\tint ret;

\tif (!count)
\t\treturn 0;
\tif (count < sizeof(event))
\t\treturn -EINVAL;

\tif (file->f_flags & O_NONBLOCK) {
\t\tif (!mutex_trylock(&reader->read_mutex))
\t\t\treturn -EAGAIN;
\t} else {
\t\tret = mutex_lock_interruptible(&reader->read_mutex);
\t\tif (ret)
\t\t\treturn ret;
\t}

\twhile (!uid_policy_reader_ready(reader)) {
\t\tif (file->f_flags & O_NONBLOCK) {
\t\t\tret = -EAGAIN;
\t\t\tgoto out;
\t\t}
\t\tret = wait_event_interruptible(policy_wait, uid_policy_reader_ready(reader));
\t\tif (ret)
\t\t\tgoto out;
\t}

\tevent.generation = ksu_uid_policy_generation();
\tif (copy_to_user(buf, &event, sizeof(event))) {
\t\tret = -EFAULT;
\t\tgoto out;
\t}

\t/* A change during copy_to_user must remain visible to the next read. */
\tatomic64_set(&reader->generation, event.generation);
\tret = sizeof(event);
out:
\tmutex_unlock(&reader->read_mutex);
\treturn ret;
}

static __poll_t uid_policy_poll(struct file *file, poll_table *wait)
{
\tstruct uid_policy_reader *reader = file->private_data;

\tpoll_wait(file, &policy_wait, wait);
\treturn uid_policy_reader_ready(reader) ? EPOLLIN | EPOLLRDNORM : 0;
}

static int uid_policy_release(struct inode *inode, struct file *file)
{
\tkfree(file->private_data);
\treturn 0;
}

static const struct file_operations uid_policy_fops = {
\t.owner = THIS_MODULE,
\t.read = uid_policy_read,
\t.poll = uid_policy_poll,
\t.release = uid_policy_release,
};

int ksu_uid_policy_get_event_fd(void __user *arg)
{
\tstruct ksu_get_uid_policy_event_fd_cmd cmd;
\tstruct uid_policy_reader *reader;
\tint fd;

\tif (copy_from_user(&cmd, arg, sizeof(cmd)))
\t\treturn -EFAULT;
\tif (cmd.flags || cmd.reserved || cmd.generation > ksu_uid_policy_generation())
\t\treturn -EINVAL;

\treader = kzalloc(sizeof(*reader), GFP_KERNEL);
\tif (!reader)
\t\treturn -ENOMEM;
\tmutex_init(&reader->read_mutex);
\tatomic64_set(&reader->generation, cmd.generation);

\tfd = anon_inode_getfd("[ksu_uid_policy]", &uid_policy_fops, reader, O_RDONLY | O_CLOEXEC);
\tif (fd < 0)
\t\tkfree(reader);
\treturn fd;
}
"""

SUPERCALL_STRUCTS = """\
/* UID grants do not include checks that depend on a particular process. */
struct ksu_uid_policy {
\t__u32 uid;
\t__u8 allow_su; /* Effective UID grant */
\t__u8 umount_modules; /* Effective module unmount policy */
\t__u16 reserved;
};

/*
 * Returns all recorded UIDs except the default profile at UID 9999.
 * Entries and metadata describe one generation. Entry order is not defined.
 * Generations belong to the current kernel module instance, not persistent storage.
 * On ENOSPC, count and metadata are returned without copying any entries.
 */
struct ksu_get_uid_policy_snapshot_cmd {
\t__aligned_u64 entries; /* Input: pointer to ksu_uid_policy array */
\t__aligned_u64 generation; /* Output: snapshot generation */
\t__u32 capacity; /* Input: array capacity in entries */
\t__u32 count; /* Output: required entry count */
\t__u32 manager_appid; /* Output: 0xffffffff if no manager */
\t__u8 default_umount_modules; /* Output: default for ordinary unrecorded UIDs */
\t__u8 reserved[3]; /* Input: must be 0; output: 0 */
};

/*
 * Returns a CLOEXEC fd. poll reports POLLIN when generation has changed.
 * read returns one ksu_uid_policy_event and only then advances this fd's
 * generation. Read the event before fetching a new snapshot. Changes may be
 * combined. Independent fds have independent cursors; dup shares a cursor.
 */
struct ksu_get_uid_policy_event_fd_cmd {
\t__aligned_u64 generation; /* Input: last snapshot generation, or 0 for an initial event */
\t__u32 flags; /* Input: must be 0 */
\t__u32 reserved; /* Input: must be 0 */
};

struct ksu_uid_policy_event {
\t__aligned_u64 generation;
};

"""

POLICY_HELPERS = """\
static bool uid_policy_allow_su(uid_t uid, const struct app_profile *profile)
{
\tif (forbid_system_uid(uid))
\t\treturn false;

\tif (unlikely(is_uid_manager(uid))) {
\t\t// manager is always allowed!
\t\treturn true;
\t}

\tif (unlikely(allow_shell) && uid == SHELL_UID)
\t\treturn true;

\treturn profile && profile->allow_su;
}

static bool uid_policy_should_umount(uid_t uid, const struct app_profile *profile)
{
\tif (likely(ksu_is_manager_appid_valid()) && unlikely(ksu_get_manager_appid() == uid % PER_USER_RANGE)) {
\t\t// we should not umount on manager!
\t\treturn false;
\t}
#ifdef CONFIG_KSU_DISABLE_POLICY
\treturn !uid_policy_allow_su(uid, profile);
#else
\tif (!profile) {
\t\t// no app profile found, it must be non root app
\t\treturn READ_ONCE(default_non_root_profile.umount_modules);
\t}
\tif (profile->allow_su) {
\t\t// if found and it is granted to su, we shouldn't umount for it
\t\treturn false;
\t}
\t// found an app profile
\tif (profile->nrp_config.use_default)
\t\treturn READ_ONCE(default_non_root_profile.umount_modules);
\treturn profile->nrp_config.profile.umount_modules;
#endif
}

static bool default_uid_policy_umount(void)
{
#ifdef CONFIG_KSU_DISABLE_POLICY
\treturn true;
#else
\treturn READ_ONCE(default_non_root_profile.umount_modules);
#endif
}

static bool uid_policy_equal(const struct app_profile *old, const struct app_profile *new)
{
\tuid_t uid = new->curr_uid;

\treturn uid_policy_allow_su(uid, old) == uid_policy_allow_su(uid, new) &&
\t       uid_policy_should_umount(uid, old) == uid_policy_should_umount(uid, new);
}

"""

SHOULD_UMOUNT_AND_SNAPSHOT = """\
bool ksu_uid_should_umount(uid_t uid)
{
\tstruct app_profile *profile;
\tbool res;

\trcu_read_lock();
\tprofile = ksu_get_app_profile(uid);
\tres = uid_policy_should_umount(uid, profile);
\trcu_read_unlock();

\tif (profile)
\t\tksu_put_app_profile(profile);
\treturn res;
}

int ksu_get_uid_policy_snapshot(struct ksu_get_uid_policy_snapshot_cmd *cmd, struct ksu_uid_policy *entries)
{
\tstruct perm_data *p;
\tu32 count = 0;
\tint bucket;

\tmutex_lock(&ksu_uid_policy_mutex);
\thash_for_each (allow_list, bucket, p, list) {
\t\tuid_t uid = p->profile.curr_uid;

\t\tif (uid == KSU_APP_PROFILE_PRESERVE_UID)
\t\t\tcontinue;
\t\tif (count < cmd->capacity) {
\t\t\tentries[count] = (struct ksu_uid_policy){
\t\t\t\t.uid = uid,
\t\t\t\t.allow_su = uid_policy_allow_su(uid, &p->profile),
\t\t\t\t.umount_modules = uid_policy_should_umount(uid, &p->profile),
\t\t\t};
\t\t}
\t\tcount++;
\t}
\tcmd->generation = ksu_uid_policy_generation();
\tcmd->count = count;
\tcmd->manager_appid = ksu_get_manager_appid();
\tcmd->default_umount_modules = default_uid_policy_umount();
\tmutex_unlock(&ksu_uid_policy_mutex);

\treturn count > cmd->capacity ? -ENOSPC : 0;
}

"""

SET_PROFILE_TAIL = """\
out:
\tresult = 0;

\tif (unlikely(profile->curr_uid == KSU_APP_PROFILE_PRESERVE_UID)) {
\t\t// set default non root profile
\t\tbool old_umount = default_uid_policy_umount();

\t\tWRITE_ONCE(default_non_root_profile.umount_modules, profile->nrp_config.profile.umount_modules);
\t\tchanged = old_umount != default_uid_policy_umount();
\t}

out_unlock:
\tif (changed)
\t\tksu_uid_policy_changed();
\tmutex_unlock(&ksu_uid_policy_mutex);
\tif (changed)
\t\tksu_uid_policy_notify();
\treturn result;
}
"""

SET_MANAGER_FN = """\
uid_t ksu_manager_appid = KSU_INVALID_APPID;

void ksu_set_manager_appid(uid_t appid)
{
\tbool changed;

\tmutex_lock(&ksu_uid_policy_mutex);
\tchanged = ksu_manager_appid != appid;
\tif (changed) {
\t\tWRITE_ONCE(ksu_manager_appid, appid);
\t\tksu_uid_policy_changed();
\t}
\tmutex_unlock(&ksu_uid_policy_mutex);

\tif (changed)
\t\tksu_uid_policy_notify();
}
"""


def patch_supercall_h():
    t = read(SUPERCALL_H)
    if "KERNEL_SU_UAPI_VERSION 7" in t:
        return "already"
    t = sub(
        t,
        "#define KERNEL_SU_UAPI_VERSION 6\n",
        "// 7: UID policy snapshots and change notifications\n#define KERNEL_SU_UAPI_VERSION 7\n",
        "supercall.h uapi bump",
    )
    t = sub(
        t,
        "struct ksu_get_sulog_fd_cmd {\n\t__u32 flags; /* Input: reserved for future use, must be 0 */\n};\n\n",
        "struct ksu_get_sulog_fd_cmd {\n\t__u32 flags; /* Input: reserved for future use, must be 0 */\n};\n\n"
        + SUPERCALL_STRUCTS,
        "supercall.h structs",
    )
    t = sub(
        t,
        "#define KSU_IOCTL_LOOKUP_SYMBOLS\t\t_IOW('K', 22, struct ksu_lookup_symbols_cmd)\n",
        "#define KSU_IOCTL_LOOKUP_SYMBOLS\t\t_IOW('K', 22, struct ksu_lookup_symbols_cmd)\n"
        "#define KSU_IOCTL_GET_UID_POLICY_SNAPSHOT\t_IOWR('K', 24, struct ksu_get_uid_policy_snapshot_cmd)\n"
        "#define KSU_IOCTL_GET_UID_POLICY_EVENT_FD\t_IOW('K', 25, struct ksu_get_uid_policy_event_fd_cmd)\n",
        "supercall.h ioctls",
    )
    write(SUPERCALL_H, t)
    return "patched"


def patch_allowlist_h():
    t = read(ALLOWLIST_H)
    if "ksu_get_uid_policy_snapshot" in t:
        return "already"
    t = sub(
        t,
        '#include "app_profile.h"\n',
        '#include "app_profile.h"\n\n'
        "struct ksu_get_uid_policy_snapshot_cmd;\n"
        "struct ksu_uid_policy;\n",
        "allowlist.h forward decls",
    )
    t = sub(
        t,
        "bool ksu_uid_should_umount(uid_t uid);\n",
        "bool ksu_uid_should_umount(uid_t uid);\n"
        "int ksu_get_uid_policy_snapshot(struct ksu_get_uid_policy_snapshot_cmd *cmd, struct ksu_uid_policy *entries);\n",
        "allowlist.h snapshot decl",
    )
    write(ALLOWLIST_H, t)
    return "patched"


def patch_allowlist_c():
    t = read(ALLOWLIST_C)
    if "ksu_uid_policy_mutex" in t:
        return "already"
    t = sub(t, "static DEFINE_MUTEX(allowlist_mutex);\n\n", "", "allowlist.c drop private mutex")
    t = sub(
        t,
        "\tstrcpy(default_root_profile.selinux_domain, KSU_DEFAULT_SELINUX_DOMAIN);\n\n"
        "\t// This means that we will umount modules by default!\n"
        "\tdefault_non_root_profile.umount_modules = true;\n\n"
        "\tdefault_root_profile.flags = 0;\n",
        "\tstrcpy(default_root_profile.selinux_domain, KSU_DEFAULT_SELINUX_DOMAIN);\n\n"
        "\tdefault_root_profile.flags = 0;\n",
        "allowlist.c init_default_profiles",
    )
    t = sub(
        t,
        "static struct non_root_profile default_non_root_profile;\n",
        "// This means that we will umount modules by default!\n"
        "static struct non_root_profile default_non_root_profile = { .umount_modules = true };\n",
        "allowlist.c default profile init",
    )
    t = sub(
        t,
        "static bool profile_valid(struct app_profile *profile)\n",
        POLICY_HELPERS + "static bool profile_valid(struct app_profile *profile)\n",
        "allowlist.c policy helpers",
    )
    t = sub(
        t,
        "\tstruct perm_data *p, *np;\n\tint result = 0;\n",
        "\tstruct perm_data *p, *np;\n\tint result = 0;\n\tbool changed = false;\n",
        "allowlist.c changed flag",
    )
    t = sub(
        t,
        "\t\t\tkref_init(&np->ref);\n"
        "\t\t\tmemcpy(&np->profile, profile, sizeof(*profile));\n"
        "\t\t\thlist_replace_rcu(&p->list, &np->list);\n",
        "\t\t\tkref_init(&np->ref);\n"
        "\t\t\tmemcpy(&np->profile, profile, sizeof(*profile));\n"
        "\t\t\tchanged = profile->curr_uid != KSU_APP_PROFILE_PRESERVE_UID && !uid_policy_equal(&p->profile, profile);\n"
        "\t\t\thlist_replace_rcu(&p->list, &np->list);\n",
        "allowlist.c replace branch changed",
    )
    t = sub(
        t,
        "\thash_add_rcu(allow_list, &np->list, np->profile.curr_uid);\n\t++allow_list_count;\n\nout:\n",
        "\thash_add_rcu(allow_list, &np->list, np->profile.curr_uid);\n"
        "\t++allow_list_count;\n"
        "\tchanged = profile->curr_uid != KSU_APP_PROFILE_PRESERVE_UID;\n\nout:\n",
        "allowlist.c new branch changed",
    )
    t = span_replace(
        t,
        "out:\n\tresult = 0;\n",
        "\tmutex_unlock(&allowlist_mutex);\n\treturn result;\n}\n",
        SET_PROFILE_TAIL,
        "allowlist.c set_app_profile tail",
    )
    t = sub(
        t,
        "\tif (unlikely(is_uid_manager(uid))) {\n"
        "\t\t// manager is always allowed!\n"
        "\t\treturn true;\n"
        "\t}\n\n"
        "\tif (allow_shell && uid == SHELL_UID) {\n"
        "\t\treturn true;\n"
        "\t}\n",
        "\tif (uid_policy_allow_su(uid, NULL)) {\n\t\treturn true;\n\t}\n",
        "allowlist.c allow uid helper",
    )
    t = span_replace(
        t,
        "bool ksu_uid_should_umount(uid_t uid)\n{\n",
        "\tif (profile)\n\t\tksu_put_app_profile(profile);\n\treturn res;\n}\n",
        SHOULD_UMOUNT_AND_SNAPSHOT,
        "allowlist.c should_umount + snapshot",
    )
    t = sub(
        t,
        "\t}\n\tmutex_unlock(&allowlist_mutex);\n\n\tif (modified) {\n\t\tsmp_mb();\n\t\tksu_persistent_allow_list();\n\t}\n",
        "\t}\n\tif (modified)\n\t\tksu_uid_policy_changed();\n\tmutex_unlock(&ksu_uid_policy_mutex);\n\n"
        "\tif (modified) {\n\t\tksu_uid_policy_notify();\n\t\tsmp_mb();\n\t\tksu_persistent_allow_list();\n\t}\n",
        "allowlist.c prune notify",
    )
    t = t.replace("allowlist_mutex", "ksu_uid_policy_mutex")
    write(ALLOWLIST_C, t)
    return "patched"


def patch_manager_identity_h():
    t = read(MANAGER_IDENTITY_H)
    if "READ_ONCE(ksu_manager_appid)" in t:
        return "already"
    t = sub(
        t,
        "\treturn ksu_manager_appid != KSU_INVALID_APPID;\n",
        "\treturn READ_ONCE(ksu_manager_appid) != KSU_INVALID_APPID;\n",
        "manager_identity.h valid",
    )
    t = sub(
        t,
        "\treturn ksu_manager_appid;\n}\n\n"
        "static inline void ksu_set_manager_appid(uid_t appid)\n{\n"
        "\tksu_manager_appid = appid;\n}\n\n"
        "static inline void ksu_invalidate_manager_uid()\n{\n"
        "\tksu_manager_appid = KSU_INVALID_APPID;\n}\n",
        "\treturn READ_ONCE(ksu_manager_appid);\n}\n\n"
        "void ksu_set_manager_appid(uid_t appid);\n\n"
        "static inline void ksu_invalidate_manager_uid()\n{\n"
        "\tksu_set_manager_appid(KSU_INVALID_APPID);\n}\n",
        "manager_identity.h setter",
    )
    write(MANAGER_IDENTITY_H, t)
    return "patched"


def patch_throne_tracker_c():
    t = read(THRONE_TRACKER_C)
    if "void ksu_set_manager_appid(uid_t appid)" in t:
        return "already"
    t = sub(
        t,
        "uid_t ksu_manager_appid = KSU_INVALID_APPID;\n",
        SET_MANAGER_FN,
        "throne_tracker.c set_manager_appid",
    )
    write(THRONE_TRACKER_C, t)
    return "patched"


def patch_dispatch_c():
    t = read(DISPATCH_C)
    if "KSU_IOCTL_GET_UID_POLICY_SNAPSHOT" in t:
        return "already"
    old = '\t{ .cmd = KSU_IOCTL_LOOKUP_SYMBOLS, .name = "LOOKUP_SYMBOLS", .handler = do_lookup_symbols, .perm_check = only_root },\n'
    new = old + (
        '\t{ .cmd = KSU_IOCTL_GET_UID_POLICY_SNAPSHOT, .name = "GET_UID_POLICY_SNAPSHOT", '
        ".handler = ksu_uid_policy_get_snapshot, .perm_check = manager_or_root },\n"
        '\t{ .cmd = KSU_IOCTL_GET_UID_POLICY_EVENT_FD, .name = "GET_UID_POLICY_EVENT_FD", '
        ".handler = ksu_uid_policy_get_event_fd, .perm_check = manager_or_root },\n"
    )
    t = sub(t, old, new, "dispatch.c handlers")
    write(DISPATCH_C, t)
    return "patched"


def patch_ksu_c():
    t = read(KSU_C)
    if '#include "policy/uid_policy.c"' in t:
        return "already"
    t = sub(
        t,
        '#include "policy/allowlist.h"\n',
        '#include "policy/allowlist.h"\n#include "policy/uid_policy.h"\n',
        "ksu.c uid_policy.h include",
    )
    t = sub(
        t,
        '#include "policy/allowlist.c"\n',
        '#include "policy/uid_policy.c"\n#include "policy/allowlist.c"\n',
        "ksu.c uid_policy.c include",
    )
    write(KSU_C, t)
    return "patched"


def write_new_files():
    write(UID_POLICY_H, UID_POLICY_H_TEXT)
    write(UID_POLICY_C, UID_POLICY_C_TEXT)


def verify():
    checks = [
        (SUPERCALL_H, ["KERNEL_SU_UAPI_VERSION 7", "struct ksu_uid_policy {",
                       "struct ksu_get_uid_policy_snapshot_cmd {",
                       "struct ksu_get_uid_policy_event_fd_cmd {",
                       "KSU_IOCTL_GET_UID_POLICY_SNAPSHOT", "KSU_IOCTL_GET_UID_POLICY_EVENT_FD"]),
        (ALLOWLIST_H, ["ksu_get_uid_policy_snapshot"]),
        (ALLOWLIST_C, ["ksu_uid_policy_mutex", "uid_policy_allow_su", "uid_policy_should_umount",
                       "ksu_get_uid_policy_snapshot", "ksu_uid_policy_changed", "ksu_uid_policy_notify",
                       "READ_ONCE(default_non_root_profile.umount_modules)"]),
        (MANAGER_IDENTITY_H, ["READ_ONCE(ksu_manager_appid)", "void ksu_set_manager_appid(uid_t appid);"]),
        (THRONE_TRACKER_C, ["void ksu_set_manager_appid(uid_t appid)", "ksu_uid_policy_changed()",
                            "ksu_uid_policy_notify()"]),
        (DISPATCH_C, ["KSU_IOCTL_GET_UID_POLICY_SNAPSHOT", "KSU_IOCTL_GET_UID_POLICY_EVENT_FD"]),
        (KSU_C, ['#include "policy/uid_policy.h"', '#include "policy/uid_policy.c"']),
        (UID_POLICY_C, ["DEFINE_MUTEX(ksu_uid_policy_mutex)", "ksu_uid_policy_get_snapshot",
                        "ksu_uid_policy_get_event_fd", "anon_inode_getfd"]),
    ]
    ok = True
    for rel, markers in checks:
        if not (ROOT / rel).exists():
            print("  [FAIL] %-45s missing" % rel)
            ok = False
            continue
        t = read(rel)
        missing = [m for m in markers if m not in t]
        if missing:
            print("  [FAIL] %-45s missing: %s" % (rel, ", ".join(missing)))
            ok = False
        else:
            print("  [OK]   %-45s %s" % (rel, "all markers"))
    if not ok:
        fail("verification failed - UAPI 7 backport is incomplete")
    print("[uapi7] all UAPI 7 markers verified")


def main():
    print("[uapi7] target: %s" % ROOT)
    write_new_files()
    for fn in (patch_supercall_h, patch_allowlist_h, patch_allowlist_c,
               patch_manager_identity_h, patch_throne_tracker_c,
               patch_dispatch_c, patch_ksu_c):
        print("  %-32s %s" % (fn.__name__[6:], fn()))
    verify()
    print("[uapi7] done")


if __name__ == "__main__":
    main()
