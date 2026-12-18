"""recipes/zlib-ng-compat/zlib-ng-compat.recipe: the pinned source and build."""
import ast
import os
import re

import pytest

RECIPE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "recipes", "zlib-ng-compat", "zlib-ng-compat.recipe")

# Pinned here as well, so that changing the recipe's hash needs a second,
# deliberate edit.  Checked against Fedora dist-git's SHA512 for
# zlib-ng-2.3.3.tar.gz (rpms/zlib-ng, branch f45, file "sources").
PINNED_SHA256 = "f9c65aa9c852eb8255b636fd9f07ce1c406f061ec19a2e7d508b318ca0c907d1"
PINNED_VERSION = "2.3.3"


@pytest.fixture(scope="module")
def text():
    with open(RECIPE) as f:
        return f.read()


@pytest.fixture(scope="module")
def cls(text):
    tree = ast.parse(text)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    assert len(classes) == 1
    return classes[0]


def attr(cls, name):
    for n in cls.body:
        if (isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
                and n.targets[0].id == name):
            return ast.literal_eval(n.value)
    raise AssertionError("no class attribute " + name)


def test_trove_name_and_version(cls):
    assert cls.bases[0].id == "CPackageRecipe"
    assert attr(cls, "name") == "zlib-ng-compat"
    assert attr(cls, "version") == PINNED_VERSION


def test_sha256_is_pinned(cls):
    sha = attr(cls, "sha256")
    assert re.fullmatch(r"[0-9a-f]{64}", sha)
    assert sha == PINNED_SHA256


def test_source_is_the_upstream_release_tarball(text):
    urls = [ast.literal_eval(n.args[0]) for n in ast.walk(ast.parse(text))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "addSource"]
    assert urls == ["https://github.com/zlib-ng/zlib-ng/archive/refs/tags/"
                    "%(version)s.tar.gz"]


def test_compat_mode_is_on(text):
    assert re.search(r"-DZLIB_COMPAT=ON\b", text)


def test_checksum_is_checked_before_extraction(text):
    lines = [l.strip() for l in text.splitlines()]
    check = [i for i, l in enumerate(lines)
             if l.startswith("r.Run(") and "sha256sum -c" in l]
    extract = [i for i, l in enumerate(lines)
               if l.startswith("r.Run(") and "tar -x" in l]
    assert len(check) == 1 and len(extract) == 1
    assert check[0] < extract[0]
    assert "%(sha256)s" in lines[check[0]]
    assert "r.macros.sha256 = r.sha256" in lines


def test_libdir_follows_the_macro(text):
    assert "-DCMAKE_INSTALL_LIBDIR=%(libdir)s" in text


# ---- build requirements (6.9) -------------------------------------------------
# Real buildRequires, resolvable from localhost@bootstrap:fc45 (runtime
# capsules) and :fc45-devel (toolchain and cmake capsules).  The capsules'
# components are :rpm, so the names are package names.

def test_clearbuildreqs_only_drops_the_defaults_for_the_explicit_list(text):
    # as rmake_test/e2e/hello.recipe: the default requirements name :runtime
    # components, which the capsules do not have (they are :rpm); the list
    # right below replaces them
    lines = [l.strip() for l in text.splitlines()]
    assert lines.count("clearBuildReqs()") == 1
    assert lines.index("clearBuildReqs()") < lines.index("buildRequires = [")


def attr_names(text):
    tree = ast.parse(text)
    cls = [n for n in tree.body if isinstance(n, ast.ClassDef)][0]
    return attr(cls, "buildRequires")


def test_build_requires_names_the_toolchain_and_cmake(text):
    reqs = attr_names(text)
    assert isinstance(reqs, list) and len(reqs) == len(set(reqs))
    need = {"cmake", "gcc", "glibc-devel", "make", "binutils", "conary",
            "conary-policy", "coreutils", "tar", "gzip", "sed", "grep", "bash",
            "filesystem"}
    assert need <= set(reqs), sorted(need - set(reqs))
    # package names only: a component (name:rpm) is not resolvable here
    assert not [r for r in reqs if ":" in r]


def test_the_comment_about_the_missing_toolchain_is_gone(text):
    assert "has no compiler" not in text
