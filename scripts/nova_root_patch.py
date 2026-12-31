#!/usr/bin/env python3
"""
Rewrite ONLY the root-solution section of the upstream build.sh to use
SukiSU Nova's `builtin-new` branch instead of ReSukiSU/BakaSU.

Why builtin-new (not main):
  * main is a GKI/modular design whose kernel_compat.h is ~586 bytes; it relies
    on 5.10+ kernel APIs and needs a long chain of 4.19 backport patches
    (seccomp filter_count, path_mount, TWA_RESUME, selinux 5.10 ABI, ...) that
    compiled but crashed at kernel_init on this 4.19 device.
  * builtin-new ships a full downstream/non-GKI compatibility layer
    (kernel_compat.h ~20KB) that auto-probes the target kernel source via
    Kconfig (KSU_COMPAT_HAS_*, KSU_HAS_*, KSU_TYPE_VAL_TO_STRUCT*). It supports
    "k3.0 ~ mainline" natively and uses LSM function-pointer hooks on sub-6.8
    kernels -- no kprobes dependency, no external backport patches.
  * builtin-new is a unity build (single ksu.o) with its own Makefile, so the
    integration is the standard setup.sh symlink (kernel/ -> drivers/kernelsu)
    plus drivers/Makefile + drivers/Kconfig wiring.
  * KSU must be built-in (=y), NOT a module (=m): builtin-new references core
    kernel symbols (selinux_state, security_hook_heads, _stext, ...) that are
    not EXPORT_SYMBOL'd, so MODPOST fails if compiled as kernelsu.ko.

Everything else (MIUI DTS, toolchain, guards, AnyKernel3 packing) stays
byte-identical to the 7119 baseline. Invoked by apply_patches.sh when
USG_ROOT_NOVA=1.
"""
import sys

p = sys.argv[1]
s = open(p, encoding="utf-8").read()
changes = []
NOVA_COMMIT = "5a3ec4145059ed2c4f22c70a16a28a616e104c33"


def sub(old, new, tag, count=1):
    global s
    n = s.count(old)
    if n != count:
        print("[nova][FATAL] %s: anchor count %d (expected %d)" % (tag, n, count))
        sys.exit(1)
    s = s.replace(old, new, count)
    changes.append(tag)


# 1) KSU_ENABLE: count "nova".
sub(
    'KSU_ENABLE=$([[ "$KSU_VERSION" == "ksu" || "$KSU_VERSION" == "rksu" ]] && echo 1 || echo 0)',
    'KSU_ENABLE=$([[ "$KSU_VERSION" == "ksu" || "$KSU_VERSION" == "rksu" || "$KSU_VERSION" == "nova" ]] && echo 1 || echo 0)',
    "KSU_ENABLE includes nova",
)

# 2) nova case branch: clone builtin-new at a pinned commit, symlink, wire
#    drivers/Makefile + drivers/Kconfig. No 4.19 patch scripts (compat is
#    built in). Bound the cosmetic curl calls in builtin-new's Makefile so
#    GitHub Actions cannot hang on an unreachable API.
nova_branch = (
    '    nova)\n'
    '        KSU_ZIP_STR=SukiSU_Nova\n'
    '        echo "SukiSU-Nova is enabled (builtin-new downstream branch)"\n'
    '        if [ ! -d "KernelSU" ]; then\n'
    '            git clone https://github.com/SukiSU-Nova/SukiSU-Nova.git --no-checkout KernelSU\n'
    '            git -C KernelSU checkout ' + NOVA_COMMIT + '\n'
    '        fi\n'
    '        echo "[nova] HEAD: $(git -C KernelSU rev-parse HEAD)"\n'
    '        if [ "$(git -C KernelSU rev-parse HEAD)" != "' + NOVA_COMMIT + '" ]; then\n'
    '            echo "[nova][FATAL] pinned Nova commit mismatch"; exit 1\n'
    '        fi\n'
    '        if [ ! -f KernelSU/kernel/ksu.c ] || [ ! -f KernelSU/kernel/Makefile ] || [ ! -f KernelSU/kernel/Kconfig ]; then\n'
    '            echo "[nova][FATAL] builtin-new integration files missing"; ls -la KernelSU/kernel | head; exit 1\n'
    '        fi\n'
    '        if [ -n "$NOVA_UAPI7_PATCH" ] && [ -f "$NOVA_UAPI7_PATCH" ]; then\n'
    '            echo "[nova] applying UAPI 7 backport: $NOVA_UAPI7_PATCH"\n'
    '            python3 "$NOVA_UAPI7_PATCH" KernelSU || exit 1\n'
    '        else\n'
    '            echo "[nova][WARN] NOVA_UAPI7_PATCH not set; UAPI stays at 6"\n'
    '        fi\n'
    '        ln -sfn ../KernelSU/kernel drivers/kernelsu\n'
    "        grep -q 'obj-$(CONFIG_KSU) += kernelsu/' drivers/Makefile || printf '\\nobj-$(CONFIG_KSU) += kernelsu/\\n' >> drivers/Makefile\n"
    '        grep -q \'source "drivers/kernelsu/Kconfig"\' drivers/Kconfig || sed -i \'/endmenu/i\\source "drivers/kernelsu/Kconfig"\' drivers/Kconfig\n'
    '        sed -i \'s#$(CURL_BIN) -s "#$(CURL_BIN) -s --connect-timeout 5 --max-time 8 "#g\' KernelSU/kernel/Makefile\n'
    '        ;;\n'
)
sub(
    '    *)\n        KSU_ZIP_STR=NoKernelSU\n',
    nova_branch + '    *)\n        KSU_ZIP_STR=NoKernelSU\n',
    "add nova(builtin-new) case branch",
)

