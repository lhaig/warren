#!/usr/bin/env python3
"""Offline dependency-closure checker for a directory of RPMs (stdlib + rpm).

Model
-----
A package is its name, epoch/version/release/arch, its provides and requires
as (name, flags, evr) triples (exactly what ``rpm -qp --provides/--requires``
print, Requires(pre/post/...) included), and the file list from the header.

Rules (each one mirrors what rpm 6.1 does when it installs the set):

* A package satisfies its own requires (its own provides are in the index).
* Versioned matching is rpm's own range-overlap test,
  ``rpm.ds(req).Compare(rpm.ds(provide))``. That gives rpm's epoch handling,
  "an omitted release matches any release" and "an unversioned provide
  satisfies any version range". Nothing here re-implements vercmp.
* File requirements (``/usr/bin/foo``) match a path in some package's file
  list or a path-shaped provide (bash provides ``/bin/sh``). Symlinks are not
  resolved, because rpm does not resolve them either.
* ``rpmlib(...)`` requirements are satisfied by rpm itself, never by a
  package. The feature list comes from ``rpm --showrc`` of the installed rpm
  (the container's rpm 6.1, the one that installs the set in task 4.8);
  ``rpm.ds.Rpmlib()`` segfaults on rpm 6.1 and is not used.
* Requirements flagged RPMSENSE_MISSINGOK are not mandatory and are skipped.
* Rich (boolean) dependencies are parsed by a small recursive-descent parser:
  ``and``, ``or``, ``if``, ``if ... else``, ``unless``, ``unless ... else``,
  ``with``, ``without``, nesting, operands with version operators.
    - ``(A if B)``      is  not B, or A
    - ``(A if B else C)``     B ? A : C
    - ``(A unless B)``  is  B, or A
    - ``(A unless B else C)`` B ? C : A
    - ``with`` / ``without`` are evaluated per providing package:
      ``A with B`` needs one package satisfying both, ``A without B`` one
      package satisfying A but not B.
* Weak dependencies (Recommends, Suggests, ...) are never required.

``rpm_check`` is the oracle: rpm's own ``ts.check()`` over the same headers.
CLI: ``closure.py check|roots|weakdeps|subtrees ...`` (see ``--help``).
"""
import argparse
import collections
import functools
import os
import re
import shutil
import subprocess
import sys
import tempfile

import rpm

CMP_MASK = rpm.RPMSENSE_LESS | rpm.RPMSENSE_GREATER | rpm.RPMSENSE_EQUAL
MISSINGOK = rpm.RPMSENSE_MISSINGOK
OPS = [("<=", rpm.RPMSENSE_LESS | rpm.RPMSENSE_EQUAL),
       (">=", rpm.RPMSENSE_GREATER | rpm.RPMSENSE_EQUAL),
       ("==", rpm.RPMSENSE_EQUAL),
       ("<", rpm.RPMSENSE_LESS), (">", rpm.RPMSENSE_GREATER),
       ("=", rpm.RPMSENSE_EQUAL)]
FLAG_TEXT = {f: o for o, f in OPS if o != "=="}
ALLOWED_ARCH = {"aarch64", "noarch"}
FORBIDDEN = ("dnf", "dnf5", "libdnf5", "python3-libdnf5", "dnf-data")
ROOT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._+-]*$")
WEAK_TAGS = (("recommends", rpm.RPMTAG_RECOMMENDNAME, rpm.RPMTAG_RECOMMENDFLAGS,
              rpm.RPMTAG_RECOMMENDVERSION),
             ("suggests", rpm.RPMTAG_SUGGESTNAME, rpm.RPMTAG_SUGGESTFLAGS,
              rpm.RPMTAG_SUGGESTVERSION))


class ParseError(ValueError):
    pass


def parse_dep(text):
    """'name', 'name >= evr' -> (name, flags, evr). Rich deps stay whole."""
    text = text.strip()
    if text.startswith("("):
        return (text, 0, "")
    parts = text.split()
    if len(parts) == 1:
        return (parts[0], 0, "")
    if len(parts) == 3 and parts[1] in dict(OPS):
        return (parts[0], dict(OPS)[parts[1]], parts[2])
    raise ValueError("bad dependency: %r" % text)


def format_dep(name, flags, evr):
    cmp = flags & CMP_MASK
    if cmp and evr:
        return "%s %s %s" % (name, FLAG_TEXT[cmp], evr)
    return name


def _evr(epoch, version, release):
    return "%s%s-%s" % ("%d:" % epoch if epoch else "", version, release)


