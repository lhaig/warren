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
  source_state.py stage-config STAGE               -> LIST TAB build label TAB install label path
  source_state.py stage-list STAGE FILE            -> NAME TAB label, one per package
  source_state.py refuse-test-label SERVICES NAME LABEL
                                                   -> exit 1 when NAME is marked
                                                      test in services.txt and
                                                      LABEL is not 1-test
  source_state.py dir-decision RECIPEDIR CHECKOUT  -> unchanged | commit, comparing
                                                      every file
  source_state.py refuse-capsules NAME TROVES [CAPSULE-LS] -> exit 1 on an :rpm component
                                                      or a capsule file
  source_state.py refuse-capsule-recipe RECIPE     -> exit 1 on a capsule recipe class
  source_state.py refuse-owner-deps NAME DEPS      -> exit 1 when a component in the
                                                      output of `showcs --deps
                                                      --all-troves` requires
                                                      userinfo: or groupinfo:, or
                                                      the output cannot be read
  source_state.py buildreq-labels FILE             -> N TAB label of the chroot's troves
  source_state.py installing-blocks FILE           -> the installing N of M: blocks only
  source_state.py refuse-toolchain-capsules FILE [--allow NAME]
                                [--require-label LABEL]...
                                                   -> exit 1 when the trove list (of a
                                                      root or of installing blocks)
                                                      holds a toolchain capsule; NAME's
                                                      fc45 runtime capsule is accepted.
                                                      With --require-label every
                                                      toolchain trove must be of one
                                                      of those labels
  source_state.py toolchain-troves FILE            -> name=label/version of each
                                                      toolchain build in the same
                                                      list, once
  source_state.py has-binary NAME BINARY-RQ        -> yes|no: a binary of NAME that is
                                                      not a capsule is listed
  source_state.py compare-files CAPSULE-LS SOURCE-LS -> missing:/extra: lines and
                                                      counts; exit 1 if a capsule
                                                      file is missing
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


def _lines(text):
    """The lines of a list file without comments and blank lines."""
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            yield line


def read_names(text):
    """Names of a source-built.txt: one per line, '#' starts a comment."""
    names = []
    for line in _lines(text):
        if not NAME_RE.match(line):
            raise ValueError("bad name in the source-built list: %r" % line)
        names.append(line)
    return names


TOOLS_LABEL = "localhost@warren:tools"
FC45 = "localhost@bootstrap:fc45"
FC45_DEVEL = "localhost@bootstrap:fc45-devel"
STAGE1 = "localhost@warren:1-stage1"
ONE = "localhost@warren:1"
ONE_DEVEL = "localhost@warren:1-devel"
ONE_TEST = "localhost@warren:1-test"
SERVICE_STAGES = ("test", "release")
# stage -> (list file, build label, label of a package declared devel, install
# label path).  Stage 2 has fc45-devel last (make, patch and tar are only
# there); what keeps its toolchain capsules out of a stage-2 root is the check
# of the root (check_toolchain_troves).  Its own labels, :1 and :1-devel, are
# not searched: a stage-2 package is built from the stage-1 troves only, so no
# root holds two builds of a library (docs/build-notes.md).
# The stages of services.txt use the stage-2 toolchain, and release does not
# search 1-test: a released package is not built with test packages.
STAGES = {
    "1": ("toolchain-stage1.txt", STAGE1, None,
          [TOOLS_LABEL, STAGE1, FC45, FC45_DEVEL]),
    "2": ("toolchain-stage2.txt", ONE, ONE_DEVEL,
          [TOOLS_LABEL, STAGE1, FC45, FC45_DEVEL]),
    "test": ("services.txt", ONE_TEST, None,
             [TOOLS_LABEL, ONE_TEST, ONE, ONE_DEVEL, FC45, FC45_DEVEL]),
    "release": ("services.txt", ONE, None,
                [TOOLS_LABEL, ONE, ONE_DEVEL, FC45, FC45_DEVEL]),
}


