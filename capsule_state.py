#!/usr/bin/env python3
"""Decisions for commit-capsules.sh: what to do per capsule, and the check.

Input is the output of ``conary rq --labels`` on the bootstrap label (one
``name=label/version-sourcecount[-buildcount]`` line per package; a trailing
``-buildcount`` marks a binary, ``name:source`` a source trove; components
are not listed by rq and are ignored here).

  capsule_state.py plan   MANIFEST LABEL [--files RQLS] [--source-built FILE]
                          [--epochs FILE] < rq  -> name<TAB>version<TAB>action
  capsule_state.py verify MANIFEST LABEL [--epochs FILE] [EXTRA...] < rq
                                                -> count; exit 1 on a mismatch
                                                   (EXTRA: non-capsule troves)
  capsule_state.py glibc-pin MANIFEST < rq-ls-glibc
                                                -> exit 1 when glibc-devel is not
                                                   the runtime glibc release
  capsule_state.py warnings LOG...              -> count per warning class

Actions (the manifest's mapped Conary version is the one wanted):

  skip    the binary trove at that version exists
  cook    the :source at that version exists but no such binary (the script
          was stopped between the commit and the cook; ``cvc newpkg`` would
          refuse an existing :source)
  resync  a :source exists at another version: check it out, replace the
          files, commit, then cook
  full    neither exists: newpkg, add, commit, cook

The Conary version holds the upstream version only, so a Fedora release bump
(glibc 2.44-2 -> 2.44-3) does not change it, nor does an epoch bump, and rpm
file names carry no epoch.  ``--files`` takes the output of
``conary rq --ls`` (the files of the latest :source of every package): the
top-level ``NAME-VERSION-RELEASE.ARCH.rpm`` names tell which rpm a :source
holds, and one that differs from the manifest's means resync.  A binary older
than its :source (the run stopped between the commit and the cook) means
cook.  Names of ``--source-built`` (source-built.txt) are built from source on
that version and are never resynced over the source build; a :source with no
rpm file is not compared either.  When the manifest's version of such a name
no longer matches the source build the action is ``hold``: commit-capsules.sh
stops and says to update the recipe and run the source stage.  (A source-built
name that has only its capsule on the label, as in --repo local, is planned
like any other.)

``--epochs`` takes the output of capsule_epochs.py (``name<TAB>version<TAB>
epoch`` of every ``:rpm`` on the label; the epoch of a header without one is
0).  The epoch of the binary at the wanted version that differs from the
manifest's means resync (plan) or a problem (verify); a name the file does
not list (a source-built trove has no ``:rpm``) is not compared, and a
binary older than its :source is still a cook.
"""
import collections
import re
import sys

import capsules
import manifest
import source_state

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


def parse_epochs(text):
    """name -> (conary version, epoch) of capsule_epochs.py output."""
    out = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 3 or not parts[2].isdigit():
            raise ValueError("cannot parse epochs line: %r" % line)
        # one :rpm leaf per name, or the check could compare the wrong one
        if parts[0] in out:
            raise ValueError("more than one epochs line for %s" % parts[0])
        out[parts[0]] = (parts[1], parts[2])
    return out


def epoch_differs(entry, version, epochs):
    """True when the label's :rpm at ``version`` has another epoch than the
    manifest entry; names the file does not list are never compared."""
    got = epochs.get(entry.name)
    return bool(got and got[0] == version and int(got[1]) != int(entry.epoch))


def decide(name, version, binaries, sources, stale_source=False,
           stale_binary=False):
    """stale_source: the :source holds another rpm than the wanted one;
    stale_binary: the binary at version was cooked from an older :source."""
    src = sources.get(name, ())
    if stale_source and src:
        return "resync"
    if version in binaries.get(name, ()):
        return "cook" if stale_binary else "skip"
    if version in src:
        return "cook"
    if src:
        return "resync"
    return "full"


RPM_FILE_RE = re.compile(r"^(?P<name>[^/\s]+)-(?P<ver>[^-/\s]+)-(?P<rel>[^-/\s]+)"
                         r"\.(?P<arch>[A-Za-z0-9_]+)\.rpm$")


def parse_rpm_files(text):
    """name -> {rpm file names}: the top-level rpm files of ``rq --ls``."""
    found = collections.defaultdict(set)
    for line in text.splitlines():
        m = RPM_FILE_RE.match(line.strip()) if not line.startswith("/") else None
        if m:
            found[m.group("name")].add(line.strip())
    return dict(found)


def _natural(text):
    return [(0, int(t)) if t.isdigit() else (1, t)
            for t in re.findall(r"\d+|[A-Za-z]+", text)]