class Package:
    def __init__(self, name, epoch, version, release, arch, provides, requires,
                 files=(), weak=(), size=0, conflicts=()):
        self.name, self.epoch, self.version = name, epoch, version
        self.release, self.arch = release, arch
        self.provides = list(provides)
        self.requires = list(requires)
        self.files = set(files)
        self.weak = list(weak)          # (kind, name, flags, evr)
        self.conflicts = list(conflicts)
        self.size = size

    @classmethod
    def make(cls, name, version="1.0", release="1", epoch=0, arch="aarch64",
             provides=(), requires=(), files=(), weak=(), size=0, conflicts=()):
        """Synthetic record. Like rpmbuild, adds the 'name = evr' self-provide."""
        def dep(d):
            return d if isinstance(d, tuple) else parse_dep(d)

        def weakdep(w):
            return (w[0],) + (w[1:] if len(w) == 4 else parse_dep(w[1]))
        provs = [(name, rpm.RPMSENSE_EQUAL, _evr(epoch, version, release))]
        provs += [dep(p) for p in provides]
        return cls(name, epoch, version, release, arch, provs,
                   [dep(r) for r in requires], files,
                   [weakdep(w) for w in weak], size,
                   [dep(c) for c in conflicts])

    @property
    def nevra(self):
        return "%s-%d:%s-%s.%s" % (self.name, self.epoch, self.version,
                                    self.release, self.arch)


Unsatisfied = collections.namedtuple("Unsatisfied", "package requirement")
Subtree = collections.namedtuple(
    "Subtree", "root count size exclusive_count exclusive_size")


# ---- rpm access ------------------------------------------------------------

def read_header(ts, path):
    fd = os.open(path, os.O_RDONLY)
    try:
        return ts.hdrFromFdno(fd)
    finally:
        os.close(fd)


def make_ts(root="/"):
    ts = rpm.TransactionSet(root)
    # Fedora packages are signed with keys that are not imported here.
    ts.setVSFlags(rpm._RPMVSF_NOSIGNATURES | rpm._RPMVSF_NODIGESTS)
    return ts


def _triples(hdr, names, flags, versions):
    return list(zip(hdr[names] or [], hdr[flags] or [], hdr[versions] or []))


def load_packages(rpmdir):
    ts = make_ts()
    pkgs = []
    for fn in sorted(os.listdir(rpmdir)):
        if not fn.endswith(".rpm"):
            continue
        path = os.path.join(rpmdir, fn)
        h = read_header(ts, path)
        weak = [(kind,) + t for kind, n, f, v in WEAK_TAGS
                for t in _triples(h, n, f, v)]
        pkgs.append(Package(
            h[rpm.RPMTAG_NAME], h[rpm.RPMTAG_EPOCH] or 0,
            h[rpm.RPMTAG_VERSION], h[rpm.RPMTAG_RELEASE], h[rpm.RPMTAG_ARCH],
            _triples(h, rpm.RPMTAG_PROVIDENAME, rpm.RPMTAG_PROVIDEFLAGS,
                     rpm.RPMTAG_PROVIDEVERSION),
            _triples(h, rpm.RPMTAG_REQUIRENAME, rpm.RPMTAG_REQUIREFLAGS,
                     rpm.RPMTAG_REQUIREVERSION),
            h[rpm.RPMTAG_FILENAMES] or [], weak, os.path.getsize(path),
            _triples(h, rpm.RPMTAG_CONFLICTNAME, rpm.RPMTAG_CONFLICTFLAGS,
                     rpm.RPMTAG_CONFLICTVERSION)))
    return pkgs


@functools.lru_cache(maxsize=1)
def rpmlib_features():
    """{'rpmlib(X)': 'ver'} from `rpm --showrc` (rpm.ds.Rpmlib() segfaults)."""
    out = subprocess.run(["rpm", "--showrc"], check=True, capture_output=True,
                         text=True).stdout
    feats = dict(re.findall(r"^\s*(rpmlib\([^)]*\))\s*=\s*(\S+)\s*$", out,
                            re.M))
    if not feats:
        raise RuntimeError("no rpmlib() features found in rpm --showrc")
    return feats


@functools.lru_cache(maxsize=None)
def _ds(name, flags, evr, tag):
    return rpm.ds((name, flags & CMP_MASK, evr), tag)


def _overlaps(req, prov):
    """rpm's own range-overlap semantics for a requirement vs a provide."""
    if not (req[1] & CMP_MASK):
        return True
    r = _ds(req[0], req[1], req[2], rpm.RPMTAG_REQUIRENAME)
    p = _ds(prov[0], prov[1], prov[2], rpm.RPMTAG_PROVIDENAME)
    return bool(r.Compare(p))