def stage_config(stage):
    """(list file, build label, install label path) of a stage."""
    if stage not in STAGES:
        raise ValueError("STAGE must be 1, 2, test or release, not %r"
                         % (stage,))
    lst, label, _, ilp = STAGES[stage]
    return lst, label, " ".join(ilp)


def _list_entries(text, stage, kinds):
    """[(name, kind)] of a stage list: ``NAME [KIND]`` per line, '#' starts a
    comment; KIND is one of ``kinds``, the first the default."""
    out = []
    for line in _lines(text):
        parts = line.split()
        name = parts[0]
        kind = parts[1] if len(parts) == 2 else kinds[0]
        if len(parts) > 2 or not NAME_RE.match(name):
            raise ValueError("bad line in the stage %s list: %r" % (stage, line))
        if kind not in kinds:
            raise ValueError("%s: %r is not allowed in the stage %s list"
                             % (name, kind, stage))
        if any(n == name for n, _ in out):
            raise ValueError("%s is listed twice in the stage %s list"
                             % (name, stage))
        out.append((name, kind))
    return out


def read_stage_list(text, stage):
    """[(name, label)] of the packages a stage builds from its list.

    toolchain-stageN.txt: ``NAME [runtime|devel]``; runtime (the default) is
    the stage's build label, devel (stage 2 only) the build-only label.
    services.txt: ``NAME [release|test]``; STAGE=test builds all of them,
    STAGE=release leaves out the test packages.  A name warren-test-* must be
    a test package, so that a forgotten mark is an error."""
    stage_config(stage)
    _, label, devel, _ = STAGES[stage]
    if stage in SERVICE_STAGES:
        kinds = ("release", "test")
    else:
        kinds = ("runtime", "devel") if devel else ("runtime",)
    out = []
    for name, kind in _list_entries(text, stage, kinds):
        if stage == "release" and kind == "test":
            continue
        where = devel if kind == "devel" else label
        if name.startswith("warren-test-") and where != ONE_TEST:
            raise ValueError("%s is a test package: mark it test in "
                             "services.txt and list it nowhere else" % name)
        out.append((name, where))
    return out


def refuse_test_label(services_text, name, label):
    """Raise ValueError when NAME is marked test in services.txt and LABEL is
    not the test label.  It reads the list itself, apart from
    read_stage_list's filter: a test package never reaches another label."""
    marked = (name, "test") in _list_entries(services_text, "test",
                                             ("release", "test"))
    if marked and label != ONE_TEST:
        raise ValueError("%s is a test package (services.txt): it goes to %s "
                         "only, not %s" % (name, ONE_TEST, label))


def directory_files(path, skip=()):
    """{name: bytes} of the files of a directory, those commit-source.sh adds:
    no dot file."""
    out = {}
    for entry in os.scandir(path):
        if (entry.is_file() and not entry.name.startswith(".")
                and entry.name not in skip):
            with open(entry.path, "rb") as fh:
                out[entry.name] = fh.read()
    return out


def dir_decision(recipe_dir, checkout_dir):
    """'unchanged' when the checkout holds the files of the recipe directory,
    no more, each with the same bytes.  CONARY is Conary's state file."""
    same = (directory_files(recipe_dir)
            == directory_files(checkout_dir, skip=("CONARY",)))
    return "unchanged" if same else "commit"


def refuse_capsules(name, troves_text, capsule_ls_text=""):
    """Raise ValueError when the troves of NAME (``--troves`` output) hold an
    :rpm component or the capsule listing names a file: no capsule goes onto
    a Warren label.  An empty trove list is an error too (it proves
    nothing)."""
    troves = parse_troves(troves_text)
    if not troves:
        raise ValueError("%s: the trove list is empty; cannot check for a "
                         "capsule" % name)
    for n, ver, comps in troves:
        # a component listed at top level parses as a package named NAME:rpm
        if "rpm" in comps or n.endswith(":rpm"):
            raise ValueError("%s=%s has an :rpm component: a capsule is not "
                             "allowed on a Warren label" % (n, ver))
    if capsule_ls_text.strip():
        raise ValueError("%s is a capsule (capsule files: %s)" % (
            name, capsule_ls_text.split()[0]))


