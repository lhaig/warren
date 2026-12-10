#!/usr/bin/env python3
"""make-capsules.py WORKDIR: write WORKDIR/recipes/<name>/<name>.recipe.

See capsules.py and docs/build-notes.md for the mapping rules.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import capsules  # noqa: E402


def main(argv):
    if len(argv) != 1:
        print("usage: make-capsules.py WORKDIR", file=sys.stderr)
        return 2
    try:
        n = capsules.generate(argv[0])
    except (ValueError, OSError) as exc:
        print("make-capsules: %s" % exc, file=sys.stderr)
        return 1
    print("make-capsules: wrote %d recipes under %s/recipes" % (n, argv[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
