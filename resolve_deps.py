#!/usr/bin/env python3
"""Who provides these dependencies on the bootstrap label?

  resolve_deps.py LABEL < deps       deps: one dependency per line, e.g.
                                     ``soname: ELF64/libz.so.1(SysV aarch64)``
  -> one line per dependency: ``dep<TAB>trove[ trove...]`` (names only, empty
     when nothing on the label provides it)

One repository round trip for all dependencies, the same query as
``conary rq --what-provides DEP`` (cmds/queryrep.py) without one Python start
per dependency.  Needs conary on PYTHONPATH and a conaryrc (HOME) that maps
the label's host; lib/repo.sh sets both.
"""
import sys

from conary import conarycfg, conaryclient
from conary.deps import deps
from conary.versions import Label


def resolve(cfg, label, dep_lines):
    """dep line -> sorted provider names (one resolveDependencies call)."""
    repos = conaryclient.ConaryClient(cfg).getRepos()
    out = {}
    parsed = [(line, deps.parseDep(line)) for line in dep_lines]
    sols = repos.resolveDependencies(
        Label(label), [dep_set for _, dep_set in parsed])
    for line, dep_set in parsed:
        names = set()
        for group in sols.get(dep_set, []):
            names.update(trove[0] for trove in group)
        out[line] = sorted(names)
    return out


def main(argv):
    if len(argv) != 1:
        sys.stderr.write(__doc__)
        return 2
    cfg = conarycfg.ConaryConfiguration(True)
    lines = [x.strip() for x in sys.stdin if x.strip()]
    for line, names in resolve(cfg, argv[0], lines).items():
        print("%s\t%s" % (line, " ".join(names)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