def recipe_is_capsule(text):
    """True when a class of the recipe derives from a *CapsuleRecipe."""
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                bname = getattr(base, "id", None) or getattr(base, "attr", "")
                if bname.endswith("CapsuleRecipe"):
                    return True
    return False


# `conary showcs CCS --deps --all-troves`: a header per trove, then its
# Provides: and Requires: sections, each closed by a blank line
DEPS_TROVE_RE = re.compile(r"^ *(?P<name>[A-Za-z0-9_][A-Za-z0-9._+-]*"
                           r"(?::[A-Za-z0-9._+-]+)?)=[^\s\[]+(?:\[.*\])?\Z")
DEP_RE = re.compile(r"^ +(?P<cls>[A-Za-z][A-Za-z0-9-]*): \S.*\Z")


def owner_deps(text):
    """[(trove, ["userinfo: NAME", "groupinfo: NAME", ...])] of the troves
    whose Requires: section names a user or group, also one that the same
    build provides.  Anything but a complete listing with at least one
    component is a ValueError: an output that cannot be read proves nothing."""
    troves = []     # [name, Requires: seen, its user and group lines]
    section = None  # "Provides" or "Requires" while one is open
    entries = []
    for line in text.splitlines():
        word = line.strip()
        header = DEPS_TROVE_RE.match(line)
        if section:
            if not word:
                if not entries:
                    raise ValueError("%s: empty %s: section"
                                     % (troves[-1][0], section))
                troves[-1][1] |= section == "Requires"
                section = None
                continue
            dep = DEP_RE.match(line)
            if "None" in entries or not (dep or (word == "None"
                                                 and not entries)):
                raise ValueError("cannot parse the dependency line %r" % line)
            entries.append(word)
            if (section == "Requires" and dep
                    and dep.group("cls") in ("userinfo", "groupinfo")):
                troves[-1][2].append(word)
        elif header:
            troves.append([header.group("name"), False, []])
        elif troves and not troves[-1][1] and word in ("Provides:",
                                                       "Requires:"):
            section, entries = word[:-1], []
        elif word:
            raise ValueError("cannot parse the dependency line %r" % line)
    if not any(":" in name for name, _, _ in troves):
        raise ValueError("the dependency listing names no component")
    # a listing that is cut off leaves its last trove without a closed one
    for name, complete, _ in troves:
        if not complete:
            raise ValueError("%s has no Requires: section" % name)
    return [(name, found) for name, _, found in troves if found]


def refuse_owner_deps(name, text):
    """Raise ValueError when a component of NAME's build requires userinfo: or
    groupinfo: (see owner_deps)."""
    found = owner_deps(text)
    if found:
        raise ValueError(
            "%s: %s.  No package may require a user or group: package the file "
            "as root:root and let tmpfiles.d set the owner, a d line for a "
            "directory, a z line for a packaged file" % (name, "; ".join(
                "%s requires %s" % (trove, ", ".join(deps))
                for trove, deps in found)))


BLOCK_RE = re.compile(r"\binstalling(?: \d+ of \d+)?:\s*$")
REQ_RE = re.compile(r"^\s+(?:Erase\s+)?[A-Za-z0-9_.+:-]+="
                    r"(?P<label>[^/\s=]+)/")


def installing_lines(text):
    """[(line, is_header)] of the ``installing N of M:`` blocks of
    ``rmake query JOB --info --troves --logs``: each header and the indented
    lines below it, nothing else of the log."""
    out = []
    in_block = False
    for raw in text.splitlines():
        if BLOCK_RE.search(raw):
            in_block = True
            out.append((raw, True))
        elif in_block and raw.strip() and raw[0].isspace():
            out.append((raw, False))
        else:
            in_block = False
    return out