def glibc_pin_problem(entries, files_text):
    """None when glibc-devel of the manifest is the newest glibc rpm of the
    runtime label (``rq --ls glibc``); else a message.

    The label keeps the rpm of every release in the glibc source, so the
    newest version-release is the runtime glibc."""
    devel = {e.name: e for e in entries}.get("glibc-devel")
    if devel is None:
        return "no glibc-devel in the manifest"
    rpms = parse_rpm_files(files_text).get("glibc")
    if not rpms:
        return "no glibc rpm on the runtime label"
    newest = None
    for fn in rpms:
        m = RPM_FILE_RE.match(fn)
        key = (_natural(m.group("ver")), _natural(m.group("rel")))
        if newest is None or key > newest[0]:
            newest = (key, m.group("ver"), m.group("rel"))
    if (devel.version, devel.release) != newest[1:]:
        return ("glibc-devel is %s-%s, the runtime glibc is %s-%s"
                % (devel.version, devel.release, newest[1], newest[2]))
    return None


def source_counts(text, label):
    """(name, kind) -> source count of the newest version: the 2 of 1.0-2-1."""
    counts = {}
    for line in text.splitlines():
        m = LINE_RE.match(line) if line.strip() else None
        if not m or m.group("label") != label or ":" in m.group("name").replace(
                ":source", ""):
            continue
        parts = m.group("ver").split("-")
        kind = "source" if m.group("name").endswith(":source") else "binary"
        name = m.group("name").replace(":source", "")
        key = (name, kind, parts[0])
        counts[key] = max(counts.get(key, 0), int(parts[1]))
    return counts


def plan(entries, rq_text, label, files_text=None, source_built=(),
         epochs_text=None):
    binaries, sources = parse_rq(rq_text, label)
    counts = source_counts(rq_text, label)
    present = parse_rpm_files(files_text) if files_text else {}
    epochs = parse_epochs(epochs_text) if epochs_text else {}
    out = []
    for e in entries:
        version = capsules.conary_version(e.version)
        if e.name in source_built and sources.get(e.name):
            if version in binaries.get(e.name, ()):
                out.append((e.name, version, "skip"))
                continue
            if files_text is None or e.name not in present:
                # the label holds a source build (its :source has no rpm):
                # a new upstream version is the recipe's to follow, never a
                # capsule committed over it
                out.append((e.name, version, "hold"))
                continue
        stale_source = (e.name in present
                        and manifest.filename(e) not in present[e.name])
        bsrc = counts.get((e.name, "binary", version), 0)
        ssrc = counts.get((e.name, "source", version), 0)
        stale_binary = bool(ssrc and bsrc < ssrc)
        # an epoch-only change: same version and file name, other epoch;
        # cook (a binary older than its :source) keeps priority
        if not stale_binary and epoch_differs(e, version, epochs):
            stale_source = True
        out.append((e.name, version,
                    decide(e.name, version, binaries, sources, stale_source,
                           stale_binary)))
    return out


def verify(entries, rq_text, label, extra=(), epochs_text=None):
    """(number of capsule names found, problems) against the manifest.

    ``extra`` names troves that are on the label but are not capsules (conary,
    later the group); they are neither counted nor reported unless the
    manifest also lists them.
    """
    binaries, _ = parse_rq(rq_text, label)
    epochs = parse_epochs(epochs_text) if epochs_text else {}
    want_names = {e.name for e in entries}
    binaries = {n: v for n, v in binaries.items()
                if n in want_names or n not in extra}
    want = {e.name: capsules.conary_version(e.version) for e in entries}
    by_name = {e.name: e for e in entries}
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
        elif epoch_differs(by_name[name], want[name], epochs):
            problems.append("epoch: %s has %s, manifest says %s"
                            % (name, epochs[name][1], by_name[name].epoch))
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
    if argv[:1] == ["glibc-pin"] and len(argv) == 2:
        problem = glibc_pin_problem(manifest.read_manifest(argv[1]),
                                    sys.stdin.read())
        if problem:
            sys.stderr.write("%s\n" % problem)
        return 1 if problem else 0
    if len(argv) < 3 or argv[0] not in ("plan", "verify"):
        sys.stderr.write(__doc__)
        return 2
    files_text, source_built, epochs_text = None, (), None
    rest = argv[3:]
    if "--epochs" in rest:
        i = rest.index("--epochs")
        if i + 1 >= len(rest):
            sys.stderr.write(__doc__)
            return 2
        with open(rest[i + 1]) as fh:
            epochs_text = fh.read()
        rest = rest[:i] + rest[i + 2:]
    if argv[0] == "plan":
        if len(rest) % 2 or any(o not in ("--files", "--source-built")
                                for o in rest[::2]):
            sys.stderr.write(__doc__)
            return 2
        for opt, path in zip(rest[::2], rest[1::2]):
            with open(path) as fh:
                if opt == "--files":
                    files_text = fh.read()
                else:
                    source_built = frozenset(
                        source_state.read_names(fh.read()))
    entries = manifest.read_manifest(argv[1])
    text = sys.stdin.read()
    if argv[0] == "plan":
        for name, version, action in plan(entries, text, argv[2], files_text,
                                          source_built, epochs_text):
            print("%s\t%s\t%s" % (name, version, action))
        return 0
    count, problems = verify(entries, text, argv[2],
                           NON_CAPSULE.union(rest), epochs_text=epochs_text)
    print("capsule troves on %s: %d, manifest lines: %d"
          % (argv[2], count, len(entries)))
    for p in problems:
        sys.stderr.write("%s\n" % p)
    return 1 if problems or count != len(entries) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
