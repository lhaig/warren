#!/usr/bin/env python3
"""Compare what two changesets provide: soname dependencies and file paths.

  provides_diff.py CAPSULE.ccs SOURCE.ccs   -> the differences, one a line;
                                               exit 1 if there are any

Runs ``conary showcs --all --all-troves --file-deps --lsl`` on both (conary
from $CONARY_SRC, default /src) and parses the text.  Components are not
compared: all the components of a changeset are taken together, because the
capsule keeps everything in :rpm and the source build splits :lib, :devel and
:devellib.  Only ``Provides:`` sections count for sonames, and the soname
flags (the symbol versions) are part of the dependency.

parse() and diff() are pure, so tests run on saved showcs output.
"""
import os
import re
import subprocess
import sys
import tempfile

FILE_RE = re.compile(
    r"^\s+[-dlbcps][-rwxsStT]{9}\s+\d+\s+\S+\s+\S+\s+\d+\s+"
    r"\S+\s+\S+\s+\S+\s+(?P<path>\S.*?)(?: -> .*)?$")
SECTION_RE = re.compile(r"^\s+(Provides|Requires):\s*$")
SONAME_RE = re.compile(r"^\s+(soname: \S.*)$")


def parse(text):
    """showcs output -> {'soname': set of provides, 'file': set of paths}."""
    out = {"soname": set(), "file": set()}
    section = None
    for line in text.splitlines():
        m = SECTION_RE.match(line)
        if m:
            section = m.group(1)
            continue
        m = FILE_RE.match(line)
        if m:
            out["file"].add(m.group("path"))
            section = None
            continue
        m = SONAME_RE.match(line)
        if m and section == "Provides":
            out["soname"].add(m.group(1))
        elif not line.strip():
            section = None
    return out


def diff(a, b):
    """Two parse() results -> {kind: (only in a, only in b, common)}."""
    return {kind: (a[kind] - b[kind], b[kind] - a[kind], a[kind] & b[kind])
            for kind in a}


def showcs(path):
    """The showcs text of a changeset file."""
    src = os.environ.get("CONARY_SRC", "/src")
    env = dict(os.environ, PYTHONPATH=src)
    with tempfile.TemporaryDirectory() as root:   # showcs opens a database
        res = subprocess.run(
            [sys.executable, os.path.join(src, "commands", "conary"), "showcs",
             "--root", root, "--all", "--all-troves", "--file-deps", "--lsl",
             path],
            capture_output=True, text=True, env=env)
    if res.returncode:
        raise SystemExit("showcs %s failed: %s" % (path, res.stderr.strip()))
    return res.stdout


def report(d, name_a="capsule", name_b="source"):
    """The differences as lines; empty if there are none."""
    lines = []
    for kind in sorted(d):
        only_a, only_b, _ = d[kind]
        lines += ["%s only in %s: %s" % (kind, name_a, x) for x in sorted(only_a)]
        lines += ["%s only in %s: %s" % (kind, name_b, x) for x in sorted(only_b)]
    return lines


def main(argv):
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    lines = report(diff(parse(showcs(argv[1])), parse(showcs(argv[2]))))
    print("\n".join(lines))
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