def buildreq_labels(text):
    """{label: count} of the troves in the ``installing N of M:`` blocks of
    ``rmake query JOB --info --troves --logs`` (an Erase line is no build
    requirement)."""
    counts = {}
    for raw, header in installing_lines(text):
        m = None if header else REQ_RE.match(raw)
        if m and not raw.lstrip().startswith("Erase"):
            counts[m.group("label")] = counts.get(m.group("label"), 0) + 1
    return counts


# the toolchain names that must come from source (docs/build-roots.md, "Deny
# set for the stage-2 check"), after removing the component
TOOLCHAIN_RE = re.compile(
    r"^(binutils|cpp|gcc|gcc-c\+\+|glibc|libasan|libatomic|libgcc|libgomp|"
    r"libmpc|libstdc\+\+|libubsan|libxcrypt|gmp|mpfr|kernel-headers)(-.*)?\Z")
# name[:component]=[/]label/version, as conary query and the installing blocks
# print a trove
LISTED_RE = re.compile(r"^(?P<name>[A-Za-z0-9_.+-]+)(?P<comp>(?::[a-z-]+)*)="
                       r"/?(?P<label>[^/\s=\[]+@[^/\s=\[]+)/")


def check_toolchain_troves(text, allow=(), require=()):
    """[(name, label)] of the troves listed in TEXT.  ValueError when a
    toolchain name comes from a localhost@bootstrap: label (a Fedora capsule;
    of a name in ALLOW the runtime capsule on fc45, package and :rpm, is
    accepted),
    when no toolchain trove of localhost@warren:1-stage1 is listed or no trove
    at all (a check that sees nothing proves nothing), or when a trove line
    cannot be read.  An Erase line is no installed trove.  With REQUIRE (a
    build by one stage's toolchain) a toolchain name from any label not in it
    is refused too, and one of those labels takes the place of 1-stage1."""
    troves, bad, other = [], set(), set()
    for raw in text.splitlines():
        words = raw.split()
        if not words or "=" not in words[0]:
            continue
        m = LISTED_RE.match(raw.strip())
        if not m:
            raise ValueError("cannot parse the trove line %r" % raw)
        name, comp, label = m.group("name", "comp", "label")
        troves.append((name, label))
        allowed = (name in allow and comp in ("", ":rpm") and label == FC45)
        if (not allowed and TOOLCHAIN_RE.match(name)
                and label.startswith("localhost@bootstrap:")):
            bad.add("%s=%s" % (name, label))
        elif (require and not allowed and TOOLCHAIN_RE.match(name)
                and label not in require):
            other.add("%s%s=%s" % (name, comp, label))
    if not troves:
        raise ValueError("no trove is listed; cannot check for a capsule")
    if bad:
        raise ValueError("toolchain capsules: %s" % ", ".join(sorted(bad)))
    if other:
        raise ValueError("toolchain troves of another label: %s"
                         % ", ".join(sorted(other)))
    wanted = tuple(require) or (STAGE1,)
    if not any(label in wanted and TOOLCHAIN_RE.match(name)
               for name, label in troves):
        raise ValueError("no toolchain trove of %s is listed"
                         % " or ".join(wanted))
    return troves


def toolchain_troves(text):
    """Sorted "name=label/version" of the toolchain names of a trove list, each
    build once however many components it has: two lines of one name are two
    builds of it."""
    found = set()
    for raw in text.splitlines():
        m = LISTED_RE.match(raw.strip())
        if m and TOOLCHAIN_RE.match(m.group("name")):
            version = raw.strip()[m.end():].split("[")[0].split()[0]
            found.add("%s=%s/%s" % (m.group("name", "label") + (version,)))
    if not found:
        raise ValueError("no toolchain trove is listed")
    return sorted(found)


def has_binary(text, name):
    """True when ``rq --troves --all-versions`` output lists a binary NAME
    that is not a capsule."""
    return any(n == name and "rpm" not in comps
               for n, _, comps in parse_troves(text))