# ---- rich dependency parser ------------------------------------------------

class _Parser:
    WORD_OPS = ("and", "or", "if", "unless", "with", "without")

    def __init__(self, text):
        self.s, self.i = text, 0

    def err(self, msg):
        raise ParseError("%s at %d in %r" % (msg, self.i, self.s))

    def ws(self):
        while self.i < len(self.s) and self.s[self.i].isspace():
            self.i += 1

    def peek(self):
        self.ws()
        return self.s[self.i] if self.i < len(self.s) else ""

    def token(self):
        """A run up to whitespace or an unbalanced ')' (names hold parens)."""
        self.ws()
        start, depth = self.i, 0
        while self.i < len(self.s) and not self.s[self.i].isspace():
            c = self.s[self.i]
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    break
                depth -= 1
            self.i += 1
        return self.s[start:self.i]

    def parse(self):
        if self.peek() != "(":
            self.err("rich dependency must start with '('")
        self.i += 1
        node = self.group()
        if self.peek():
            self.err("trailing text")
        return node

    def operand(self):
        c = self.peek()
        if c == "(":
            self.i += 1
            return self.group()
        if c in (")", ""):
            self.err("operand expected")
        name = self.token()
        save = self.i
        word = self.token()
        if word in dict(OPS):
            evr = self.token()
            if not evr:
                self.err("version expected")
            return ("dep", name, dict(OPS)[word], evr)
        self.i = save
        return ("dep", name, 0, "")

    def group(self):
        first = self.operand()
        node, seen = first, None
        while self.peek() != ")":
            if not self.peek():
                self.err("unterminated group")
            word = self.token()
            if word not in self.WORD_OPS:
                self.err("unknown operator %r" % word)
            if word in ("if", "unless"):
                cond = self.operand()
                other = None
                save = self.i
                if self.token() == "else":
                    other = self.operand()
                else:
                    self.i = save
                if self.peek() != ")":
                    self.err("')' expected after %s" % word)
                self.i += 1
                return (word, node, cond, other)
            if word in ("and", "or"):
                if seen not in (None, word):
                    self.err("mixed and/or needs parentheses")
                seen = word
            node = (word, node, self.operand())
        self.i += 1
        return node


def parse_rich(text):
    return _Parser(text).parse()


# ---- evaluation ------------------------------------------------------------

class Index:
    def __init__(self, packages, rpmlib=None):
        self.packages = list(packages)
        self.rpmlib = rpmlib_features() if rpmlib is None else rpmlib
        self.provides = collections.defaultdict(list)
        self.files = collections.defaultdict(set)
        for i, p in enumerate(self.packages):
            for n, f, v in p.provides:
                self.provides[n].append((i, (n, f, v)))
            for path in p.files:
                self.files[path].add(i)

    def dep_providers(self, name, flags, evr):
        """Indexes of packages satisfying one plain dependency; -1 = rpm."""
        if name.startswith("rpmlib("):
            ver = self.rpmlib.get(name)
            if ver is not None and _overlaps(
                    (name, flags, evr), (name, rpm.RPMSENSE_EQUAL, ver)):
                return {-1}
            return set()
        found = {i for i, prov in self.provides.get(name, ())
                 if _overlaps((name, flags, evr), prov)}
        if name.startswith("/"):
            found |= self.files.get(name, set())
        return found

    def providers(self, node):
        kind = node[0]
        if kind == "dep":
            return self.dep_providers(*node[1:])
        if kind == "with":
            return self.providers(node[1]) & self.providers(node[2])
        if kind == "without":
            return self.providers(node[1]) - self.providers(node[2])
        raise ParseError("with/without operands must be dependencies")

    def evaluate(self, node):
        kind = node[0]
        if kind in ("dep", "with", "without"):
            return bool(self.providers(node))
        if kind == "and":
            return self.evaluate(node[1]) and self.evaluate(node[2])
        if kind == "or":
            return self.evaluate(node[1]) or self.evaluate(node[2])
        a, cond, other = node[1:]
        other_ok = True if other is None else None
        if kind == "if":
            if self.evaluate(cond):
                return self.evaluate(a)
            return other_ok if other is None else self.evaluate(other)
        # unless
        if self.evaluate(cond):
            return other_ok if other is None else self.evaluate(other)
        return self.evaluate(a)

    def satisfied(self, name, flags, evr):
        if name.startswith("("):
            try:
                return self.evaluate(parse_rich(name))
            except ParseError:
                return False
        return bool(self.dep_providers(name, flags, evr))


