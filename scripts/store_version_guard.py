#!/usr/bin/env python3
"""May store-pull-sync replace a store entry with what the source renders?

    python3 scripts/store_version_guard.py <store config> <rendered config>

Prints ``propose <version>`` (the source is not older than the store) or
``hold <store version> <source version>`` (it is older: NEVER propose that).
Exit 1 when either version cannot be read — an unknown version is never
treated as "not a downgrade".

The order is the one the fleet-manager uses (ga-ops ``scripts/ga_semver.py``),
repeated here because this public repo cannot import from a private one:

    1.3.0-rc.1 < 1.3.0-rc.10 < 1.3.0 < 1.3.0-1 < 1.3.0-13 < 1.3.1

A digits-only suffix is an add-on revision (after the release); any other
suffix is a pre-release (before it).
"""
from __future__ import annotations

import re
import sys

import yaml

_WIDTH = 6
_RE = re.compile(r"^v?(\d+(?:\.\d+)*)(?:[-.]([0-9A-Za-z][0-9A-Za-z.\-]*))?(?:\+[0-9A-Za-z.\-]*)?$")
_PART = re.compile(r"\d+|[A-Za-z]+")
_PRE, _FINAL, _REVISION = 0, 1, 2


def key(v):
    """Comparable key, or ``None`` when ``v`` is not a version."""
    if not isinstance(v, str):
        return None  # includes YAML numbers: `version: 1.10` would read as 1.1
    m = _RE.match(v)
    if not m:
        return None
    nums, suffix = m.groups()
    fields = [int(x) for x in nums.split(".")]
    if len(fields) > _WIDTH:
        return None
    numbers = tuple(fields + [0] * (_WIDTH - len(fields)))
    if not suffix:
        return (numbers, _FINAL, ())
    if suffix.isdigit():
        return (numbers, _REVISION, (int(suffix),))
    return (numbers, _PRE, tuple((0, int(p), "") if p.isdigit() else (1, 0, p.lower())
                                 for p in _PART.findall(suffix)))


def read_version(path: str) -> str:
    """The ``version`` of an add-on config. Raises ValueError when unreadable."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
    except (OSError, yaml.YAMLError) as e:
        raise ValueError(f"{path}: cannot read: {e}") from e
    v = doc.get("version") if isinstance(doc, dict) else None
    if key(v) is None:
        raise ValueError(f"{path}: unreadable version {v!r}")
    return v


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: store_version_guard.py <store config> <rendered config>", file=sys.stderr)
        return 2
    try:
        store, source = read_version(argv[0]), read_version(argv[1])
    except ValueError as e:
        print(f"::error::{e}", file=sys.stderr)
        return 1
    print(f"hold {store} {source}" if key(source) < key(store) else f"propose {source}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
