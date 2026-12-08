#!/usr/bin/env python3
"""Backport seccomp filter_count accounting expected by SukiSU Nova."""
from pathlib import Path
import re


def replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise SystemExit(f'{label} anchor count {count}, expected 1')
    return text.replace(old, new, 1)


# Nova clears current->seccomp.filter_count, introduced upstream after 4.19.
# Backport the field plus standard attach and TSYNC accounting.
p = Path('include/linux/seccomp.h')
s = p.read_text()
anchor = 'struct seccomp {\n\tint mode;\n\tstruct seccomp_filter *filter;'
replacement = 'struct seccomp {\n\tint mode;\n\tatomic_t filter_count;\n\tstruct seccomp_filter *filter;'
if 'atomic_t filter_count;' in s:
    raise SystemExit('seccomp filter_count field already present; refusing duplicate patch')
s = replace_once(s, anchor, replacement, 'seccomp struct')
if '#include <linux/atomic.h>' not in s:
    s = replace_once(s, '#ifdef CONFIG_SECCOMP\n', '#ifdef CONFIG_SECCOMP\n#include <linux/atomic.h>\n', 'seccomp atomic include')
p.write_text(s)

p = Path('kernel/seccomp.c')
s = p.read_text()
attach = '\tfilter->prev = current->seccomp.filter;\n\tcurrent->seccomp.filter = filter;'
s = replace_once(s, attach, attach + '\n\tatomic_inc(&current->seccomp.filter_count);', 'seccomp attach accounting')
pattern = r'(?m)^(\s*)smp_store_release\(\s*&thread->seccomp\.filter\s*,\s*caller->seccomp\.filter\s*\);'
def add_tsync_count(m):
    indent = m.group(1)
    return m.group(0) + '\n' + indent + 'atomic_set(&thread->seccomp.filter_count,\n' + indent + '           atomic_read(&caller->seccomp.filter_count));'
s, count = re.subn(pattern, add_tsync_count, s)
if count != 1:
    raise SystemExit(f'seccomp TSYNC accounting regex match count {count}, expected 1')
p.write_text(s)

p = Path('init/init_task.c')
s = p.read_text()
# Insert immediately before the initializer's closing brace, anchored to the
# following EXPORT_SYMBOL so unrelated initializers cannot match.
pattern = r'(?m)^};(?=\s*EXPORT_SYMBOL\(init_task\);)'
replacement = '#ifdef CONFIG_SECCOMP\n\t.seccomp = { .filter_count = ATOMIC_INIT(0) },\n#endif\n};'
s, count = re.subn(pattern, replacement, s)
if count != 1:
    raise SystemExit(f'init_task closing initializer anchor count {count}, expected 1')
p.write_text(s)
print('Applied Linux 4.19 seccomp filter_count field and accounting')
