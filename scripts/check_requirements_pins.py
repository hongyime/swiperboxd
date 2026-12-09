#!/usr/bin/env python3
"""Fail when requirements.txt drifts from the hash-pinned requirements-ci.txt."""

import re
import sys

PATTERN = re.compile(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==([^ ;\\\n]+)")


def pins(path):
    found = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            match = PATTERN.match(line)
            if match:
                found[match.group(1).lower().replace("_", "-")] = match.group(2)
    return found


def main():
    runtime = pins(sys.argv[1] if len(sys.argv) > 1 else "requirements.txt")
    ci = pins(sys.argv[2] if len(sys.argv) > 2 else "requirements-ci.txt")
    drift = {
        name: (version, ci.get(name))
        for name, version in runtime.items()
        if ci.get(name) != version
    }
    if drift:
        for name, (want, have) in sorted(drift.items()):
            print(f"{name}: requirements.txt={want} requirements-ci.txt={have}")
        print(
            "Regenerate with: uv pip compile requirements.txt --generate-hashes "
            "--no-header --python-version 3.12 -o requirements-ci.txt"
        )
        return 1
    print(f"requirements pins match ({len(runtime)} direct dependencies)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