def ls_files(text):
    """The set of file paths of ``conary rq --ls`` output.  The listing has
    directories as bare paths too: a path with an entry below it is a
    directory and is dropped (an empty directory stays, as a path)."""
    paths = {l.strip().rstrip("/") for l in text.splitlines() if l.strip()}
    dirs = {p.rsplit("/", 1)[0] for p in paths if "/" in p}
    return paths - dirs


def compare_files(capsule_text, source_text):
    """([missing], [extra]): the files of the capsule's listing that the
    source build lacks, and the files the source build adds."""
    cap, src = ls_files(capsule_text), ls_files(source_text)
    return sorted(cap - src), sorted(src - cap)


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
    if cmd == "stage-config" and len(argv) == 2:
        print("\t".join(stage_config(argv[1])))
        return 0
    if cmd == "stage-list" and len(argv) == 3:
        stage_config(argv[1])
        text = _read(argv[2]) if os.path.exists(argv[2]) else ""
        for name, label in read_stage_list(text, argv[1]):
            print("%s\t%s" % (name, label))
        return 0
    if cmd == "refuse-test-label" and len(argv) == 4:
        text = _read(argv[1]) if os.path.exists(argv[1]) else ""
        refuse_test_label(text, argv[2], argv[3])
        return 0
    if cmd == "dir-decision" and len(argv) == 3:
        print(dir_decision(argv[1], argv[2]))
        return 0
    if cmd == "refuse-capsules" and len(argv) in (3, 4):
        refuse_capsules(argv[1], _read(argv[2]),
                        _read(argv[3]) if len(argv) == 4 else "")
        return 0
    if cmd == "refuse-capsule-recipe" and len(argv) == 2:
        if recipe_is_capsule(_read(argv[1])):
            raise ValueError("%s is a capsule recipe: no capsule goes onto a "
                             "Warren label" % argv[1])
        return 0
    if cmd == "refuse-owner-deps" and len(argv) == 3:
        refuse_owner_deps(argv[1], _read(argv[2]))
        return 0
    if cmd == "buildreq-labels" and len(argv) == 2:
        for label, n in sorted(buildreq_labels(_read(argv[1])).items()):
            print("%d\t%s" % (n, label))
        return 0
    if cmd == "installing-blocks" and len(argv) == 2:
        for raw, _ in installing_lines(_read(argv[1])):
            print(raw)
        return 0
    if cmd == "toolchain-troves" and len(argv) == 2:
        for line in toolchain_troves(_read(argv[1])):
            print(line)
        return 0
    if cmd == "has-binary" and len(argv) == 3:
        print("yes" if has_binary(_read(argv[2]), argv[1]) else "no")
        return 0
    if cmd == "refuse-toolchain-capsules" and len(argv) >= 2 \
            and len(argv) % 2 == 0:
        opts = {"--allow": [], "--require-label": []}
        for flag, value in zip(argv[2::2], argv[3::2]):
            if flag not in opts:
                sys.stderr.write(__doc__)
                return 2
            opts[flag].append(value)
        troves = check_toolchain_troves(_read(argv[1]), allow=opts["--allow"],
                                        require=opts["--require-label"])
        print("no toolchain capsule among %d troves" % len(troves))
        return 0
    if cmd == "compare-files" and len(argv) == 3:
        cap, src = _read(argv[1]), _read(argv[2])
        if not ls_files(cap):
            raise ValueError("the capsule listing is empty; nothing to compare")
        missing, extra = compare_files(cap, src)
        for p in missing:
            print("missing: %s" % p)
        for p in extra:
            print("extra: %s" % p)
        print("capsule files %d, source files %d, missing %d, extra %d" % (
            len(ls_files(cap)), len(ls_files(src)), len(missing), len(extra)))
        return 1 if missing else 0
    if cmd == "mode" and len(argv) == 2:
        print(mode_decision(argv[1]))
        return 0
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
