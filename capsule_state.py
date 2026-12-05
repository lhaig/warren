#!/usr/bin/env python3
"""Decisions for commit-capsules.sh: what to do per capsule, and the check.

Input is the output of ``conary rq --labels`` on the bootstrap label (one
``name=label/version-sourcecount[-buildcount]`` line per package; a trailing
``-buildcount`` marks a binary, ``name:source`` a source trove; components
are not listed by rq and are ignored here).

  capsule_state.py plan   MANIFEST LABEL < rq   -> name<TAB>version<TAB>action
  capsule_state.py verify MANIFEST LABEL [EXTRA...] < rq
                                                -> count; exit 1 on a mismatch
                                                   (EXTRA: non-capsule troves)
  capsule_state.py warnings LOG...              -> count per warning class

Actions (the manifest's mapped Conary version is the one wanted):

  skip    the binary trove at that version exists
  cook    the :source at that version exists but no such binary (the script
          was stopped between the commit and the cook; ``cvc newpkg`` would
          refuse an existing :source)
  resync  a :source exists at another version: check it out, replace the
          files, commit, then cook
  full    neither exists: newpkg, add, commit, cook
"""
import collections
import re
import sys

import capsules
import manifest

# Troves on the label that are not capsules: conary (commit-conary.sh) and the
# group (commit-group.sh).  verify neither counts nor reports them.
NON_CAPSULE = frozenset({"conary", "group-bootstrap"})

LINE_RE = re.compile(r"^(?P<name>[^=\s]+)=(?P<label>[^/\s]+)/(?P<ver>\S+)$")
WARNING_RE = re.compile(r"^warning: ([A-Za-z0-9_]+): ")


def parse_rq(text, label):
    """(binaries, sources): name -> [versions seen] for troves on label."""
    binaries = collections.defaultdict(list)
    sources = collections.defaultdict(list)
    for line in text.splitlines():
        if not line.strip():
            continue
        m = LINE_RE.match(line)
        if not m:
            raise ValueError("cannot parse rq line: %r" % line)
        parts = m.group("ver").split("-")
        if len(parts) not in (2, 3):
            raise ValueError("cannot parse rq version: %r" % line)
        if m.group("label") != label:
            continue
        name = m.group("name")
        if name.endswith(":source"):
            sources[name[:-len(":source")]].append(parts[0])
        elif ":" in name:
            continue                    # a component
        elif len(parts) == 3:
            binaries[name].append(parts[0])
        # a two-part version without :source is not something rq prints
    return dict(binaries), dict(sources)


def decide(name, version, binaries, sources):
    if version in binaries.get(name, ()):
        return "skip"
    src = sources.get(name, ())
    if version in src:
        return "cook"
    if src:
        return "resync"
    return "full"


def plan(entries, rq_text, label):
    binaries, sources = parse_rq(rq_text, label)
    return [(e.name, capsules.conary_version(e.version),
             decide(e.name, capsules.conary_version(e.version),
                    binaries, sources)) for e in entries]


def verify(entries, rq_text, label, extra=()):
    """(number of capsule names found, problems) against the manifest.

    ``extra`` names troves that are on the label but are not capsules (conary,
    later the group); they are neither counted nor reported unless the
    manifest also lists them.
    """
    binaries, _ = parse_rq(rq_text, label)
    want_names = {e.name for e in entries}
    binaries = {n: v for n, v in binaries.items()
                if n in want_names or n not in extra}
    want = {e.name: capsules.conary_version(e.version) for e in entries}
    problems = []
    for name in sorted(want):
        if name not in binaries:
            problems.append("missing: %s" % name)
    for name in sorted(binaries):
        if name not in want:
            problems.append("extra: %s" % name)
            continue
        if len(binaries[name]) > 1:
            problems.append("duplicate: %s %s" % (name, binaries[name]))
        if want[name] not in binaries[name]:
            problems.append("version: %s has %s, manifest says %s"
                            % (name, binaries[name], want[name]))
    return len(binaries), problems


KERNEL_DEP = "kernel() dependency without hash version"


def count_warnings(paths):
    counts = collections.Counter()
    for path in paths:
        with open(path, errors="replace") as fh:
            text = fh.read()
        # cvc redraws its progress line with \r, and a warning can follow it
        for line in text.replace("\r", "\n").split("\n"):
            if not line.startswith("warning:"):
                continue
            m = WARNING_RE.match(line)
            if m:
                counts[m.group(1)] += 1
            elif line.startswith("warning: dependency 'kernel("):
                counts[KERNEL_DEP] += 1
            else:
                counts["(unclassified)"] += 1
    return dict(counts)


def main(argv):
    if len(argv) >= 2 and argv[0] == "warnings":
        for cls, n in sorted(count_warnings(argv[1:]).items(),
                             key=lambda kv: (-kv[1], kv[0])):
            print("%7d  %s" % (n, cls))
        return 0
    if (len(argv) < 3 or argv[0] not in ("plan", "verify")
            or (argv[0] == "plan" and len(argv) != 3)):
        sys.stderr.write(__doc__)
        return 2
    entries = manifest.read_manifest(argv[1])
    text = sys.stdin.read()
    if argv[0] == "plan":
        for name, version, action in plan(entries, text, argv[2]):
            print("%s\t%s\t%s" % (name, version, action))
        return 0
    count, problems = verify(entries, text, argv[2],
                           NON_CAPSULE.union(argv[3:]))
    print("capsule troves on %s: %d, manifest lines: %d"
          % (argv[2], count, len(entries)))
    for p in problems:
        sys.stderr.write("%s\n" % p)
    return 1 if problems or count != len(entries) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
