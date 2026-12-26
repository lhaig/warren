#!/usr/bin/env python3
"""Generator, version digest and checks for commit-group.sh (group-bootstrap).

  group_state.py [--source NAME=FULLVERSION]... render MANIFEST CONARY_VERSION [LABEL]  -> the recipe, stdout
  group_state.py [--source ...] version MANIFEST CONARY_VERSION [LABEL]
                                                         -> the group version
  group_state.py upstream MANIFEST NAME                  -> the version the capsule
                                                            has on the label
  group_state.py conary LABEL [HEAD_VERSION] < rq        -> conary's version
                                                            on the label
  group_state.py plan VERSION LABEL < rq                 -> skip | cook |
                                                            resync | full
  group_state.py [--source ...] verify MANIFEST CONARY_VERSION < rq-troves
                                                         -> member count; exit
                                                            1 on a mismatch

--source pins a source-built member (source_state.py, source-built.txt) to its
full version, ``UPSTREAM-SOURCE-BUILD``.  A source build has the upstream
version of the Fedora capsule it replaces, so the upstream version alone would
neither change the group's digest nor tell the two apart in ``verify``.

The group has one ``r.add(name, 'LABEL/VERSION')`` per manifest line (the
upstream version the capsule has on the label, not the full version: a resync
bumps the source count and the add still matches) and one for conary.  The
members are sorted by name, so the output is the same for the same inputs
whatever the hash seed.

The group version is ``fc45_<12 hex digits>`` of a SHA-256 over the recipe
text (version placeholder), so the members, the settings, the path-conflict
exceptions, the label and the generator's own output are all covered.  The same
content gives the same version; any change gives a new one, which is what makes
commit-group.sh recook.
"""
import hashlib
import re
import sys

import capsule_state
import source_state
import capsules
import manifest
from repository import FC45

DEFAULT_LABEL = FC45
GROUP_NAME = "group-bootstrap"
CLASS_NAME = "GroupBootstrap"

# Class attributes of the GroupRecipe.  GroupRecipe is an image group, which
# turns autoResolve on; an autoResolve group skips the dependency-closure
# check and quietly adds providers from the label.  autoResolve False with
# depCheck True makes the cook check the closure of exactly these troves and
# fail on an unresolved dependency.  checkPathConflicts stays on.
SETTINGS = {
    "autoResolve": False,
    "depCheck": True,
    "checkPathConflicts": True,
    "checkOnlyByDefaultDeps": True,
}

# Path regexps passed to r.PathConflicts(exceptions=...), each with its reason.
# Empty: the cook found no conflict that needed one (see docs/build-notes.md).
PATH_CONFLICT_EXCEPTIONS = {}

FULL_RE = source_state.FULL_RE
LABEL_RE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:[A-Za-z0-9._-]+\Z")
# a trove line of ``conary rq NAME=LABEL --troves``: no label in the version
TROVE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<name>[^=\s:][^=\s:]*)=(?P<ver>[^/\s=]+)\Z")


def check_label(label):
    if not isinstance(label, str) or not LABEL_RE.match(label):
        raise ValueError("%r is not a Conary label" % (label,))
    return label


def members(entries, conary_version, sources=None):
    """Sorted (name, version) of every manifest entry plus conary.  The
    version is the mapped upstream version, or for a name in ``sources``
    (name -> full version) that source build's full version."""
    out = {}
    for e in entries:
        name, version = capsules.check_entry(e)
        if name == "conary":
            raise ValueError("the manifest lists conary; the group adds it")
        out[name] = version
    for name, full in sorted((sources or {}).items()):
        if name not in out:
            raise ValueError("source-built %s is not in the manifest" % name)
        m = FULL_RE.match(full)
        if not m or m.group("up") != out[name]:
            raise ValueError("source-built %s: %r is not %s-COUNT-BUILD"
                             % (name, full, out[name]))
        out[name] = full
    out["conary"] = capsules.conary_version(conary_version)
    return sorted(out.items())


def group_version(entries, conary_version, label=DEFAULT_LABEL, sources=None):
    """``fc45_<12 hex>``: a digest of the recipe text with a placeholder
    version, so any change to the recipe (members, settings, exceptions,
    label, generator) changes the version."""
    body = _render(entries, conary_version, label, "@VERSION@", sources)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    return "%s_%s" % (label.rsplit(":", 1)[1], digest)


def render_recipe(entries, conary_version, label=DEFAULT_LABEL, sources=None):
    """The GroupRecipe text; values enter only through repr()."""
    return _render(entries, conary_version, label,
                   group_version(entries, conary_version, label, sources),
                   sources)


def _render(entries, conary_version, label, version, sources=None):
    check_label(label)
    lines = [
        "# Generated by warren group_state.py; do not edit.",
        "# One add per capsule in the manifest, plus conary, each pinned to",
        "# its upstream version on the label.",
        "",
        "",
        "class %s(GroupRecipe):" % CLASS_NAME,
        "    name = %r" % GROUP_NAME,
        "    version = %r" % version,
        "",
        "    # GroupRecipe is an image group, whose autoResolve default skips",
        "    # the dependency-closure check; the group checks it instead.",
    ]
    lines += ["    %s = %r" % kv for kv in SETTINGS.items()]
    lines += ["", "    # a group builds nothing; the default build requirements (bash,",
              "    # coreutils, python, ...) are not in the repository",
              "    clearBuildReqs()", "", "    def setup(r):",
              "        r.setSearchPath(%r)" % label]
    for name, ver in members(entries, conary_version, sources):
        lines.append("        r.add(%r, %r)" % (name, "%s/%s" % (label, ver)))
    if PATH_CONFLICT_EXCEPTIONS:
        lines.append("        # shared paths allowed by design, with the reason")
        for pattern, reason in sorted(PATH_CONFLICT_EXCEPTIONS.items()):
            lines.append("        # %s: %s" % (pattern, reason.replace("\n", " ")))
        lines.append("        r.PathConflicts(exceptions=%r)"
                     % sorted(PATH_CONFLICT_EXCEPTIONS))
    return "\n".join(lines) + "\n"


