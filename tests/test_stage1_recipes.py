"""recipes/{m4,gmp,mpfr,libmpc}/*.recipe: the pinned sources and the builds of
the stage-1 toolchain libraries (task 12.4).  One table, one test per rule."""
import os
import re

import pytest

from recipe_ast import (attr, checksum_before_extraction, class_of, code_of,
                        source_urls)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# name -> version, SHA-256 of the upstream tarball (pinned here as well, so a
# change of the recipe's hash needs a second, deliberate edit), tarball URL as
# the recipe's literal %(version)s macro string, and the stage-1 components
# (the libraries of the same stage and m4) in buildRequires.  The versions are
# those of the fc45 / fc45-devel capsules (m4: Fedora's m4 spec); each
# tarball's SHA-512 matches Fedora dist-git's "sources" file.
PINNED = {
    "m4": ("1.4.21",
           "f25c6ab51548a73a75558742fb031e0625d6485fe5f9155949d6486a2408ab66",
           "https://ftp.gnu.org/gnu/m4/m4-%(version)s.tar.xz", []),
    "gmp": ("6.3.0",
            "a3c2b80201b89e68616f4ad30bc66aee4927c3ce50e33929ca819d5c43538898",
            "https://ftp.gnu.org/gnu/gmp/gmp-%(version)s.tar.xz",
            ["m4:runtime"]),
    "mpfr": ("4.2.2",
             "b67ba0383ef7e8a8563734e2e889ef5ec3c3b898a01d00fa0a6869ad81c6ce01",
             "https://www.mpfr.org/mpfr-%(version)s/mpfr-%(version)s.tar.xz",
             ["gmp:devel", "gmp:devellib", "gmp:lib"]),
    "libmpc": ("1.4.1",
               "91204cd32f164bd3b7c992d4a6a8ce6519511aadab30f78b6982d0bf8d73e931",
               "https://ftp.gnu.org/gnu/mpc/mpc-%(version)s.tar.xz",
               ["gmp:devel", "gmp:devellib", "gmp:lib", "mpfr:devel",
                "mpfr:devellib", "mpfr:lib"]),
}
NAMES = list(PINNED)


def load(name):
    with open(os.path.join(HERE, "recipes", name, name + ".recipe")) as f:
        return f.read()


@pytest.fixture(params=NAMES)
def name(request):
    return request.param


def test_trove_name_and_version(name):
    cls = class_of(load(name))
    assert cls.bases[0].id == "CPackageRecipe"
    assert attr(cls, "name") == name
    assert attr(cls, "version") == PINNED[name][0]


def test_sha256_is_pinned(name):
    sha = attr(class_of(load(name)), "sha256")
    assert re.fullmatch(r"[0-9a-f]{64}", sha)
    assert sha == PINNED[name][1]


def test_source_is_the_upstream_tarball(name):
    assert source_urls(load(name)) == [PINNED[name][2]]


def test_checksum_is_checked_before_extraction(name):
    checksum_before_extraction(load(name))


def test_not_a_capsule_recipe(name):
    import source_state
    assert not source_state.recipe_is_capsule(load(name))


def test_make_check_runs_in_the_cook(name):
    # a failing test suite fails the cook: make check is a step of setup(),
    # before the install
    code = code_of(load(name))
    steps = [l.strip() for l in code.splitlines()]
    check = [i for i, l in enumerate(steps) if "'check'" in l
             and l.startswith("r.Make(")]
    install = [i for i, l in enumerate(steps) if l.startswith("r.MakeInstall(")]
    assert len(check) == 1 and len(install) == 1
    assert check[0] < install[0]


def test_configure_for_aarch64_without_static_libraries(name):
    code = code_of(load(name))
    assert "--build=aarch64-unknown-linux-gnu" in code
    assert "--host=aarch64-unknown-linux-gnu" in code
    if name != "m4":
        assert "--disable-static" in code
    # there is no gcc-c++ capsule: no C++ bindings
    assert "--enable-cxx" not in code


def test_build_requirements(name):
    text = load(name)
    lines = [l.strip() for l in text.splitlines()]
    assert lines.count("clearBuildReqs()") == 1
    assert lines.index("clearBuildReqs()") < lines.index("buildRequires = [")
    reqs = attr(class_of(text), "buildRequires")
    assert len(reqs) == len(set(reqs))
    need = {"gcc", "make", "glibc-devel", "binutils", "conary", "conary-policy",
            "bash", "coreutils", "filesystem", "findutils", "gawk", "grep",
            "sed", "tar", "xz", "gzip", "diffutils"}
    assert need <= set(reqs), sorted(need - set(reqs))
    # the libraries of the same stage come from the source troves of
    # localhost@warren:1-stage1 (components), never from a capsule name: a
    # bare gmp or mpfr would resolve to the fc45 capsule
    stage = {r for r in reqs if ":" in r}
    assert stage == set(PINNED[name][3])
    for lib in ("gmp", "mpfr", "libmpc"):
        assert lib not in reqs


def test_listed_in_build_order_after_kernel_headers():
    import source_state
    with open(os.path.join(HERE, "toolchain-stage1.txt")) as f:
        listed = [n for n, _ in source_state.read_stage_list(f.read(), "1")]
    assert listed[:5] == ["kernel-headers", "m4", "gmp", "mpfr", "libmpc"]


def test_gmp_provides_the_rpm_name_capsules_require():
    # python3-pycryptodomex requires rpm: gmp[aarch-64]; without this the gmp
    # capsule is pulled into the chroot next to the source gmp
    code = code_of(load("gmp"))
    assert "r.Provides('rpm: gmp[aarch-64]', '%(libdir)s/libgmp.so.10.5.0')" in code