def check(packages, rpmlib=None):
    """Unsatisfied mandatory requirements of every package, in set order."""
    idx = Index(packages, rpmlib)
    out = []
    for p in idx.packages:
        for name, flags, evr in p.requires:
            if flags & MISSINGOK:
                continue
            if not idx.satisfied(name, flags, evr):
                out.append(Unsatisfied(p.nevra, format_dep(name, flags, evr)))
    return out


def conflicts(packages):
    """Declared Conflicts that another package in the set triggers.

    rpm's ts.check() reports these as problems too, so a closure that is
    complete but holds conflicting packages (coreutils and coreutils-single)
    would still abort at install. Rich (boolean) Conflicts are not evaluated.
    """
    idx = Index(packages, {})
    out = []
    for i, p in enumerate(idx.packages):
        for name, flags, evr in p.conflicts:
            if name.startswith("("):
                continue
            hit = idx.dep_providers(name, flags, evr) - {i, -1}
            for j in sorted(hit):
                out.append(Unsatisfied("%s" % p.nevra, "conflicts with %s (%s)"
                                       % (idx.packages[j].nevra,
                                          format_dep(name, flags, evr))))
    return out


def format_unsatisfied(items):
    return ["%s: %s" % (u.package, u.requirement) for u in items]


def rpm_check(rpmdir):
    """Oracle: rpm's own ts.check() over every header; list of problems."""
    scratch = tempfile.mkdtemp(prefix="closure-oracle-")
    try:
        # rpm looks up file owners while checking; give it a minimal root.
        os.makedirs(os.path.join(scratch, "etc"))
        for fn, line in (("passwd", "root:x:0:0:root:/root:/bin/sh\n"),
                         ("group", "root:x:0:\n")):
            with open(os.path.join(scratch, "etc", fn), "w") as fh:
                fh.write(line)
        ts = make_ts(scratch)
        for fn in sorted(os.listdir(rpmdir)):
            if fn.endswith(".rpm"):
                path = os.path.join(rpmdir, fn)
                ts.addInstall(read_header(ts, path), path, "i")
        problems = []
        for (n, v, r), (reqn, reqv), flags, _sug, _sense in ts.check() or []:
            problems.append("%s-%s-%s: %s" % (
                n, v, r, format_dep(reqn, flags, reqv or "")))
        return problems
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# ---- set-level assertions --------------------------------------------------

def forbidden(packages):
    return sorted({p.name for p in packages if p.name in FORBIDDEN})


def set_problems(packages):
    """One rpm per name (4.4 makes one recipe per name) and a native arch."""
    msgs = []
    byname = collections.defaultdict(list)
    for p in packages:
        byname[p.name].append(p)
        if p.arch not in ALLOWED_ARCH:
            msgs.append("unexpected arch %s: %s" % (p.arch, p.nevra))
    for name, group in sorted(byname.items()):
        if len(group) > 1:
            msgs.append("duplicate name %s: %s" % (
                name, ", ".join(p.nevra for p in group)))
    return msgs


def missing_roots(packages, roots):
    """Roots that neither name a package nor are provided by one."""
    idx = Index(packages, {})
    return [r for r in roots if not idx.dep_providers(r, 0, "")]


def parse_roots(lines):
    """Validated root names from roots.txt lines ('#' starts a comment)."""
    roots = []
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if not ROOT_RE.match(line):
            raise ValueError("invalid root name: %r" % line)
        if line in FORBIDDEN:
            raise ValueError("dnf must not be a root: %r" % line)
        roots.append(line)
    if len(set(roots)) != len(roots):
        raise ValueError("duplicate roots")
    return roots


# ---- reports ---------------------------------------------------------------

def weak_report(packages, names):
    """(package, kind, dependency, present-in-set) for the named packages."""
    idx = Index(packages, {})
    rows = []
    for p in packages:
        if p.name in names:
            for kind, n, f, v in p.weak:
                rows.append((p.nevra, kind, format_dep(n, f, v),
                             idx.satisfied(n, f, v)))
    return sorted(rows)


def _leaves(node):
    if node[0] == "dep":
        yield node[1:]
    else:
        for child in node[1:]:
            if child:
                yield from _leaves(child)


