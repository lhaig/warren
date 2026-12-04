#!/usr/bin/env python3
"""Pick a package pair for the dependency proof (dep-proof.sh).

  depproof.py pick RPMDIR   prints "A<TAB>B": A is a noarch rpm that requires,
  besides rpmlib(...) and its own provides, exactly one other package of the
  set (B), and neither A nor B has an install-time scriptlet or trigger (an
  empty root has no /bin/sh to run one).  Ties break by name, so the choice is
  stable.
"""
import sys

import rpm

import closure

SCRIPT_TAGS = [getattr(rpm, "RPMTAG_" + t) for t in (
    "PREIN", "POSTIN", "PREUN", "POSTUN", "PRETRANS", "POSTTRANS",
    "PREUNTRANS", "POSTUNTRANS", "TRIGGERSCRIPTS", "FILETRIGGERSCRIPTS",
    "TRANSFILETRIGGERSCRIPTS") if hasattr(rpm, "RPMTAG_" + t)]


def scriptless(rpmdir):
    import os
    ts = closure.make_ts()
    out = set()
    for fn in os.listdir(rpmdir):
        if fn.endswith(".rpm"):
            h = closure.read_header(ts, os.path.join(rpmdir, fn))
            if not any(h[t] for t in SCRIPT_TAGS):
                out.add(h[rpm.RPMTAG_NAME])
    return out


def pick(packages, clean):
    idx = closure.Index(packages)
    found = []
    for i, a in enumerate(packages):
        if a.arch != "noarch" or a.name not in clean:
            continue
        needed = set()
        for n, f, v in a.requires:
            if n.startswith("rpmlib("):
                continue
            if n.startswith("("):            # rich dependency: too subtle
                needed = None
                break
            needed |= idx.dep_providers(n, f, v) - {i}
        if needed is None or len(needed) != 1:
            continue
        b = packages[next(iter(needed))]
        if b.name in clean and b.name != a.name:
            found.append((a.name, b.name))
    return sorted(found)


def main(argv):
    if len(argv) != 2 or argv[0] != "pick":
        sys.stderr.write(__doc__)
        return 2
    pairs = pick(closure.load_packages(argv[1]), scriptless(argv[1]))
    if not pairs:
        sys.stderr.write("depproof: no suitable pair\n")
        return 1
    print("%s\t%s" % pairs[0])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