# 3) Skip JackA1ltman syscall-hook/backport patches for Nova.
sub(
    '\nexecute_ksu_patch_scripts\n',
    '\nif [ "$KSU_VERSION" = "nova" ]; then\n'
    '    echo "[nova] skip JackA1ltman syscall-hook/backport patches (builtin-new has its own compat layer)"\n'
    'else\n'
    '    execute_ksu_patch_scripts\n'
    'fi\n',
    "skip legacy hook patches for nova",
)

# 4) SET_CONFIG: builtin-new Kconfig symbols.
old_cfg = (
    '    if [ "$KSU_ENABLE" -eq 1 ]; then\n'
    '        scripts/config --file out/.config -e KSU\n'
    '        scripts/config --file out/.config -e KSU_MULTI_MANAGER_SUPPORT\n'
    '    else\n'
    '        scripts/config --file out/.config -d KSU\n'
    '    fi\n'
)
new_cfg = (
    '    if [ "$KSU_VERSION" = "nova" ]; then\n'
    '        # builtin-new: must be built-in (=y), LSM hooks on 4.19, KPM auto-off on <5.10.\n'
    '        scripts/config --file out/.config -e SECURITY_SELINUX\n'
    '        scripts/config --file out/.config -e SECCOMP\n'
    '        scripts/config --file out/.config -e KSU\n'
    '        scripts/config --file out/.config -e KSU_LSM_SECURITY_HOOKS\n'
    '        scripts/config --file out/.config -e KALLSYMS\n'
    '        scripts/config --file out/.config -e KALLSYMS_ALL\n'
    '        # CRITICAL: the upstream default for the syscall-hook backend is only\n'
    '        # "y" when KSU is built as a module. With KSU=y it silently falls back\n'
    '        # to no backend at all, so init never gets the appended rc lines and\n'
    '        # /data/adb/ksud is never exec\'d (kernel boots, but no su forever).\n'
    '        scripts/config --file out/.config -e KSU_HACK_ARM64_BRANCH_LINK\n'
    '        scripts/config --file out/.config -e KSU_TAMPER_SYSCALL_TABLE\n'
    '    elif [ "$KSU_ENABLE" -eq 1 ]; then\n'
    '        scripts/config --file out/.config -e KSU\n'
    '        scripts/config --file out/.config -e KSU_MULTI_MANAGER_SUPPORT\n'
    '    else\n'
    '        scripts/config --file out/.config -d KSU\n'
    '    fi\n'
)
sub(old_cfg, new_cfg, "SET_CONFIG nova(builtin-new) Kconfig branch")

# 5) external KPM gate must still exist (nova skips it).
if 'if [[ "$KPM_ENABLE" -eq 1 && "$KSU_VERSION" == "ksu" ]]; then' not in s:
    print("[nova][FATAL] external KPM patch gate changed upstream; refusing to build")
    sys.exit(1)
changes.append("external KPM patch gate verified (nova skips it)")

open(p, "w", encoding="utf-8").write(s)
print("[nova] build.sh root section rewritten (builtin-new): " + "; ".join(changes))
