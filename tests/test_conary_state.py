"""conary_state: version derivation, recipe rendering, the stage plan."""
import re

import pytest

import capsule_state
import conary_state
import manifest

LABEL = "localhost@bootstrap:fc45"
SHA = "0" * 64
HASH = "0123abcd4567"
MAKEFILE = """\
all: subdirs

export TOPDIR = $(shell pwd)
export VERSION = 2.5.9
export CHANGESET = $(shell ./scripts/hg-version.sh)
"""


# ---- version derivation --------------------------------------------------

def test_makefile_version_is_read():
    assert conary_state.makefile_version(MAKEFILE) == "2.5.9"


@pytest.mark.parametrize("text", ["", "VERSION = 1\n",
                                  "export VERSION = $(shell x)\n",
                                  "export VERSION = $(VER)\n",
                                  "export VERSION =\n"])
def test_makefile_version_missing_or_unusable(text):
    with pytest.raises(ValueError):
        conary_state.makefile_version(text)


def test_derive_version_joins_makefile_version_and_short_hash():
    assert conary_state.derive_version(MAKEFILE, HASH) == "2.5.9_git" + HASH


@pytest.mark.parametrize("commit", [
    "0123abcd456",            # 11 characters
    "0123abcd45678",          # 13 characters
    "0123ABCD4567",           # upper case
    "0123abcd456g",           # not hex
    "",
    "0123abcd4567\n",
])
def test_derive_version_rejects_a_bad_hash(commit):
    with pytest.raises(ValueError):
        conary_state.derive_version(MAKEFILE, commit)


def test_derived_version_is_a_valid_conary_version():
    import capsules
    version = conary_state.derive_version(MAKEFILE, HASH)
    assert capsules.conary_version(version) == version
    assert "-" not in version


def test_derive_version_rejects_a_makefile_version_conary_refuses():
    with pytest.raises(ValueError):
        conary_state.derive_version("export VERSION = 2-5\n", HASH)


def test_changeset_is_the_hash_part():
    assert conary_state.changeset("2.5.9_git" + HASH) == HASH


@pytest.mark.parametrize("version", ["2.5.9", "2.5.9_gitXYZ", "_git" + HASH])
def test_changeset_rejects_other_versions(version):
    with pytest.raises(ValueError):
        conary_state.changeset(version)


# ---- recipe rendering ----------------------------------------------------

TEMPLATE = """\
class Conary(CPackageRecipe):
    name = 'conary'
    version = '@VERSION@'
    changeset = '@CHANGESET@'
"""


def test_render_replaces_both_placeholders_and_is_valid_python():
    out = conary_state.render_recipe(TEMPLATE, "2.5.9_git" + HASH)
    assert "@" not in out
    ns = {"CPackageRecipe": object}
    exec(compile(out, "conary.recipe", "exec"), ns)
    assert ns["Conary"].version == "2.5.9_git" + HASH
    assert ns["Conary"].changeset == HASH


def test_render_refuses_a_template_without_the_version_placeholder():
    with pytest.raises(ValueError):
        conary_state.render_recipe("version = '1'\n", "2.5.9_git" + HASH)


def test_tracked_recipe_has_only_placeholders():
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "recipes", "conary", "conary.recipe")
    with open(path) as fh:
        text = fh.read()
    assert "@VERSION@" in text
    assert not re.search(r"_git[0-9a-f]{12}", text)    # no commit committed
    out = conary_state.render_recipe(text, "2.5.9_git" + HASH)
    assert "@VERSION@" not in out and "@CHANGESET@" not in out
    compile(out, "conary.recipe", "exec")


def test_recipe_removes_rpm2cpio():
    """/usr/bin/rpm2cpio path-conflicts with the rpm capsule's own."""
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "recipes", "conary", "conary.recipe")
    with open(path) as fh:
        text = fh.read()
    assert "r.Remove('%(bindir)s/rpm2cpio')" in text
    # the removal comes after the install that creates the file
    assert text.index("r.MakeInstall") < text.index("rpm2cpio")


# ---- the plan --------------------------------------------------------------

V = "2.5.9_git" + HASH


def rq(*lines):
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("lines,action", [
    ([], "full"),
    (["conary:source=%s/%s-1" % (LABEL, V),
      "conary=%s/%s-1-1" % (LABEL, V)], "skip"),
    (["conary:source=%s/%s-1" % (LABEL, V)], "cook"),
    (["conary:source=%s/2.5.9_git111111111111-1" % LABEL,
      "conary=%s/2.5.9_git111111111111-1-1" % LABEL], "resync"),
    (["conary:source=%s/2.5.9_git111111111111-1" % LABEL], "resync"),
    (["bash:source=%s/5-1" % LABEL, "bash=%s/5-1-1" % LABEL], "full"),
])
def test_plan_decision(lines, action):
    assert conary_state.plan(V, rq(*lines), LABEL) == action


