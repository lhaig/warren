#!/usr/bin/env python3
"""Manifest of a pinned rpm set: write, read, verify.

Format (``work/manifest.tsv``): one line per rpm, tab separated, LF line ends,
no header:

    name  epoch  version  release  arch  sha256

* Sorted by name, plain codepoint order (uppercase before lowercase); names
  are unique (one rpm per name).
* ``epoch`` is always a decimal integer. ``0`` means the header carries no
  Epoch tag (rpm treats a missing epoch as 0), so the column is never empty.
  Task 4.4 (make-capsules.py) reads it this way.
* ``sha256`` is the hex digest of the rpm file.
* The rpm file name is ``name-version-release.arch.rpm`` (no epoch), the name
  dnf gives downloads. ``specs`` prints the ``name-epoch:version-release.arch``
  specs used for a pinned re-fetch.

CLI: write RPMDIR OUT | verify MANIFEST RPMDIR | specs MANIFEST | summary RPMDIR
"""
import collections
import hashlib
import os
import re
import sys

import closure

Entry = collections.namedtuple("Entry", "name epoch version release arch sha256")

NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._+-]*$")
EVR_RE = re.compile(r"^[A-Za-z0-9._+~^]+$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def nevra(e):
    return "%s-%s:%s-%s.%s" % (e.name, e.epoch, e.version, e.release, e.arch)


def filename(e):
    return "%s-%s-%s.%s.rpm" % (e.name, e.version, e.release, e.arch)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate(e):
    checks = [(NAME_RE, e.name, "name"), (EVR_RE, e.version, "version"),
              (EVR_RE, e.release, "release"), (SHA_RE, e.sha256, "sha256"),
              (re.compile(r"^[0-9]+$"), e.epoch, "epoch")]
    for rx, value, label in checks:
        if not rx.match(value):
            raise ValueError("invalid %s %r in manifest entry for %r"
                             % (label, value, e.name))
    if e.arch not in closure.ALLOWED_ARCH:
        raise ValueError("invalid arch %r for %r" % (e.arch, e.name))


def write_manifest(entries, path):
    entries = sorted(entries, key=lambda e: e.name)
    for e in entries:
        validate(e)
    names = [e.name for e in entries]
    if len(set(names)) != len(names):
        raise ValueError("duplicate names in manifest")
    with open(path, "w", newline="\n") as fh:
        for e in entries:
            fh.write("\t".join(e) + "\n")


def read_manifest(path):
    entries = []
    with open(path, newline="") as fh:
        text = fh.read()
    for n, line in enumerate(text.split("\n")[:-1] if text.endswith("\n")
                             else text.split("\n"), 1):
        fields = line.split("\t")
        if len(fields) != 6:
            raise ValueError("%s:%d: expected 6 tab-separated fields, got %d"
                             % (path, n, len(fields)))
        e = Entry(*fields)
        validate(e)
        entries.append(e)
    names = [e.name for e in entries]
    if len(set(names)) != len(names):
        dup = sorted({x for x in names if names.count(x) > 1})
        raise ValueError("duplicate name in manifest: %s" % ", ".join(dup))
    return sorted(entries, key=lambda e: e.name)


def entries_from_dir(rpmdir):
    ts = closure.make_ts()
    entries = []
    for fn in sorted(os.listdir(rpmdir)):
        if not fn.endswith(".rpm"):
            continue
        h = closure.read_header(ts, os.path.join(rpmdir, fn))
        rpm = closure.rpm
        entries.append(Entry(
            h[rpm.RPMTAG_NAME], str(h[rpm.RPMTAG_EPOCH] or 0),
            h[rpm.RPMTAG_VERSION], h[rpm.RPMTAG_RELEASE], h[rpm.RPMTAG_ARCH],
            sha256_file(os.path.join(rpmdir, fn))))
    return sorted(entries, key=lambda e: e.name)


def verify_dir(entries, rpmdir):
    """Problems (empty = ok): missing, extra and sha256-mismatched files."""
    problems = []
    expected = {filename(e): e for e in entries}
    present = {fn for fn in os.listdir(rpmdir) if fn.endswith(".rpm")}
    for fn in sorted(set(expected) - present):
        problems.append("missing: %s (NEVRA no longer available?)" % fn)
    for fn in sorted(present - set(expected)):
        problems.append("extra: %s is not in the manifest" % fn)
    for fn in sorted(set(expected) & present):
        got = sha256_file(os.path.join(rpmdir, fn))
        if got != expected[fn].sha256:
            problems.append("sha256 mismatch: %s expected %s got %s"
                            % (fn, expected[fn].sha256, got))
    return problems


def summary(rpmdir, top=10):
    files = sorted((os.path.getsize(os.path.join(rpmdir, f)), f)
                   for f in os.listdir(rpmdir) if f.endswith(".rpm"))
    total = sum(s for s, _ in files)
    lines = ["rpms: %d" % len(files), "total bytes: %d (%.1f MB)"
             % (total, total / 1e6), "largest %d:" % top]
    lines += ["  %10d  %s" % (s, f) for s, f in reversed(files[-top:])]
    return lines


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    usage = ("usage: manifest.py write RPMDIR OUT | verify MANIFEST RPMDIR | "
             "specs MANIFEST | summary RPMDIR")
    try:
        cmd, args = argv[0], argv[1:]
        if cmd == "write" and len(args) == 2:
            write_manifest(entries_from_dir(args[0]), args[1])
        elif cmd == "verify" and len(args) == 2:
            problems = verify_dir(read_manifest(args[0]), args[1])
            for p in problems:
                print(p)
            return 1 if problems else 0
        elif cmd == "specs" and len(args) == 1:
            for e in read_manifest(args[0]):
                print(nevra(e))
        elif cmd == "summary" and len(args) == 1:
            print("\n".join(summary(args[0])))
        else:
            print(usage, file=sys.stderr)
            return 2
    except (IndexError, ValueError, OSError) as exc:
        if isinstance(exc, IndexError):
            print(usage, file=sys.stderr)
        else:
            print("error: %s" % exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
