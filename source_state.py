#!/usr/bin/env python3
"""Decisions of build-source.sh and the lookup of source-built packages.

A source-built package has the name and the upstream version of a Fedora
capsule on the same label; only its source count differs (capsule
``2.3.3-1-1``, source build ``2.3.3-2-1``).  A capsule has a ``:rpm``
component, a source build has not.  Input is the output of
``conary rq NAME --troves --all-versions`` (binaries, components indented) or
``conary rq NAME:source --all-versions`` (sources), with or without
``--labels``.

  source_state.py build-decision NAME SOURCE-RQ BINARY-RQ -> skip|build, TAB, why
  source_state.py version NAME UPSTREAM BINARY-RQ  -> full version of the source
                                                      build, or nothing
  source_state.py names FILE                       -> the names of source-built.txt
  source_state.py recipe-decision RECIPE CHECKOUT  -> unchanged | commit
  source_state.py query-status RC STDERR-FILE      -> ok|notfound|error
  source_state.py require-build MODE NAME FULL     -> exit 1 in hosted mode if FULL is empty
  source_state.py mode REPO_MODE                   -> run | skip
"""
import ast
import os
import re
import sys

NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._+-]*\Z")
TROVE_RE = re.compile(r"^(?P<indent>\s*)(?P<name>[^=\s]+)="
                      r"(?:[^/\s=]+/)?(?P<ver>[^/\s=]+)\Z")
# the full version of a binary trove: UPSTREAM-SOURCECOUNT-BUILDCOUNT (also
# used by group_state.py)
FULL_RE = re.compile(r"^(?P<up>[A-Za-z0-9._+~^]+)-(?P<src>\d+)-(?P<bld>\d+)\Z")


def read_names(text):
    """Names of a source-built.txt: one per line, '#' starts a comment."""
    names = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if not NAME_RE.match(line):
            raise ValueError("bad name in the source-built list: %r" % line)
        names.append(line)
    return names


def parse_troves(text):
    """[(name, version, {components})] of ``rq --troves`` output."""
    out = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        m = TROVE_RE.match(raw)
        if not m:
            raise ValueError("cannot parse rq line: %r" % raw)
        if not m.group("indent"):
            out.append((m.group("name"), m.group("ver"), set()))
            continue
        if not out:
            raise ValueError("component before a package: %r" % raw)
        name, _, comp = m.group("name").partition(":")
        if name != out[-1][0] or not comp:
            raise ValueError("unexpected component line: %r" % raw)
        out[-1][2].add(comp)
    return out


def _key(version):
    m = FULL_RE.match(version)
    if not m:
        raise ValueError("cannot parse the version %r" % version)
    return m.group("up"), int(m.group("src")), int(m.group("bld"))


def source_build(text, name, upstream):
    """Full version of the highest non-capsule binary NAME at UPSTREAM, or
    None.  A capsule is told by its :rpm component."""
    best = None
    for n, ver, comps in parse_troves(text):
        if n != name or "rpm" in comps:
            continue
        key = _key(ver)
        if key[0] == upstream and (best is None or key[1:] > best[0]):
            best = (key[1:], ver)
    return best[1] if best else None


def _vercmp_key(version):
    """Sort key of an upstream version: digit runs compare as numbers (2.3.10
    after 2.3.9), the rest as text; the parts are tagged so mixed runs
    compare."""
    return [(1, int(p), "") if p.isdigit() else (0, 0, p)
            for p in re.findall(r"\d+|[^\d]+", version)]


def latest_source(text, name):
    """The newest ``upstream-count`` of NAME:source in rq output (highest
    upstream version, then source count), or None."""
    best = None
    for raw in text.splitlines():
        if not raw.strip():
            continue
        m = TROVE_RE.match(raw)
        if not m:
            raise ValueError("cannot parse rq line: %r" % raw)
        if m.group("name") != name + ":source":
            continue
        up, _, cnt = m.group("ver").rpartition("-")
        if not up or not cnt.isdigit():
            raise ValueError("cannot parse the source version %r" % raw)
        key = (_vercmp_key(up), int(cnt))
        if best is None or key > best[0]:
            best = (key, m.group("ver"))
    return best[1] if best else None


def build_decision(source_text, binary_text, name):
    """('skip'|'build', why): skip when a non-capsule binary was built from
    the latest source (same upstream version and source count)."""
    src = latest_source(source_text, name)
    if src is None:
        raise ValueError("no %s:source on the label" % name)
    upstream, _, count = src.rpartition("-")
    for n, ver, comps in parse_troves(binary_text):
        if n != name or "rpm" in comps:
            continue
        up, srccount, _ = _key(ver)
        if up == upstream and srccount == int(count):
            return "skip", "%s=%s already built from %s (%s)" % (
                name, upstream, src, ver)
    return "build", "%s=%s: no binary built from %s" % (name, upstream, src)


def recipe_decision(recipe_text, checkout_text):
    """'unchanged' when the checked-out recipe is the tracked one."""
    return "unchanged" if recipe_text == checkout_text else "commit"


def recipe_version(text):
    """The ``version = '...'`` class attribute of a recipe."""
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ClassDef):
            for n in node.body:
                if (isinstance(n, ast.Assign) and len(n.targets) == 1
                        and isinstance(n.targets[0], ast.Name)
                        and n.targets[0].id == "version"):
                    return ast.literal_eval(n.value)
    raise ValueError("the recipe has no version attribute")


def mode_decision(mode):
    """'run' in hosted mode; 'skip' in local mode, where rMake is not proven
    and group-bootstrap keeps the capsule."""
    if mode == "hosted":
        return "run"
    if mode == "local":
        return "skip"
    raise ValueError("REPO_MODE must be local or hosted, not %r" % (mode,))


def query_status(rc, stderr_text):
    """'ok', 'notfound' (the repository answered: no such trove) or 'error'
    for a ``conary rq NAME`` that exited with RC."""
    if rc == 0:
        return "ok"
    if rc == 1 and "was not found on path" in stderr_text:
        return "notfound"
    return "error"


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def main(argv):
    try:
        return _main(argv)
    except (ValueError, OSError, SyntaxError) as exc:
        sys.stderr.write("source_state: %s\n" % exc)
        return 1


def _main(argv):
    cmd = argv[0] if argv else ""
    if cmd == "build-decision" and len(argv) == 4:
        action, why = build_decision(_read(argv[2]), _read(argv[3]), argv[1])
        print("%s\t%s" % (action, why))
        return 0
    if cmd == "version" and len(argv) == 4:
        v = source_build(_read(argv[3]), argv[1], argv[2])
        sys.stdout.write("%s\n" % v if v else "")
        return 0
    if cmd == "names" and len(argv) == 2:
        for n in read_names(_read(argv[1])):
            print(n)
        return 0
    if cmd == "recipe-decision" and len(argv) in (2, 3):
        other = _read(argv[2]) if len(argv) == 3 and os.path.exists(argv[2]) \
            else None
        print(recipe_decision(_read(argv[1]), other))
        return 0
    if cmd == "recipe-version" and len(argv) == 2:
        print(recipe_version(_read(argv[1])))
        return 0
    if cmd == "query-status" and len(argv) == 3:
        print(query_status(int(argv[1]), _read(argv[2])))
        return 0
    if cmd == "require-build" and len(argv) == 4:
        if argv[1] == "hosted" and not argv[3]:
            sys.stderr.write("source_state: %s has no non-capsule build on "
                             "the label; run the source stage first\n"
                             % argv[2])
            return 1
        return 0
    if cmd == "mode" and len(argv) == 2:
        print(mode_decision(argv[1]))
        return 0
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
