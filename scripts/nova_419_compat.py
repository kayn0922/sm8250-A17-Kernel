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
old = '''                {
                    struct clocksource **curr_cs_ptr =
                        (struct clocksource **)find_kernel_symbol_exact(
                            "curr_clocksource");
                    if (curr_cs_ptr && *curr_cs_ptr) {
                        (*curr_cs_ptr)->vdso_clock_mode =
                            VDSO_CLOCKMODE_ARCHTIMER;
                    } else {
                        pr_warn("ksu: set_spoof_cpu failed to resolve 'curr_clocksource'\\n");
                        ++missing;
                    }
                }

                {
                    enum vdso_clock_mode *vd_default =
                        (enum vdso_clock_mode *)find_kernel_symbol_exact(
                            "vdso_default");
                    if (vd_default) {
                        *vd_default = VDSO_CLOCKMODE_ARCHTIMER;
                    } else {
                        pr_warn("ksu: set_spoof_cpu failed to resolve 'vdso_default'\\n");
                        ++missing;
                    }
                }
'''
new = '''#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)
                {
                    struct clocksource **curr_cs_ptr =
                        (struct clocksource **)find_kernel_symbol_exact(
                            "curr_clocksource");
                    if (curr_cs_ptr && *curr_cs_ptr) {
                        (*curr_cs_ptr)->vdso_clock_mode =
                            VDSO_CLOCKMODE_ARCHTIMER;
                    } else {
                        pr_warn("ksu: set_spoof_cpu failed to resolve 'curr_clocksource'\\n");
                        ++missing;
                    }
                }

                {
                    enum vdso_clock_mode *vd_default =
                        (enum vdso_clock_mode *)find_kernel_symbol_exact(
                            "vdso_default");
                    if (vd_default) {
                        *vd_default = VDSO_CLOCKMODE_ARCHTIMER;
                    } else {
                        pr_warn("ksu: set_spoof_cpu failed to resolve 'vdso_default'\\n");
                        ++missing;
                    }
                }
#endif
'''
if old not in s:
    # Do not fail on formatting drift: identify the exact unavailable member write.
    pattern = r'(?ms)^\s*\{\s*struct clocksource \*\*curr_cs_ptr\s*=.*?^\s*\}\s*\n\s*\{\s*enum vdso_clock_mode \*vd_default\s*=.*?^\s*\}\s*'
    s, count = re.subn(pattern, lambda m: '#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)\n' + m.group(0) + '#endif\n', s)
    if count != 1:
        raise SystemExit(f'cpu_spoof vDSO clocksource block match count {count}, expected 1')
else:
    s = s.replace(old, new, 1)
p.write_text(s)
print('Applied Linux 4.19 cpu_spoof clocksource compatibility guard')