def test_plan_name_selects_the_trove():
    lines = rq("conary-policy:source=%s/1.4_git%s-1" % (LABEL, HASH),
               "conary=%s/%s-1-1" % (LABEL, V))
    v = "1.4_git" + HASH
    assert conary_state.plan(v, lines, LABEL, "conary-policy") == "cook"
    assert conary_state.plan(v, lines, LABEL) == "full"


# ---- verify accepts the known non-capsule troves ----------------------------

def E(name, version="1.0"):
    return manifest.Entry(name, "0", version, "1.fc45", "aarch64", SHA)


def test_verify_accepts_conary_as_a_non_capsule_trove():
    text = rq("a=%s/1.0-1-1" % LABEL, "conary=%s/%s-1-1" % (LABEL, V))
    count, problems = capsule_state.verify(
        [E("a")], text, LABEL, extra=conary_state.NON_CAPSULE)
    assert problems == []
    assert count == 1                   # capsules only, conary not counted


def test_verify_still_reports_an_unknown_extra():
    text = rq("a=%s/1.0-1-1" % LABEL, "conary=%s/%s-1-1" % (LABEL, V),
              "stray=%s/1-1-1" % LABEL)
    _, problems = capsule_state.verify(
        [E("a")], text, LABEL, extra=conary_state.NON_CAPSULE)
    assert problems == ["extra: stray"]


def test_verify_without_extras_reports_conary():
    text = rq("a=%s/1.0-1-1" % LABEL, "conary=%s/%s-1-1" % (LABEL, V))
    _, problems = capsule_state.verify([E("a")], text, LABEL)
    assert problems == ["extra: conary"]


def test_verify_extra_name_may_not_stand_in_for_a_manifest_capsule():
    # conary listed in the manifest keeps the capsule checks
    text = rq("conary=%s/9-1-1" % LABEL)
    _, problems = capsule_state.verify(
        [E("conary", "1.0")], text, LABEL, extra=conary_state.NON_CAPSULE)
    assert any(p.startswith("version: conary") for p in problems)


# ---- dependency parsing and the resolved/unresolved verdict -----------------

SOLIB = ("soname: ELF64/libc.so.6(GLIBC_2.17 GLIBC_2.33 GLIBC_2.34 "
         "GLIBC_2.38 SysV aarch64)")

DEPS = """\
conary=2.5.9_gite610af0b3d4e-1-1
  Provides:
    trove: conary

  Requires:
     None

  conary:python=2.5.9_gite610af0b3d4e-1-1
    Provides:
      trove: conary:python
      python: conary(3.15 lib64)

    Requires:
      abi: ELF64(SysV aarch64)
      rpmlib: CompressedFileNames
      file: /usr/bin/python3
      %s
      python: os
      trove: conary:data

  conary:runtime=2.5.9_gite610af0b3d4e-1-1
    Provides:
      file: /usr/bin/conary

    Requires:
      file: /usr/bin/python3
      python: conary(3.15 lib64)
""" % SOLIB


def test_parse_deps_gives_trove_kind_and_dependency():
    got = conary_state.parse_deps(DEPS)
    assert ("conary:python", "provides", "python: conary(3.15 lib64)") in got
    assert ("conary:python", "requires", SOLIB) in got
    assert ("conary:runtime", "provides", "file: /usr/bin/conary") in got
    assert not [g for g in got if g[0] == "conary" and g[1] == "requires"]


def test_parse_deps_ignores_none_and_blank_lines():
    got = conary_state.parse_deps(DEPS)
    assert all(": " in dep for _, _, dep in got)


def test_requirements_are_unique_sorted_and_skip_ignored_classes():
    reqs = conary_state.requirements(DEPS)
    assert reqs == sorted({
        "file: /usr/bin/python3", SOLIB, "python: os",
        "trove: conary:data", "python: conary(3.15 lib64)"})
    # the multi-flag soname line stays one dependency, flags intact
    assert SOLIB in reqs
    assert not [r for r in reqs if r.startswith(("abi:", "rpmlib:"))]


def test_parse_deps_rejects_a_dependency_outside_any_section():
    with pytest.raises(ValueError):
        conary_state.parse_deps("file: /usr/bin/x\n")


def test_parse_deps_rejects_a_dependency_line_before_provides_or_requires():
    with pytest.raises(ValueError):
        conary_state.parse_deps("a=1-1-1\n    file: /usr/bin/x\n")


