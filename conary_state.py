#!/usr/bin/env python3
"""Decisions and checks for commit-conary.sh (conary as a source-built trove).

  conary_state.py version MAKEFILE COMMIT      -> the trove version
  conary_state.py render TEMPLATE VERSION      -> the recipe, on stdout
  conary_state.py plan VERSION LABEL [NAME] < rq
                                               -> skip | cook | resync | full
                                                  (NAME defaults to conary)
  conary_state.py requires < rq-deps           -> the requirements, one a line
  conary_state.py dropped                      -> the dependencies the recipe drops
  conary_state.py report REQ.tsv DROPPED.tsv   -> dep -> provider; exit 1 if
                                                  any requirement is unresolved
  conary_state.py sitedir < rq-ls              -> conary's site-packages dir
  conary_state.py owns DIR < rq-ls             -> exit 0 if the listing has DIR

The version is ``<Makefile VERSION>_git<12 hex digits of the commit>``, for
example ``2.5.9_git0123abcd4567``.  It is derived from the checkout alone, so
the same commit always gives the same version, and a new commit a new one.
"""
import re
import sys

import capsule_state
import capsules

VERSION_LINE_RE = re.compile(r"^export VERSION = (\S+)\s*$", re.M)
HASH_RE = re.compile(r"[0-9a-f]{12}\Z")
DERIVED_RE = re.compile(r"^[^\s]+_git(?P<hash>[0-9a-f]{12})\Z")

# Troves on the label that are not capsules; capsule_state.verify accepts them.
NON_CAPSULE = capsule_state.NON_CAPSULE


def makefile_version(text):
    """The Makefile's ``export VERSION = X``."""
    m = VERSION_LINE_RE.search(text)
    if not m or "$" in m.group(1):
        raise ValueError("no literal 'export VERSION = ...' in the Makefile")
    return m.group(1)


def derive_version(makefile_text, commit):
    """``<VERSION>_git<commit>``; the commit is 12 lower-case hex digits."""
    if not HASH_RE.match(commit):
        raise ValueError("commit %r is not 12 lower-case hex digits"
                         % (commit,))
    return capsules.conary_version(
        "%s_git%s" % (makefile_version(makefile_text), commit))


def changeset(version):
    """The commit part of a derived version (the Makefile's CHANGESET)."""
    m = DERIVED_RE.match(version)
    if not m:
        raise ValueError("%r is not <version>_git<12 hex digits>" % (version,))
    return m.group("hash")


def render_recipe(template, version):
    """Replace @VERSION@ and @CHANGESET@ in the tracked recipe."""
    if "@VERSION@" not in template:
        raise ValueError("the recipe template has no @VERSION@ placeholder")
    return (template.replace("@VERSION@", version)
            .replace("@CHANGESET@", changeset(version)))


# Dependency classes the conary client ignores by default
# (conarycfg.ignoreDependencies), so nothing has to provide them.
IGNORED_CLASSES = ("abi", "rpmlib")

# Automatic requirements the recipe drops (r.Requires(exceptDeps=...)),
# with the reason; the check reports each with its provider on the label, if
# any.
DROPPED = {
    "file: /usr/bin/perl":
        "perlreqs.pl runs only when cooking perl packages; no perl in the set",
    "python: psycopg2":
        "server-only: the optional PostgreSQL repository driver",
    "python: webob":
        "server-only: the optional WSGI repository server",
}

DEP_RE = re.compile(r"^(?P<cls>[a-z]+): \S")
HEADER_RE = re.compile(r"^(?P<name>[^\s=:][^\s=]*)=\S+$")


def parse_deps(text):
    """(trove, "provides" | "requires", dependency) from ``rq --deps`` text.

    Indentation is ignored, so the output of ``rq NAME --components --deps``
    and of ``rq NAME:COMP --deps`` parse alike.
    """
    out = []
    trove = kind = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line == "None":
            continue
        if line in ("Provides:", "Requires:"):
            if trove is None:
                raise ValueError("%s outside any trove" % line)
            kind = line[:-1].lower()
        elif DEP_RE.match(line):
            if trove is None or kind is None:
                raise ValueError("dependency outside a Provides/Requires "
                                 "section: %r" % line)
            out.append((trove, kind, line))
        else:
            m = HEADER_RE.match(line)
            if not m:
                raise ValueError("cannot parse rq --deps line: %r" % line)
            trove, kind = m.group("name"), None
    return out