def subtrees(packages, roots):
    """Per root: packages reachable through requires (an over-approximation
    when several packages provide one capability) and the part reachable from
    that root alone."""
    idx = Index(packages, {})
    edges = []
    for i, p in enumerate(idx.packages):
        out = set()
        for name, flags, evr in p.requires:
            if flags & MISSINGOK or name.startswith("rpmlib("):
                continue
            try:
                deps = (_leaves(parse_rich(name)) if name.startswith("(")
                        else [(name, flags, evr)])
                for d in deps:
                    out |= idx.dep_providers(*d)
            except ParseError:
                pass
        edges.append(out - {i, -1})
    reach = {}
    for r in roots:
        seen = set(idx.dep_providers(r, 0, ""))
        todo = list(seen)
        while todo:
            for j in edges[todo.pop()]:
                if j not in seen:
                    seen.add(j)
                    todo.append(j)
        reach[r] = seen
    rows = []
    for r in roots:
        others = set().union(*(s for k, s in reach.items() if k != r))
        mine = reach[r] - others
        rows.append(Subtree(
            r, len(reach[r]), sum(idx.packages[i].size for i in reach[r]),
            len(mine), sum(idx.packages[i].size for i in mine)))
    return rows


# ---- CLI -------------------------------------------------------------------

def cmd_check(args):
    pkgs = load_packages(args.rpmdir)
    problems = set_problems(pkgs)
    problems += ["forbidden package in set: %s" % n for n in forbidden(pkgs)]
    if args.roots:
        with open(args.roots) as fh:
            roots = parse_roots(fh)
        problems += ["root not present in set: %s" % r
                     for r in missing_roots(pkgs, roots)]
    mine = format_unsatisfied(check(pkgs))
    problems += ["unsatisfied: " + m for m in mine]
    clash = format_unsatisfied(conflicts(pkgs))
    problems += ["conflict: " + m for m in clash]
    mine += clash
    if args.oracle:
        theirs = rpm_check(args.rpmdir)
        problems += ["rpm ts.check(): " + t for t in theirs]
        if bool(theirs) != bool(mine):
            problems.append("oracle disagreement: closure.py found %d, rpm "
                            "found %d" % (len(mine), len(theirs)))
    for line in problems:
        print(line)
    print("closure: %d rpms, %d problems%s" % (
        len(pkgs), len(problems), ", rpm ts.check() oracle agrees"
        if args.oracle and not problems else ""))
    return 1 if problems else 0


def cmd_roots(args):
    with open(args.rootsfile) as fh:
        print("\n".join(parse_roots(fh)))
    return 0


def cmd_weakdeps(args):
    pkgs = load_packages(args.rpmdir)
    rows = weak_report(pkgs, set(args.names))
    for pkg, kind, dep, present in rows:
        if args.all or not present:
            print("%s %s %s: %s" % (pkg, kind, dep, "PRESENT in set"
                                    if present else "absent from the set"))
    absent = sum(1 for r in rows if not r[3])
    print("weak deps of %s: %d listed, %d absent from the set (the rest are "
          "present because something in the set requires them)"
          % (", ".join(args.names), len(rows), absent))
    return 0


def cmd_subtrees(args):
    pkgs = load_packages(args.rpmdir)
    with open(args.rootsfile) as fh:
        roots = parse_roots(fh)
    rows = sorted(subtrees(pkgs, roots), key=lambda r: -r.exclusive_size)
    print("%-28s %6s %9s %10s %9s" % ("root", "reach", "MB", "excl.count",
                                      "excl.MB"))
    for r in rows:
        print("%-28s %6d %9.1f %10d %9.1f" % (
            r.root, r.count, r.size / 1e6, r.exclusive_count,
            r.exclusive_size / 1e6))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="closure check of a directory of rpms")
    c.add_argument("rpmdir")
    c.add_argument("--roots", help="roots.txt: assert every root is present")
    c.add_argument("--oracle", action="store_true",
                   help="also run rpm's own ts.check() and compare")
    c.set_defaults(func=cmd_check)
    c = sub.add_parser("roots", help="print validated root names")
    c.add_argument("rootsfile")
    c.set_defaults(func=cmd_roots)
    c = sub.add_parser("weakdeps", help="Recommends/Suggests of named rpms")
    c.add_argument("rpmdir")
    c.add_argument("names", nargs="+")
    c.add_argument("--all", action="store_true",
                   help="also list weak deps that are present in the set")
    c.set_defaults(func=cmd_weakdeps)
    c = sub.add_parser("subtrees", help="size of the tree each root pulls in")
    c.add_argument("rpmdir")
    c.add_argument("rootsfile")
    c.set_defaults(func=cmd_subtrees)
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except ValueError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