TSV = "\n".join([
    "file: /usr/bin/python3\tpython3:rpm",
    SOLIB + "\tglibc:rpm",
    "python: os\tpython3-libs:rpm",
    "python: conary(3.15 lib64)\tconary:python conary:runtime",
]) + "\n"


def test_read_providers_splits_names_and_keeps_empty_ones():
    got = conary_state.read_providers(TSV + "python: nothing\t\n")
    assert got["python: os"] == ["python3-libs:rpm"]
    assert got["python: conary(3.15 lib64)"] == ["conary:python",
                                                 "conary:runtime"]
    assert got["python: nothing"] == []


def test_verdict_all_resolved():
    resolved, unresolved = conary_state.verdict(
        conary_state.read_providers(TSV))
    assert unresolved == []
    assert resolved[0] == ("file: /usr/bin/python3", ["python3:rpm"])
    assert len(resolved) == 4


def test_verdict_lists_unresolved_dependencies():
    got = conary_state.read_providers(
        TSV + "file: /usr/bin/perl\t\npython: webob\t\n")
    resolved, unresolved = conary_state.verdict(got)
    assert unresolved == ["file: /usr/bin/perl", "python: webob"]
    assert len(resolved) == 4


def test_report_marks_unresolved_and_exit_status():
    text, ok = conary_state.report(
        conary_state.read_providers(TSV + "file: /usr/bin/perl\t\n"), {})
    assert not ok
    assert "UNRESOLVED file: /usr/bin/perl" in text
    assert "file: /usr/bin/python3 -> python3:rpm" in text
    text, ok = conary_state.report(conary_state.read_providers(TSV), {})
    assert ok
    assert "UNRESOLVED" not in text
    assert "0 unresolved" in text


def test_report_lists_dropped_dependencies_with_provider_or_reason():
    dropped = {"python: webob": [], "python: os": ["python3-libs:rpm"]}
    text, ok = conary_state.report(conary_state.read_providers(TSV), dropped)
    assert ok                           # a dropped dependency is not a failure
    webob = [x for x in text.splitlines() if "python: webob" in x][0]
    assert "dropped" in webob and "server-only" in webob and "none" in webob
    other = [x for x in text.splitlines() if x.endswith("python3-libs:rpm")
             and x.startswith("dropped")]
    assert other


def _recipe_dep_excepts():
    """The dependency regexes of every r.Requires(exceptDeps=...) call."""
    import ast
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "recipes", "conary", "conary.recipe")
    with open(path) as fh:
        tree = ast.parse(fh.read())
    out = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "Requires"):
            continue
        for kw in node.keywords:
            if kw.arg != "exceptDeps":
                continue
            value = ast.literal_eval(kw.value)
            # (path regex, dep regex) or a bare dep regex
            out.append(value[1] if isinstance(value, tuple) else value)
    return out


def test_dropped_dependencies_are_the_ones_the_recipe_excepts():
    import re
    regexes = _recipe_dep_excepts()
    assert regexes
    for dep in conary_state.DROPPED:
        assert any(re.match(rx, dep) for rx in regexes), dep


# ---- the site-packages directory -------------------------------------------

LS = """\
/usr/lib64/python3.15/site-packages/conary/__init__.py
/usr/lib64/python3.15/site-packages/conary/__pycache__/__init__.cpython-315.pyc
/usr/lib64/python3.15/site-packages/conary/lib/ext/streams.so
"""


def test_sitepackages_dir_is_the_parent_of_the_conary_package():
    assert conary_state.sitepackages_dir(LS) == \
        "/usr/lib64/python3.15/site-packages"


@pytest.mark.parametrize("text", ["", "/usr/bin/conary\n",
                                  "/usr/lib/python3.15/site-packages/conary/__init__.py\n"
                                  "/usr/lib64/python3.15/site-packages/conary/__init__.py\n"])
def test_sitepackages_dir_needs_exactly_one_location(text):
    with pytest.raises(ValueError):
        conary_state.sitepackages_dir(text)


def test_owns_dir_matches_whole_lines_only():
    ls = "/usr/lib64/python3.15/site-packages\n/usr/lib64/python3.15\n"
    assert conary_state.owns_dir(ls, "/usr/lib64/python3.15/site-packages")
    assert not conary_state.owns_dir(
        ls, "/usr/lib/python3.15/site-packages")
    assert not conary_state.owns_dir(
        "/usr/lib64/python3.15/site-packages-extra\n",
        "/usr/lib64/python3.15/site-packages")