def requirements(text):
    """Sorted unique requirements, without the client-ignored classes."""
    return sorted({dep for _, kind, dep in parse_deps(text)
                   if kind == "requires"
                   and dep.split(":", 1)[0] not in IGNORED_CLASSES})


def read_providers(text):
    """dependency -> [provider names] from resolve_deps.py's output."""
    out = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        dep, _, names = line.partition("\t")
        out[dep] = sorted(names.split())
    return out


def verdict(providers):
    """([(dep, providers)] resolved, [dep] unresolved), both sorted."""
    resolved = [(d, p) for d, p in sorted(providers.items()) if p]
    return resolved, sorted(d for d, p in providers.items() if not p)


def report(providers, dropped):
    """(text, ok): ``dep -> provider`` per requirement, UNRESOLVED ones, and
    the dropped dependencies with their provider or reason."""
    resolved, unresolved = verdict(providers)
    lines = ["%s -> %s" % (d, " ".join(p)) for d, p in resolved]
    lines += ["UNRESOLVED %s" % d for d in unresolved]
    for dep, names in sorted(dropped.items()):
        if names:
            lines.append("dropped %s -> %s" % (dep, " ".join(names)))
        else:
            lines.append("dropped %s -> none (%s)" % (
                dep, DROPPED.get(dep, "no reason recorded")))
    lines.append("%d requirements, %d resolved, %d unresolved, %d dropped"
                 % (len(providers), len(resolved), len(unresolved),
                    len(dropped)))
    return "\n".join(lines) + "\n", not unresolved


def sitepackages_dir(ls_text):
    """The site-packages directory holding the conary package (``rq --ls``)."""
    dirs = {line.strip()[:-len("/conary/__init__.py")]
            for line in ls_text.splitlines()
            if line.strip().endswith("/site-packages/conary/__init__.py")}
    if len(dirs) != 1:
        raise ValueError("conary is in %d site-packages directories: %s"
                         % (len(dirs), sorted(dirs)))
    return dirs.pop()


def owns_dir(ls_text, path):
    """True if ``rq --ls`` of a capsule lists the directory ``path``."""
    return path in (line.strip() for line in ls_text.splitlines())


def plan(version, rq_text, label, name="conary"):
    """skip | cook | resync | full, with capsule_state's semantics."""
    binaries, sources = capsule_state.parse_rq(rq_text, label)
    return capsule_state.decide(name, version, binaries, sources)


def main(argv):
    if len(argv) == 3 and argv[0] == "version":
        with open(argv[1]) as fh:
            print(derive_version(fh.read(), argv[2]))
        return 0
    if len(argv) == 3 and argv[0] == "render":
        with open(argv[1]) as fh:
            sys.stdout.write(render_recipe(fh.read(), argv[2]))
        return 0
    if len(argv) in (3, 4) and argv[0] == "plan":
        print(plan(argv[1], sys.stdin.read(), argv[2], *argv[3:]))
        return 0
    if len(argv) == 1 and argv[0] == "requires":
        for dep in requirements(sys.stdin.read()):
            print(dep)
        return 0
    if len(argv) == 1 and argv[0] == "dropped":
        for dep in sorted(DROPPED):
            print(dep)
        return 0
    if len(argv) == 1 and argv[0] == "sitedir":
        print(sitepackages_dir(sys.stdin.read()))
        return 0
    if len(argv) == 2 and argv[0] == "owns":
        return 0 if owns_dir(sys.stdin.read(), argv[1]) else 1
    if len(argv) == 3 and argv[0] == "report":
        with open(argv[1]) as fh:
            required = read_providers(fh.read())
        with open(argv[2]) as fh:
            dropped = read_providers(fh.read())
        text, ok = report(required, dropped)
        sys.stdout.write(text)
        return 0 if ok else 1
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