def label_conary_versions(rq_text, label):
    """Upstream versions of the conary binary troves on the label."""
    binaries, _ = capsule_state.parse_rq(rq_text, label)
    return sorted(set(binaries.get("conary", ())))


def pick_conary_version(versions, head_version):
    """The conary version to pin: the only one, or the HEAD one if cooked."""
    if not versions:
        raise ValueError("no conary trove on the label: run commit-conary.sh "
                         "first")
    if len(versions) == 1:
        return versions[0]
    if head_version in versions:
        return head_version
    raise ValueError("more than one conary on the label (%s) and none is the "
                     "checkout's (%s)" % (", ".join(versions), head_version))


def plan(version, rq_text, label):
    """skip | cook | resync | full, with capsule_state's semantics."""
    binaries, sources = capsule_state.parse_rq(rq_text, label)
    return capsule_state.decide(GROUP_NAME, version, binaries, sources)


def parse_members(troves_text):
    """name -> [upstream versions] of the members; see parse_members_full."""
    return {n: [v.split("-")[0] for v in vs]
            for n, vs in parse_members_full(troves_text).items()}


def parse_members_full(troves_text):
    """name -> [full versions] of the members listed under the group.

    Input is ``conary rq GROUP=LABEL --troves``: the group trove at column 0
    and one two-space indented ``name=version-source-build`` line per member,
    for example::

        group-bootstrap=fc45_8698539b2743-1-1
          aaa-one=1.0-1-1

    Components are not listed by --troves and are rejected here.
    """
    out = {}
    header = None
    for raw in troves_text.splitlines():
        if not raw.strip():
            continue
        m = TROVE_RE.match(raw)
        if not m:
            raise ValueError("cannot parse rq --troves line: %r" % raw)
        parts = m.group("ver").split("-")
        if len(parts) != 3:
            raise ValueError("cannot parse rq --troves version: %r" % raw)
        if not m.group("indent"):
            if header is not None or m.group("name") != GROUP_NAME:
                raise ValueError("unexpected top-level trove: %r" % raw)
            header = m.group("name")
            continue
        if header is None:
            raise ValueError("member before the group line: %r" % raw)
        out.setdefault(m.group("name"), []).append(m.group("ver"))
    if header is None:
        raise ValueError("no %s line in the rq --troves output" % GROUP_NAME)
    return out


def verify(entries, conary_version, troves_text, sources=None):
    """(number of member names found, problems) against the manifest + conary.
    A source-built member must be the source build's full version.
    """
    found = parse_members_full(troves_text)
    want = dict(members(entries, conary_version, sources))
    found = {n: vs if n in (sources or {}) else [v.split("-")[0] for v in vs]
             for n, vs in found.items()}
    problems = []
    for name in sorted(want):
        if name not in found:
            problems.append("missing: %s" % name)
    for name in sorted(found):
        if name not in want:
            problems.append("extra: %s" % name)
            continue
        if len(found[name]) > 1:
            problems.append("duplicate: %s %s" % (name, found[name]))
        if want[name] not in found[name]:
            problems.append("version: %s has %s, wanted %s"
                            % (name, found[name], want[name]))
    return len(found), problems


def main(argv):
    try:
        return _main(argv)
    except ValueError as exc:
        sys.stderr.write("group_state: %s\n" % exc)
        return 1


def _sources(argv):
    """(sources, rest): the leading ``--source NAME=FULLVERSION`` pairs."""
    sources = {}
    while len(argv) >= 2 and argv[0] == "--source":
        name, eq, full = argv[1].partition("=")
        if not eq:
            raise ValueError("--source wants NAME=FULLVERSION, got %r" % argv[1])
        sources[name] = full
        argv = argv[2:]
    return sources, argv


def _main(argv):
    sources, argv = _sources(argv)
    cmd = argv[0] if argv else ""
    if cmd in ("render", "version") and len(argv) in (3, 4):
        entries = manifest.read_manifest(argv[1])
        label = argv[3] if len(argv) == 4 else DEFAULT_LABEL
        if cmd == "render":
            sys.stdout.write(render_recipe(entries, argv[2], label, sources))
        else:
            print(group_version(entries, argv[2], label, sources))
        return 0
    if cmd == "conary" and len(argv) in (2, 3):
        versions = label_conary_versions(sys.stdin.read(), argv[1])
        print(pick_conary_version(versions, argv[2] if len(argv) == 3
                                  else None))
        return 0
    if cmd == "upstream" and len(argv) == 3:
        entries = manifest.read_manifest(argv[1])
        want = dict(members(entries, "0"))
        if argv[2] not in want or argv[2] == "conary":
            raise ValueError("%s is not in the manifest" % argv[2])
        print(want[argv[2]])
        return 0
    if cmd == "plan" and len(argv) == 3:
        print(plan(argv[1], sys.stdin.read(), argv[2]))
        return 0
    if cmd == "verify" and len(argv) == 3:
        entries = manifest.read_manifest(argv[1])
        count, problems = verify(entries, argv[2], sys.stdin.read(), sources)
        print("%s members: %d (%d capsules + conary)"
              % (GROUP_NAME, count, len(entries)))
        for p in problems:
            sys.stderr.write("%s\n" % p)
        return 1 if problems or count != len(entries) + 1 else 0
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
