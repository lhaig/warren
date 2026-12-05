#!/usr/bin/env python3
"""Checks on the root installed by install-root.sh (task 4.8).

  root_checks.py nevra-diff MANIFEST < rpm-qa     -> missing/extra NEVRAs; exit 1
  root_checks.py count MANIFEST EXTRA < conary-query
                                                  -> trove count; exit 1 unless
                                                     manifest lines + EXTRA
  root_checks.py verify-classify GHOSTS < conary-verify
                                                  -> accepted differences with
                                                     reasons; exit 1 on any other
                                                     (GHOSTS: rpm file list, below)
  root_checks.py passwd-check ROOT                -> root, sshd, systemd-* users
                                                     and their groups; exit 1
  root_checks.py version VERSION_PREFIX < conary-version
                                                  -> exit 1 unless it starts so

rpm-qa is ``rpm --root R -qa --qf '%{NAME}\\t%{EPOCHNUM}\\t%{VERSION}\\t
%{RELEASE}\\t%{ARCH}\\n'``: EPOCHNUM prints 0 for no epoch, the manifest's
convention.  GHOSTS is ``rpm --root R -qa --qf '[%{FILEFLAGS:fflags}\\t%{FILENAMES}\\n]'``.
gpg-pubkey pseudo packages are not packages of the set and are
reported as extra like any other.
"""
import collections
import fnmatch
import os
import re
import sys

import manifest

GHOST_REASON = ("rpm %ghost: rpm owns the path but does not install its "
                "content; scriptlets and programs create or change it, or "
                "nothing does")

# Differences of `conary verify --all` that are expected and are not %ghost
# files: each is a file that an rpm scriptlet legitimately rewrites after
# Conary laid down the capsule's payload.  (glob, kinds, reason).  Only add an
# entry after the difference has been seen in a real run and explained; a path
# that matches nothing here (and is no %ghost) fails the stage.
ACCEPTED = [
    ("/etc/passwd", ("Mod",),
     "setup's config file; the sysusers and useradd scriptlets add the "
     "system users"),
    ("/etc/group", ("Mod",), "setup's config file; scriptlets add the groups"),
    ("/etc/shadow", ("Mod",),
     "setup's config file; scriptlets add the users' entries"),
    ("/etc/gshadow", ("Mod",),
     "setup's config file; scriptlets add the groups' entries"),
    ("/usr/lib64/gconv/gconv-modules.cache", ("Mod",),
     "glibc ships it empty (not %ghost); glibc's scriptlet regenerates it "
     "with iconvconfig"),
    ("/var/lib/dhcpcd", ("Mod",),
     "group dhcpcd (gid created in the root's /etc/group by the package's "
     "sysusers) is looked up in the host's group database when verify stats "
     "the file, so it reads as +<gid>; the directory is correct"),
]


SAMPLE = 5
SAMPLE_ALL = 12


def read_nevras(text):
    """Set of (name, epoch, version, release, arch) from rpm -qa output."""
    out = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 5:
            raise ValueError("bad rpm -qa line %r" % line)
        name, epoch, version, release, arch = parts
        out.add((name, str(int(epoch)), version, release, arch))
    return out


def manifest_nevras(entries):
    return {(e.name, e.epoch, e.version, e.release, e.arch) for e in entries}


def fmt(t):
    return "%s-%s:%s-%s.%s" % t


def nevra_diff(entries, rpm_qa_text):
    """(missing, extra): sorted NEVRA strings, manifest vs installed."""
    want = manifest_nevras(entries)
    have = read_nevras(rpm_qa_text)
    return (sorted(fmt(t) for t in want - have),
            sorted(fmt(t) for t in have - want))


def count_troves(text):
    return len([l for l in text.splitlines() if l.strip()])


# one difference: "   Del -rw-r--r--    1 root  root  26121 2026-03-31 15:27:12 UTC /path[ -> target]"
VERIFY_RE = re.compile(
    r"^\s+(\w+)\s+[-dlcbps][-rwxsStT]{9}\s+\d+\s+\S+\s+\S+\s+\d+\s+"
    r"\d{4}-\d\d-\d\d\s+\d\d:\d\d:\d\d\s+\S+\s+(/.*?)(?: -> .*)?$")
VERIFY_NEW_RE = re.compile(r"^\s+--->")
# "Update  name (old -> new)": the trove a group of differences belongs to
VERIFY_HEADER_RE = re.compile(r"^(Update|Install)\s+\S+")
# `conary verify` repeats each missing file as a warning
VERIFY_WARNING_RE = re.compile(r"^warning: (/.*) is missing \(use remove")


def parse_ghosts(text):
    """Set of paths that rpm lists as %ghost, from the GHOSTS output."""
    out = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        flags, sep, path = line.partition("\t")
        if not sep:
            raise ValueError("bad ghost list line %r" % line)
        if "g" in flags:
            out.add(path)
    return out


