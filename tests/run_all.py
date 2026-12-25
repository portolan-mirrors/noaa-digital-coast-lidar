#!/usr/bin/env python3
"""Run every gate. Exit non-zero if any fails.

The list is explicit rather than globbed so that the gates are visible in one
place and adding one is a deliberate edit. Run from anywhere:

    python3 tests/run_all.py
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

TESTS = [
    "test_unit.py",          # offline: parsers, Hilbert order, sync digests, docs helpers
    "test_query_fences.py",  # offline: the SQL fence scanner
    "test_publish.py",       # offline: the publish boundary
    "test_links.py",         # the build in publish_dir
    "test_item_indexes.py",
    "test_stac_valid.py",
    "test_conformance.py",
]

failed = []
for name in TESTS:
    path = HERE / name
    if not path.exists():
        continue
    print(f"\n=== {name} " + "=" * (60 - len(name)), flush=True)
    if subprocess.run([sys.executable, str(path)]).returncode != 0:
        failed.append(name)

print()
if failed:
    print("FAILED: " + ", ".join(failed))
    raise SystemExit(1)
print("all gates passed")
