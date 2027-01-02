#!/usr/bin/env python3
"""Fail when the committed translation files do not have the strings of the code.

Run after extract_messages and update_catalog: compares what those wrote with what is committed. Only the strings and
their translations count. The header (year, dates, version, who made it), comments, file locations and the order
change by themselves and never fail a build."""
import io
import subprocess
import sys

from babel.messages.pofile import read_po

PATH = 'changedetectionio/translations'


def strings(content):
    # The entry with the empty id is the header
    return {(m.context, m.id): (m.string, 'fuzzy' in m.flags) for m in read_po(io.BytesIO(content)) if m.id}


def git(*args):
    return subprocess.run(['git', *args], check=True, capture_output=True).stdout


files = [f for f in git('ls-files', PATH).decode().splitlines() if f.endswith(('.po', '.pot'))]
if not files:
    sys.exit(f"ERROR: No translation files found in {PATH}")

failed = False
for name in files:
    committed = strings(git('show', f'HEAD:{name}'))
    with open(name, 'rb') as f:
        current = strings(f.read())
    for label, keys in (('missing', current.keys() - committed.keys()),
                        ('not used any more', committed.keys() - current.keys()),
                        ('changed', {k for k in current.keys() & committed.keys() if current[k] != committed[k]})):
        if keys:
            failed = True
            print(f"{name}: {len(keys)} {label}")
            for key in sorted(keys, key=str)[:10]:
                print(f"    {key[1]!r}")

if failed:
    sys.exit("ERROR: Translation catalog is out of sync. Run: python setup.py extract_messages && "
             "python setup.py update_catalog && python setup.py compile_catalog")
print(f"{len(files)} translation files have the strings of the code")