def parse_verify(text):
    """[(kind, path)] from `conary verify` output.  Trove header lines and the
    missing-file warnings (a repeat of a Del line) are skipped; any other line
    is returned with kind '?' so that it fails the stage."""
    out = []
    after_mod = False
    for line in text.splitlines():
        if not line.strip() or VERIFY_HEADER_RE.match(line):
            continue
        m = VERIFY_RE.match(line)
        if m:
            out.append((m.group(1), m.group(2)))
            after_mod = m.group(1) == "Mod"
            continue
        # a Mod is followed by a line with the new attributes
        if after_mod and VERIFY_NEW_RE.match(line):
            after_mod = False
            continue
        after_mod = False
        if not VERIFY_WARNING_RE.match(line):
            out.append(("?", line.strip()))
    return out


def classify_verify(diffs, ghosts=frozenset(), accepted=None):
    """(accepted, rejected): lists of (kind, path[, reason])."""
    table = ACCEPTED if accepted is None else accepted
    ok, bad = [], []
    for kind, path in diffs:
        if kind != "?" and path in ghosts:
            ok.append((kind, path, GHOST_REASON))
            continue
        for glob, kinds, reason in table:
            if fnmatch.fnmatchcase(path, glob) and (kinds is None
                                                    or kind in kinds):
                ok.append((kind, path, reason))
                break
        else:
            bad.append((kind, path))
    return ok, bad


def read_colon_file(path):
    names = set()
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                fields = line.split(":")
                if len(fields) < 3 or not fields[0]:
                    raise ValueError("malformed line in %s: %r" % (path, line))
                names.add(fields[0])
    return names


def passwd_problems(users, groups):
    problems = []
    for need in ("root", "sshd"):
        if need not in users:
            problems.append("user %s missing from /etc/passwd" % need)
        if need not in groups:
            problems.append("group %s missing from /etc/group" % need)
    sysd = sorted(u for u in users if u.startswith("systemd-"))
    if not sysd:
        problems.append("no systemd-* user in /etc/passwd")
    for u in sysd:
        if u not in groups:
            problems.append("group %s missing from /etc/group" % u)
    return problems


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else ""
    if cmd == "nevra-diff" and len(argv) == 2:
        entries = manifest.read_manifest(argv[1])
        missing, extra = nevra_diff(entries, sys.stdin.read())
        print("manifest %d, missing %d, extra %d"
              % (len(entries), len(missing), len(extra)))
        for m in missing:
            print("missing %s" % m)
        for e in extra:
            print("extra   %s" % e)
        return 1 if missing or extra else 0
    if cmd == "count" and len(argv) == 3:
        want = len(manifest.read_manifest(argv[1])) + int(argv[2])
        have = count_troves(sys.stdin.read())
        print("troves %d, expected %d" % (have, want))
        return 0 if have == want else 1
    if cmd == "verify-classify" and len(argv) == 2:
        with open(argv[1], encoding="utf-8", errors="surrogateescape") as fh:
            ghosts = parse_ghosts(fh.read())
        ok, bad = classify_verify(parse_verify(sys.stdin.read()), ghosts)
        print("verify differences: %d accepted, %d unexplained"
              % (len(ok), len(bad)))
        # one line per reason, not one per path: there are tens of thousands
        by_reason = collections.defaultdict(list)
        for kind, path, reason in ok:
            by_reason[reason].append((kind, path))
        for reason, items in sorted(by_reason.items()):
            kinds = collections.Counter(k for k, _ in items)
            print("accepted %d (%s): %s" % (
                len(items), ", ".join("%s %d" % kv for kv in sorted(kinds.items())),
                reason))
            for kind, path in sorted(items, key=lambda i: i[1])[:SAMPLE]:
                print("    e.g. %-4s %s" % (kind, path))
            if len(items) <= SAMPLE_ALL:
                for kind, path in sorted(items, key=lambda i: i[1])[SAMPLE:]:
                    print("         %-4s %s" % (kind, path))
        for kind, path in bad:
            print("UNEXPLAINED %-4s %s" % (kind, path))
        return 1 if bad else 0
    if cmd == "passwd-check" and len(argv) == 2:
        etc = os.path.join(argv[1], "etc")
        problems = passwd_problems(read_colon_file(os.path.join(etc, "passwd")),
                                   read_colon_file(os.path.join(etc, "group")))
        for p in problems:
            print("FAIL %s" % p)
        if not problems:
            users = sorted(u for u in read_colon_file(
                os.path.join(etc, "passwd")) if u.startswith("systemd-"))
            print("passwd ok: root, sshd, %s" % ", ".join(users))
        return 1 if problems else 0
    if cmd == "version" and len(argv) == 2:
        text = sys.stdin.read().strip()
        print("conary --version: %s" % text)
        return 0 if text.startswith(argv[1]) else 1
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
