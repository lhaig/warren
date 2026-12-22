"""recipes/{m4,gmp,mpfr,libmpc,tcl,expect,dejagnu,binutils,bison,
glibc,gcc}/*.recipe: the
pinned sources and the builds of the stage-1 toolchain (tasks 12.4, 13.1 to
13.3), and of the packages stage 2 rebuilds with it (task 14.1).
One table, one test per rule; PROFILE says where a package differs."""
import hashlib
import os
import re
import shutil
import subprocess

import pytest

from recipe_ast import (REBUILT, attr, check_stage2_requirements,
                        checksum_before_extraction, class_of, code_of,
                        logs_the_toolchain, recorded_setup, source_urls)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# name -> version, SHA-256 of the upstream tarball (pinned here as well, so a
# change of the recipe's hash needs a second, deliberate edit), tarball URL as
# the recipe's literal %(version)s macro string, and the stage-1 components
# (the libraries of the same stage and m4) in buildRequires.  The versions are
# those of the fc45 / fc45-devel capsules (m4: Fedora's m4 spec; tcl, expect
# and dejagnu: Fedora's spec, no capsule has them); each tarball's SHA-512
# matches Fedora dist-git's "sources" file.
ZLIB = ["zlib-ng-compat:devel", "zlib-ng-compat:devellib",
        "zlib-ng-compat:lib"]
TCL = ["tcl:runtime", "tcl:lib", "tcl:devel", "tcl:devellib", "tcl:data"]
# expect: Fedora's P0, P2 to P10, P12 and P13 to P20 of rpms/expect (not P1
# and P11, which change configure.in and need autoconf; not the examples
# patches P100 to P106), the -p level of each
EXPECT_PATCHES = [
    ("expect-5.43.0-log_file.patch",
     "594bac752c474f609e28671498f2a1ce1e191790518c72aa6898dbdf3ecc207a", 1),
    ("expect-5.45-man-page.patch",
     "7a2cae7cdb445a087d18818738c74219257787fb22e3387cc773ad5b70b8a2e8", 1),
    ("expect-5.45-match-gt-numchars-segfault.patch",
     "d8a4f458f5e057bcb8fc264619b7c684bf94d7cd473dbdda46d8160b3ded6615", 1),
    ("expect-5.45-re-memleak.patch",
     "545d4026e56103a8130469af383eafd1bdf6b95120065d6327963506ee9af595", 1),
    ("expect-5.45-exp-log-buf-overflow.patch",
     "6671b31bdd67f2e41c38abe3221c05e1b46e5aba32cb2879cd1df36af5997c97", 1),
    ("expect-5.45-segfault-with-stubs.patch",
     "67d6bf2f99709630ca241db4bc32a9be4647df62c4105b754cd2bc76024ac262", 1),
    ("expect-5.45-fd-leak.patch",
     "f09f7c3f2f3a4f123e549776a0ca7787a6a776f756d3775440b15f842faa6be2", 1),
    ("expect-5.45.4-unification-of-usage-and-man-page.patch",
     "83d4b92bb39391339507731f25fb66288911bbc6e9d492dfd104b6d150e3c33b", 1),
    ("expect-5.45.4-covscan-fixes.patch",
     "60caefbec8190300e9e975bd5328281ab640ee7c74023956a79414c80b79d1d3", 1),
    ("expect-5.45-format-security.patch",
     "b141e1a18186aaedb48ad503f34848413819f7a55789d86d04f14e8ae4cacc56", 0),
    ("expect-c99.patch",
     "5f218d18310052de3a05f1d795f7bb44fc9f058d26069a19e743194d35c49388", 1),
    ("expect-5.45.4-tcl9-const.patch",
     "1cd74fe681800023fa2c5c7dc2e686256630773de63b8d8cb598ae32493fe3d8", 1),
    ("expect-5.45.4-tcl9-ansi-args.patch",
     "0ee95ee86253db73f6cd818bc6d658be28c9ef0150afb5ad781d0830c46b26b5", 1),
    ("expect-5.45.4-tcl9-varargs.patch",
     "c42aff98088c647f85206da81ab07c2f788eb722cde8902eddf04060c29fb9be", 1),
    ("expect-5.45.4-tcl9-panic.patch",
     "67155897ff6c631bbcec425d1d2d03ec6666e2f9e2d4fec3b37d6e40e7b585d1", 1),
    ("expect-5.45.4-tcl9-eval-tokens.patch",
     "273322990dfd8fc9d5585de697a16ac77114bd2118c24ee5da11fe7ef87a0fb4", 1),
    ("expect-5.45.4-tcl9-alloc.patch",
     "53f7ac788ba8c905a546f50629582234f27c85332e186f9dc0836ecc02488806", 1),
    ("expect-5.45.4-tcl9-size.patch",
     "ac8f45185ff643b8b308dc7bb2cd01611fbc481be69f63700e71dc8998fb5b84", 1),
    ("expect-5.45.4-exit-sighandler.patch",
     "333c4446b635d6d6a4d6301db18766b0cdc2235ea9ff959d60190f4236eae917", 1),
]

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
    # no capsule has tcl, expect or dejagnu (PRD FR-9): the testsuite of
    # binutils runs under their runtest.  Each is built from the stage-1
    # components of the one before; zlib-ng-compat is the source build on
    # localhost@bootstrap:fc45
    "tcl": ("9.0.4",
            "5d265f3499b588681825d8093177830707b7035ad866b17189a3a6ab6dade0ff",
            "https://downloads.sourceforge.net/sourceforge/tcl/"
            "tcl-core%(version)s-src.tar.gz", ZLIB),
    "expect": ("5.45.4",
               "49a7da83b0bdd9f46d04a04deec19c7767bb9a323e40c4781f89caf760b92c34",
               "https://downloads.sourceforge.net/expect/"
               "expect%(version)s.tar.gz", TCL),
    "dejagnu": ("1.6.3",
                "87daefacd7958b4a69f88c6856dbd1634261963c414079d0c371f589cd66a2e3",
                "https://ftp.gnu.org/gnu/dejagnu/dejagnu-%(version)s.tar.gz",
                ["expect:runtime", "expect:lib", "tcl:runtime", "tcl:lib",
                 "tcl:data"]),
    "binutils": ("2.47",
                 "154ab23b60070e8f27013c22977f1129425d67d1e8acd6e13010e617811e4cff",
                 "https://ftp.gnu.org/gnu/binutils/binutils-%(version)s.tar.xz",
                 ["dejagnu:runtime", "dejagnu:data", "expect:runtime",
                  "expect:lib", "tcl:runtime", "tcl:lib", "tcl:data"] + ZLIB),
    # glibc's configure needs bison (FR-10: no capsule has it, so it is built
    # from source first); bison runs m4 by path
    "bison": ("3.8.2",
              "9bba0214ccf7f1079c5d59210045227bcf619519840ebfa80cd3849cff5a5bf2",
              "https://ftp.gnu.org/gnu/bison/bison-%(version)s.tar.xz",
              ["m4:runtime"]),
    # the fc45 glibc capsule's version; Fedora builds a release-branch
    # snapshot, so its SHA-512 is not this tarball's (docs/build-notes.md).
    # binutils and kernel-headers are the stage-1 components, never the bare
    # names of the capsules
    "glibc": ("2.44",
              "37f600f2bef3c5e8300147059568b2a2e40a7ad6ccc65ce942556d49429cc667",
              "https://ftp.gnu.org/gnu/glibc/glibc-%(version)s.tar.xz",
              ["bison:runtime", "bison:data", "m4:runtime",
               "kernel-headers:devel", "binutils:runtime", "binutils:lib"]),
    # the newest upstream release; Fedora's 16.2.1 is a branch snapshot.
    # Everything below gcc comes from the source troves of 1-stage1
    "gcc": ("16.2.0",
            "e6738e29597f733270731aa90600f37ffdc045079dfc27ec7e8192cc81085c3e",
            "https://ftp.gnu.org/gnu/gcc/gcc-%(version)s/gcc-%(version)s.tar.xz",
            ["glibc:runtime", "glibc:lib", "glibc:devel", "glibc:devellib",
             "binutils:runtime", "binutils:lib", "kernel-headers:devel",
             "gmp:devel", "gmp:devellib", "gmp:lib", "mpfr:devel",
             "mpfr:devellib", "mpfr:lib", "libmpc:devel", "libmpc:devellib",
             "libmpc:lib", "dejagnu:runtime", "dejagnu:data",
             "expect:runtime", "expect:lib", "tcl:runtime", "tcl:lib",
             "tcl:data"] + ZLIB),
}
NAMES = list(PINNED)
NEW = ["tcl", "expect", "dejagnu", "binutils"]
# REBUILT is what stage 2 rebuilds.  The others are build tools of 1-stage1
# and keep the capsule names they were built with

# Where a package differs from the libraries (m4, gmp, mpfr, libmpc):
#   fedora   dist-git commit of the Fedora patches and (file, SHA-256, -p level)
#            of each, in the order applied; the commit is pinned, not a branch
#   local    the other files of recipes/NAME, added as sources
#   check    text of the step that runs the package's own tests, which are
#            not `make check` (and what it runs before the install)
#   static   True when the package has no --disable-static
FEDORA = "https://src.fedoraproject.org/rpms/%s/raw/%%(fedora_commit)s/f/%s"
# the seven stage 2 compiles add check-branch-protection.sh (task 16.1); gmp
# also its local patch
BP = "check-branch-protection.sh"
EXCEPTIONS = "branch-protection-exceptions.txt"
PROFILE = {
    "m4": {"local": [BP], "static": True},
    "gmp": {"local": [BP, "gmp-arm64-bti.patch"]},
    "mpfr": {"local": [BP]},
    "libmpc": {"local": [BP]},
    "tcl": {
        "fedora": ("b13f131fc6fab5080e47bf50e4b488580b21d36a", [
            ("tcl-9.0.2-autopath.patch",
             "2836415b797efd78333f1e1e77bf5efae8a1504e88e578696c6fd47c021fbde8", 1),
            ("tcl-9.0.0-tcltests-path-fix.patch",
             "99e15552486b083f0bb74684cc864a4233e9857df11c2b7233cb821409f170da", 1)]),
        "local": ["check-results.sh", "expected-fail.txt"],
        "check": "make test", "static": True},
    "expect": {
        "fedora": ("cc0a6f19877597fa98ff277646747b3391388b32", EXPECT_PATCHES),
        "check": "make test", "static": True},
    "dejagnu": {
        "fedora": ("0f36ff782900ec04d0682243b29053aa1d55115a", [
            ("rhbz460153.patch",
             "de59df146bf833e7fcee290474fade29ca96dc0813f6dab64d102f6d85410531", 1),
            ("tcl9.patch",
             "533c6165fd6c4f37e6d8b08f2b0fcc6c3213f48f4090399337f7b7f3c8d7f04f", 1)]),
        "check": "check-DEJAGNU RUNTESTFLAGS=", "static": True},
    "binutils": {
        "local": [BP, "check-results.sh", "expected-fail.txt", "hello.c",
                  "hello.s"],
        "check": "check-gas check-ld check-binutils", "static": True},
    # bison has no --disable-static: liby.a is a static-only library, which
    # Fedora ships too (bison-devel)
    "bison": {"check": "make check", "static": True},
    # glibc's static libraries are those of -devel.  It is built with the
    # binutils of stage 1, so there is no bare 'binutils' capsule; make
    # install takes install_root, not DESTDIR
    "glibc": {
        "local": [BP, "check-results.sh", "expected-fail.txt", "version.c"],
        "check": "make -k", "static": True, "max_expected": 60},
    # gcc's static libraries are those of -devel
    "gcc": {
        "local": [EXCEPTIONS, BP, "check-results.sh", "expected-fail.txt",
                  "hello.c", "hello.cc"],
        "check": "check-gcc", "static": True},
}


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


def prof(name, key, default=None):
    return PROFILE.get(name, {}).get(key, default)


def recorded(name):
    return recorded_setup(load(name))


def expected_sources(name):
    """The tarball, then each Fedora patch, then each file of the recipe's
    directory, as the recipe's r.addSource calls give them."""
    version = PINNED[name][0]
    urls = [PINNED[name][2] % {"version": version}]
    commit, patches = prof(name, "fedora", (None, []))
    urls += [FEDORA % (name, f) % {"fedora_commit": commit}
             for f, _, _ in patches]
    return urls + prof(name, "local", [])


def test_source_is_the_upstream_tarball(name):
    if name not in PROFILE or not set(PROFILE[name]) & {"fedora", "local"}:
        assert source_urls(load(name)) == [PINNED[name][2]]
        return
    # the sources are computed (a loop over the patches): run setup() against
    # a recorder and read the r.addSource calls, macros expanded
    _, macros, calls = recorded(name)
    # %(version)s is Conary's own macro, which the recorder does not set
    got = [macros.format(a[0]).replace("%(version)s", PINNED[name][0])
           for n, a, _ in calls if n == "addSource"]
    assert got == expected_sources(name)


def test_checksum_is_checked_before_extraction(name):
    checksum_before_extraction(load(name))


def test_not_a_capsule_recipe(name):
    import source_state
    assert not source_state.recipe_is_capsule(load(name))


def test_make_check_runs_in_the_cook(name):
    # a failing test suite fails the cook: make check is a step of setup(),
    # before the install
    if prof(name, "check"):
        return check_step_precedes_the_install(name)
    code = code_of(load(name))
    steps = [l.strip() for l in code.splitlines()]
    check = [i for i, l in enumerate(steps) if "'check'" in l
             and l.startswith("r.Make(")]
    install = [i for i, l in enumerate(steps) if l.startswith("r.MakeInstall(")]
    assert len(check) == 1 and len(install) == 1
    assert check[0] < install[0]


def check_step_precedes_the_install(name):
    """The step of PROFILE[name]["check"] is one r.Run or r.Make of setup(),
    after the build and before the install (the tests run the build tree)."""
    _, _, calls = recorded(name)
    mark = prof(name, "check")
    steps = [i for i, (n, a, _) in enumerate(calls)
             if n in ("Run", "Make") and a and mark in a[0]]
    install = [i for i, (n, _, _) in enumerate(calls) if n == "MakeInstall"]
    build = [i for i, (n, a, _) in enumerate(calls) if n == "Make"
             and not (a and mark in a[0])]
    assert len(steps) == 1 and install and build
    assert build[0] < steps[0] < install[0]


def test_configure_for_aarch64_without_static_libraries(name):
    code = code_of(load(name))
    assert "--build=aarch64-unknown-linux-gnu" in code
    assert "--host=aarch64-unknown-linux-gnu" in code
    # tcl, expect, dejagnu and binutils have no such option, or install the
    # static libraries of -devel
    if not prof(name, "static"):
        assert "--disable-static" in code
    # there is no gcc-c++ capsule: no C++ bindings
    assert "--enable-cxx" not in code


@pytest.mark.parametrize("name", REBUILT)
def test_stage_two_builds_with_the_stage1_toolchain(name):
    reqs = attr(class_of(load(name)), "buildRequires")
    # the toolchain is among the package's own components already, or added
    check_stage2_requirements(reqs, PINNED[name][3])


@pytest.mark.parametrize("name", REBUILT)
def test_a_rebuilt_package_logs_what_builds_it(name):
    logs_the_toolchain(load(name))


@pytest.mark.parametrize("name", REBUILT)
def test_a_rebuilt_package_is_stripped_with_the_strip_of_binutils(name):
    # eu-strip is not in the chroot, and the Strip policy skips without it
    assert recorded(name)[1].strip == "strip -g"


def test_m4_does_not_replace_posix_spawns_addchdir():
    # gnulib's replacement calls itself with the stage-1 glibc's spawn.h, and
    # make check then never ends
    _, _, calls = recorded("m4")
    conf = [a[0] for n, a, _ in calls if n == "Configure"]
    assert len(conf) == 1
    assert "ac_cv_func_posix_spawn_file_actions_addchdir=yes" in conf[0].split()


def test_gmp_takes_only_the_top_of_the_tree_as_documentation():
    # not the README of every mpn directory
    assert calls_of("gmp", "AutoDoc") == [
        ((), {"exceptions": ["/[^/]+/.*"]})]


@pytest.mark.parametrize("name", [n for n in NAMES if n not in REBUILT])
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
    for lib in ("gmp", "mpfr", "libmpc", "tcl", "expect", "dejagnu"):
        assert lib not in reqs


def test_listed_in_build_order_after_kernel_headers():
    import source_state
    with open(os.path.join(HERE, "toolchain-stage1.txt")) as f:
        listed = [n for n, _ in source_state.read_stage_list(f.read(), "1")]
    assert listed[:5] == ["kernel-headers", "m4", "gmp", "mpfr", "libmpc"]
    # then the testsuite binutils runs under, in the order each needs the one
    # before, and binutils
    assert listed[5:9] == ["tcl", "expect", "dejagnu", "binutils"]
    # glibc's configure needs bison, which is built from source before it
    assert listed[9:11] == ["bison", "glibc"]
    # gcc is built against the stage-1 glibc and binutils, so it is last
    assert listed[11:] == ["gcc"]


def test_gmp_provides_the_rpm_name_capsules_require():
    # python3-pycryptodomex requires rpm: gmp[aarch-64]; without this the gmp
    # capsule is pulled into the chroot next to the source gmp
    code = code_of(load("gmp"))
    assert "r.Provides('rpm: gmp[aarch-64]', '%(libdir)s/libgmp.so.10.5.0')" in code


# ---- tcl, expect, dejagnu, binutils (task 13.1) ----

PATCHED = [n for n in NEW if prof(n, "fedora")]
LOCAL = [n for n in NAMES if prof(n, "local")]
EXPECTED_FAIL = [n for n in LOCAL if "expected-fail.txt" in prof(n, "local")]


def runs(name):
    _, macros, calls = recorded(name)
    return [(i, macros.format(a[0])) for i, (n, a, _) in enumerate(calls)
            if n == "Run"]


def sha256_of(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


@pytest.mark.parametrize("name", PATCHED)
def test_fedora_patches_are_pinned_to_a_commit_and_to_a_hash(name):
    commit, patches = prof(name, "fedora")
    cls, _, calls = recorded(name)
    # the dist-git commit, never the moving f45 branch
    assert re.fullmatch(r"[0-9a-f]{40}", cls.fedora_commit)
    assert cls.fedora_commit == commit
    assert cls.fedora_patches == patches
    for _, h, level in patches:
        assert re.fullmatch(r"[0-9a-f]{64}", h) and level in (0, 1)
    urls = [a[0] for n, a, _ in calls if n == "addSource"]
    assert all("/raw/%(fedora_commit)s/f/" in u for u in urls[1:1 + len(patches)])
    assert "/f45/" not in "".join(urls)


@pytest.mark.parametrize("name", PATCHED)
def test_tarball_patches_and_files_are_checked_before_extraction(name):
    # one sha256sum -c of the tarball, each patch and each added file, then the
    # extraction, then the patches in the order of the spec
    _, macros, calls = recorded(name)
    commit, patches = prof(name, "fedora")
    steps = runs(name)
    check = [(i, t) for i, t in steps if "sha256sum -c" in t]
    assert len(check) == 1
    sums = check[0][1]
    want = [(PINNED[name][1], None)] + [(h, f) for f, h, _ in patches]
    for h, f in want:
        assert h in sums
        if f:
            assert "%s  %s" % (h, f) in sums.replace("\\n", "\n")
    extract = [i for i, t in steps if t.startswith("tar -x")]
    applied = [(i, t) for i, t in steps if t.startswith("patch -p")]
    assert len(extract) == 1 and check[0][0] < extract[0]
    assert [t for _, t in applied] == ["patch -p%d -i %s" % (l, f)
                                       for f, _, l in patches]
    assert extract[0] < applied[0][0]
    add = [i for i, (n, _, _) in enumerate(calls) if n == "addSource"]
    assert add and max(add) < check[0][0]


@pytest.mark.parametrize("name", LOCAL)
def test_the_files_of_the_recipe_directory_are_added_and_pinned(name):
    cls, _, calls = recorded(name)
    d = os.path.join(HERE, "recipes", name)
    files = sorted(f for f in os.listdir(d) if f != name + ".recipe")
    assert files == sorted(prof(name, "local"))
    # the hash in the recipe is that of the file: a changed file is a changed
    # recipe, which build-source.sh then commits as a new source count
    assert cls.local_sha256 == {f: sha256_of(os.path.join(d, f)) for f in files}
    sums = [t for _, t in runs(name) if "sha256sum -c" in t][0].replace("\\n", "\n")
    for f, h in cls.local_sha256.items():
        assert "%s  %s" % (h, f) in sums
    added = [a[0] for n, a, _ in calls if n == "addSource"]
    assert [f for f in added if f in files] == files


@pytest.mark.parametrize("name", EXPECTED_FAIL)
def test_every_accepted_failure_has_a_reason(name):
    path = os.path.join(HERE, "recipes", name, "expected-fail.txt")
    names = []
    for line in open(path).read().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        test, sep, reason = line.partition("\t")
        assert sep and test.strip() == test and test, line
        assert len(reason.strip()) >= 40, "explain " + test
        names.append(test)
        if name in ("binutils", "gcc"):
            assert re.match(r"(FAIL|XPASS|UNRESOLVED|ERROR): \S", test), test
        if name == "glibc":
            assert re.match(r"(FAIL|XPASS|UNRESOLVED): \S+/\S+$", test), test
    assert len(names) == len(set(names))
    assert len(names) <= prof(name, "max_expected", 30)


@pytest.mark.parametrize("name", EXPECTED_FAIL)
def test_the_check_step_uses_the_list_and_runs_the_script(name):
    check = [t for _, t in runs(name) if "check-results.sh" in t
             and "sha256sum" not in t]
    assert len(check) == 1
    # the list is the first argument, the results follow; nothing after the
    # script hides its exit status (no `|| true`, no trailing `;`)
    assert "sh check-results.sh expected-fail.txt " in check[0] or \
        "sh ../check-results.sh ../expected-fail.txt " in check[0]
    assert not re.search(r"check-results\.sh[^;]*(\|\|\s*true|;\s*$)", check[0])


def test_the_tcl_results_come_from_the_summary_line_and_a_utf8_locale():
    test = [t for _, t in runs("tcl") if "make test" in t]
    assert len(test) == 1
    assert "LC_ALL=C.UTF-8" in test[0]
    assert "tcl-test.log" in test[0]
    # the exit status of make test is not what fails the cook: the script is
    assert re.search(r"tcl-test\.log 2>&1;", test[0])


def test_tcl_installs_the_script_library_as_files_and_the_private_headers():
    _, _, calls = recorded("tcl")
    inst = [(a, k) for n, a, k in calls if n == "MakeInstall"]
    assert len(inst) == 1
    assert "install-libraries install-msgs" in inst[0][0][0]
    assert inst[0][1]["rootVar"] == "INSTALL_ROOT" and inst[0][1]["dir"] == "unix"
    texts = "\n".join(t for _, t in runs("tcl"))
    assert "tcl-private" in texts and "tclConfig.sh" in texts
    # Tcl 9 may append its script library to libtcl9.0.so as a zip, which
    # Conary's strip cuts off: the smoke test runs a stripped copy
    assert "strip --strip-unneeded" in texts
    assert "TCL_LIBRARY=$D%(datadir)s/tcl9.0" in texts
    links = {(a[0], a[1]) for n, a, _ in calls if n == "Symlink"}
    assert ("tclsh9.0", "%(bindir)s/tclsh") in links
    assert ("libtcl9.0.so", "%(libdir)s/libtcl.so") in links


def test_tcl_leaves_out_the_patch_that_needs_autoconf():
    _, patches = prof("tcl", "fedora")
    assert "tcl-8.6.15-conf.patch" not in [f for f, _, _ in patches]
    assert "autoconf" not in code_of(load("tcl")).replace("no autoconf", "")


def test_expect_patches_are_the_buildable_set_of_fedoras():
    _, patches = prof("expect", "fedora")
    files = [f for f, _, _ in patches]
    # P0, P2 to P10, P12, P13 to P20: nineteen, in the order of the spec; the
    # two that change configure.in (P1 pkgpath, P11 configure-c99) and the
    # examples patches (P100 to P106) are left out
    assert len(files) == 19
    assert files[0] == "expect-5.43.0-log_file.patch"
    assert files[-1] == "expect-5.45.4-exit-sighandler.patch"
    assert not [f for f in files if "pkgpath" in f or "configure-c99" in f
                or "mkpasswd" in f or "unbuffer" in f or "random" in f
                or "telnet" in f or "passmass" in f]
    assert [f for f in files if "tcl9" in f] == [
        "expect-5.45.4-tcl9-%s.patch" % w for w in (
            "const", "ansi-args", "varargs", "panic", "eval-tokens", "alloc",
            "size")]
    # patch -p0 only for the one whose paths have no directory
    assert [f for f, _, l in patches if l == 0] == [
        "expect-5.45-format-security.patch"]


def test_expect_builds_with_gnu89_configure_and_gnu17_compiler_and_no_tk():
    _, _, calls = recorded("expect")
    conf = [a[0] for n, a, _ in calls if n == "Configure"]
    make = [a[0] for n, a, _ in calls if n == "Make"]
    assert len(conf) == 1 and "CC='gcc -std=gnu89'" in conf[0]
    assert "--with-tclinclude=%(includedir)s/tcl-private/generic" in conf[0]
    assert "--with-tk" not in conf[0] and "--enable-shared" in conf[0]
    assert make[0] == "CC='gcc -std=gnu17'"
    # no autoconf: configure is not regenerated
    assert not [n for n, _, _ in calls if n in ("Autoconf", "Automake")]


def test_expect_spawns_in_the_chroot_before_its_tests_and_after_the_install():
    steps = runs("expect")
    spawn = [i for i, t in steps if "spawn true; expect eof" in t]
    test = [i for i, t in steps if "make test" in t]
    assert len(spawn) == 2 and len(test) == 1
    assert spawn[0] < test[0] < spawn[1]
    installed = [t for i, t in steps if i == spawn[1]][0]
    # the installed expect against the installed libexpect, not a capsule's
    assert "export LD_LIBRARY_PATH=$D%(libdir)s" in installed
    assert "$D%(bindir)s/expect" in installed
    assert "package require Expect" in installed


def test_expect_needs_the_tcl_development_components():
    reqs = attr(class_of(load("expect")), "buildRequires")
    for c in ("tcl:devel", "tcl:devellib", "tcl:lib", "tcl:runtime"):
        assert c in reqs


@pytest.mark.parametrize("name", PATCHED)
def test_a_patched_recipe_needs_patch(name):
    assert "patch" in attr(class_of(load(name)), "buildRequires")


def test_dejagnu_runs_fedoras_check_with_its_two_excluded_tests():
    _, _, calls = recorded("dejagnu")
    check = [a[0] for n, a, _ in calls if n == "Make" and a and "check" in a[0]]
    assert check == ['check-DEJAGNU RUNTESTFLAGS="--ignore pr48155.exp stats.exp"']


def test_binutils_needs_the_testsuite_tools():
    reqs = attr(class_of(load("binutils")), "buildRequires")
    for c in ("dejagnu:runtime", "expect:runtime", "tcl:runtime", "tcl:lib"):
        assert c in reqs


def test_binutils_configure_follows_fedora_where_the_dependencies_exist():
    _, _, calls = recorded("binutils")
    conf = [a[0] for n, a, k in calls if n == "Configure"][0]
    for flag in ("--enable-shared", "--enable-plugins", "--with-system-zlib=yes",
                 "--enable-ld", "--disable-gold", "--enable-gprofng=no",
                 "--with-zstd=no", "--with-xxhash=no", "--enable-64-bit-bfd",
                 "--target=aarch64-unknown-linux-gnu", "--with-sysroot=/"):
        assert flag in conf, flag
    # no debuginfod, jansson or static-only switches Fedora does not have
    assert "--with-debuginfod" not in conf and "--enable-jansson" not in conf


def test_binutils_runs_the_three_suites_before_the_install():
    steps = runs("binutils")
    check = [t for _, t in steps if "check-gas check-ld check-binutils" in t]
    assert len(check) == 1
    assert "make -k check-gas check-ld check-binutils" in check[0]
    for s in ("gas/testsuite/gas.sum", "ld/ld.sum", "binutils/binutils.sum"):
        assert s in check[0]


def test_binutils_hello_world_runs_the_installed_as_and_ld():
    _, _, calls = recorded("binutils")
    install = [i for i, (n, _, _) in enumerate(calls) if n == "MakeInstall"]
    after = [a[0] for i, (n, a, _) in enumerate(calls)
             if n == "Run" and i > install[0]]
    asm = [t for t in after if "hello.s" in t]
    cc = [t for t in after if "hello.c" in t]
    assert len(install) == 1 and len(asm) == 1 and len(cc) == 1
    for t in (asm[0], cc[0]):
        # the installed libraries first, or the installed as and ld load the
        # capsule's libbfd and libopcodes
        assert "export LD_LIBRARY_PATH=$D%(libdir)s" in t
        assert "D=%(destdir)s" in t
    assert "$D%(bindir)s/as -o hello-asm.o hello.s" in asm[0]
    assert "$D%(bindir)s/ld -o hello-asm hello-asm.o" in asm[0]
    assert "libbfd-%(version)s.*[.]so => $D%(libdir)s/" in asm[0]
    assert "./hello-asm" in asm[0] and "hello from stage-1 as and ld" in asm[0]
    # no as or ld of the PATH: every use is through the installed tree
    for t in (asm[0], cc[0]):
        assert not re.search(r"(?<![/\w-])(as|ld) -o", t)
    # gcc is told to use the installed as and ld, and says which it used
    assert "gcc -B$D%(bindir)s/ -print-prog-name=as" in cc[0]
    assert "gcc -B$D%(bindir)s/ -print-prog-name=ld" in cc[0]
    assert '"$D%(bindir)s/as"' in cc[0] and '"$D%(bindir)s/ld"' in cc[0]
    assert "gcc -B$D%(bindir)s/ -o hello-c hello.c" in cc[0]
    assert "hello from gcc with stage-1 as and ld" in cc[0]


@pytest.mark.skipif(not shutil.which("as") or not shutil.which("ld")
                    or os.uname().machine not in ("aarch64", "arm64")
                    or os.uname().sysname != "Linux",
                    reason="needs an aarch64 Linux with binutils")
def test_the_hello_world_sources_assemble_link_and_print(tmp_path):
    d = os.path.join(HERE, "recipes", "binutils")
    cmds = [["as", "-o", "h.o", os.path.join(d, "hello.s")],
            ["ld", "-o", "h", "h.o"]]
    for c in cmds:
        subprocess.run(c, cwd=tmp_path, check=True, capture_output=True)
    out = subprocess.run(["./h"], cwd=tmp_path, check=True,
                         capture_output=True, text=True).stdout
    assert out == "hello from stage-1 as and ld\n"
    if shutil.which("gcc"):
        subprocess.run(["gcc", "-o", "c", os.path.join(d, "hello.c")],
                       cwd=tmp_path, check=True, capture_output=True)
        out = subprocess.run(["./c"], cwd=tmp_path, check=True,
                             capture_output=True, text=True).stdout
        assert out == "hello from gcc with stage-1 as and ld\n"


def test_binutils_provides_the_rpm_name_the_gcc_capsule_requires():
    # gcc:rpm requires rpm: binutils; without this the binutils capsule is
    # pulled into every later chroot next to this trove
    _, _, calls = recorded("binutils")
    assert ("Provides", ("rpm: binutils", "%(bindir)s/ld.bfd"), {}) in calls


# ---- bison (task 13.2, part A) ----

def test_bison_requires_m4_at_run_time_and_drops_yacc_like_fedora():
    # bison runs m4 by path: a chroot with bison must hold m4
    _, _, calls = recorded("bison")
    assert ("Requires", ("m4:runtime", "%(bindir)s/bison"), {}) in calls
    removed = [a for n, a, _ in calls if n == "Remove"]
    assert removed and "%(bindir)s/yacc" in removed[0]
    assert "%(mandir)s/man1/yacc*" in removed[0]


def test_bison_check_failure_prints_the_failed_test_logs_and_fails_the_cook():
    # the autotest directories of failed tests are kept: their logs are
    # printed, and the step still ends in `false`, so the cook fails
    step = [t for _, t in runs("bison") if t.startswith("make check")]
    assert len(step) == 1
    assert "tests/testsuite.dir/*/testsuite.log" in step[0]
    assert step[0].rstrip().endswith("false; }")


# ---- glibc (task 13.2, part B) ----

LOADER = "/usr/lib/ld-linux-aarch64.so.1"


def calls_of(name, action):
    return [(a, k) for n, a, k in recorded(name)[2] if n == action]


def only_run(mark, name="glibc"):
    """The one r.Run of NAME's setup() that holds MARK."""
    found = [t for _, t in runs(name) if mark in t]
    assert len(found) == 1, mark
    return found[0]


def test_glibc_configures_and_builds_out_of_tree():
    assert not calls_of("glibc", "Configure")
    conf = only_run("../configure")
    assert conf.startswith("mkdir build && cd build && ")
    # a failed configure shows why
    assert "cat config.log; false" in conf
    make = calls_of("glibc", "Make")
    assert len(make) == 1
    assert make[0][1]["dir"] == "build" and "-j" in make[0][0][0]


def test_glibc_configure_follows_fedora():
    conf = only_run("../configure")
    for flag in ("--prefix=/usr ", "--with-headers=%(includedir)s ",
                 "--enable-kernel=3.2", "--enable-bind-now",
                 "--enable-stack-protector=strong", "--enable-fortify-source",
                 "--enable-memory-tagging", "--disable-crypt",
                 "--disable-build-nscd", "--disable-nscd", "--disable-sframe",
                 "--disable-profile", "-mbranch-protection=standard"):
        assert flag in conf + " ", flag
    assert "--enable-systemtap" not in conf
    assert "_FORTIFY_SOURCE" not in conf


def test_glibc_keeps_the_default_library_and_loader_paths():
    # as Fedora: slibdir=/lib64, rtlddir=/lib and rootsbindir stay at their
    # defaults (the loader path programs name, and the tests' /sbin/ldconfig);
    # --libdir would also move the compiled locales to /usr/lib64/locale
    text = code_of(load("glibc"))
    for word in ("slibdir", "rtlddir", "rootsbindir", "sbindir=", "--libdir",
                 "configparms"):
        assert word not in text, word


def test_glibc_installs_through_the_usrmove_links_and_removes_them():
    _, macros, calls = recorded("glibc")
    install = [i for i, (n, _, _) in enumerate(calls) if n == "MakeInstall"]
    assert len(install) == 1
    assert calls[install[0]][2] == {"rootVar": "install_root", "dir": "build"}
    steps = runs("glibc")
    link = [i for i, t in steps if "ln -s usr/$d $D/$d" in t]
    clean = [(i, t) for i, t in steps if 'rm "$D/$d"' in t]
    assert len(link) == 1 and len(clean) == 1
    assert link[0] < install[0] < clean[0][0]
    for t in (only_run("ln -s usr/$d $D/$d"), clean[0][1]):
        assert "for d in bin lib lib64 sbin; do" in t
    t = clean[0][1]
    move = t.index("mv $D/usr/sbin/* $D/usr/bin/")
    assert move < t.index("rmdir $D/usr/sbin") < t.index('rm "$D/$d"')


def test_glibc_ships_fedoras_configuration_and_no_cache():
    t = only_run("ld.so.conf")
    assert "rm -f $D/usr/sbin/sln" in t
    assert "rm -rf $D/usr/share/zoneinfo" in t
    assert "echo 'include ld.so.conf.d/*.conf' > $D/etc/ld.so.conf" in t
    assert "mkdir -p $D/etc/ld.so.conf.d" in t
    assert ": > $D/etc/gai.conf" in t
    # make install's ldconfig writes both into the destdir
    assert "rm -f $D/etc/ld.so.cache $D/var/cache/ldconfig/aux-cache" in t
    # the empty directory is part of the trove
    assert (("ExcludeDirectories", (), {"exceptions":
             "%(sysconfdir)s/ld.so.conf.d"})
            in recorded("glibc")[2])


def test_glibc_keeps_the_loader_in_usr_lib():
    # without the exception FixupMultilibPaths moves it to /usr/lib64, and no
    # dynamic program starts
    got = calls_of("glibc", "FixupMultilibPaths")
    assert got == [((), {"exceptions": LOADER.replace(".", "[.]")})]


def test_glibc_drops_mtrace_and_keeps_ld_so_with_the_programs():
    assert calls_of("glibc", "Remove") == [(("%(bindir)s/mtrace",), {})]
    assert calls_of("glibc", "ComponentSpec") == [
        (("runtime", "%(bindir)s/ld[.]so"), {})]


def test_glibc_takes_no_documentation_from_the_build_tree():
    assert calls_of("glibc", "AutoDoc") == [((), {"exceptions": "/build/.*"})]


def test_glibc_allows_the_getconf_hard_links():
    assert calls_of("glibc", "LinkCount") == [
        ((), {"exceptions": ("%(bindir)s/", "%(libexecdir)s/getconf/")})]


def test_glibc_builds_only_the_c_utf8_locale_with_the_new_localedef():
    t = only_run("localedef --no-archive")
    assert "$D/usr/lib/ld-linux-aarch64.so.1 --library-path $D/usr/lib64 " in t
    assert "--prefix $D -i C -f UTF-8 C.utf8" in t
    assert "I18NPATH=$D/usr/share/i18n" in t
    assert t.count(" -i ") == 1


def test_glibc_program_check_runs_against_the_new_libc_and_asserts_2_44():
    _, _, calls = recorded("glibc")
    install = [i for i, (n, _, _) in enumerate(calls) if n == "MakeInstall"][0]
    i, t = [(i, t) for i, t in runs("glibc") if "version.c" in t
            and "sha256sum" not in t][0]
    assert i > install
    assert "D=%(destdir)s" in t
    # explicit crt files and libc of the destdir: the installed libc.so is a
    # linker script naming /lib64/libc.so.6, the capsule's
    for part in ("-nostdlib", "$L/crt1.o", "$L/crti.o", "$L/crtn.o",
                 "$L/libc.so.6", "$L/libc_nonshared.a",
                 "-isystem $D/usr/include", "-Wl,--dynamic-linker=$LD",
                 "-Wl,-rpath,$L"):
        assert part in t, part
    assert " -lc" not in t
    assert 'grep -qx "glibc 2.44" version.out' in t
    # the capsule is 2.44 too: the maps are the proof
    assert 'grep -q " $L/libc.so.6$" version.out' in t
    assert 'grep -q " $LD$" version.out' in t
    assert '! grep -Eq " /(usr/)?lib(64)?/(libc[.]so|ld-linux)" version.out' in t
    assert t.rstrip().count("&&") >= 6 and "|| true" not in t


def test_glibc_logs_the_as_ld_and_headers_it_is_built_with():
    t = only_run("-print-prog-name=as")
    for part in ("as --version", "ld --version", "-print-prog-name=ld",
                 "sha256sum /usr/include/linux/version.h", "bison --version"):
        assert part in t
    conf = only_run("../configure")
    assert [i for i, x in runs("glibc") if x == t][0] < \
        [i for i, x in runs("glibc") if x == conf][0]


def test_glibc_tests_with_fedoras_timeout_and_requires_the_directories():
    t = only_run("make -k")
    assert "TIMEOUTFACTOR=16" in t and "< /dev/null > ../check.log 2>&1;" in t
    assert re.search(r"sh \.\./check-results\.sh \.\./expected-fail\.txt "
                     r"\. \.\./check\.log [1-9]\d{3} ", t)
    for d in ("conform", "elf", "libio", "math", "malloc", "nptl", "posix", "stdio-common",
              "stdlib", "string", "localedata", "iconvdata"):
        assert " %s " % d in t + " ", d


def test_glibc_provides_the_rpm_names_of_files_it_ships():
    provides = {a[0]: a[1] for a, _ in calls_of("glibc", "Provides")}
    assert provides["rpm: rtld[GNU_HASH]"] == LOADER
    assert provides["rpm: glibc"] == "%(libdir)s/libc.so.6"
    assert provides["rpm: glibc[aarch-64]"] == "%(libdir)s/libc.so.6"
    assert provides["rpm: glibc-devel"] == "%(includedir)s/stdio.h"
    assert provides["rpm: glibc-devel[aarch-64]"] == "%(includedir)s/stdio.h"
    assert provides["rpm: ldconfig"] == "%(bindir)s/ldconfig"
    assert provides["rpm: glibc-common"] == "%(bindir)s/localedef"
    for dep, path in provides.items():
        # no Fedora release name, no version of any kind after a package name
        assert "fc45" not in dep and not re.search(r"(?<!aarch)-\d", dep), dep
        if ".so" in dep:
            soname = dep[len("rpm: "):dep.index("[64bit]")]
            assert path.endswith("/" + soname), dep


def test_glibc_soname_provides_are_checked_against_the_built_libraries():
    cls, _, calls = recorded("glibc")
    provides = [a[0] for n, a, _ in calls if n == "Provides"]
    for soname, versions in cls.soname_versions.items():
        assert "rpm: %s[64bit](%s)" % (soname, versions) in provides
        assert versions == " ".join(versions.split())
    assert set(cls.soname_versions) >= {
        "libc.so.6", "ld-linux-aarch64.so.1", "libm.so.6", "libanl.so.1",
        "libmvec.so.1", "libresolv.so.2", "libthread_db.so.1",
        "libBrokenLocale.so.1"}
    # what readelf says of each installed library must be what is provided
    t = only_run("readelf -V")
    assert "D=%(destdir)s" in t and "|| exit 1" in t
    for soname, versions in cls.soname_versions.items():
        assert "%s:%s\\n" % (soname, versions) in t.replace("\n", "\\n")


# ---- gcc (task 13.3) ----

def gcc_step(mark):
    return only_run(mark, "gcc")


def test_gcc_is_configured_out_of_tree_for_c_cxx_and_bootstrap():
    assert not calls_of("gcc", "Configure")
    conf = gcc_step("../configure") + " "
    assert conf.startswith("mkdir build && cd build && ")
    for flag in ("--build=aarch64-unknown-linux-gnu ",
                 "--host=aarch64-unknown-linux-gnu ",
                 "--target=aarch64-unknown-linux-gnu ", "--enable-bootstrap ",
                 "--enable-languages=c,c++,lto ", "--enable-shared ",
                 "--enable-threads=posix ", "--enable-checking=release ",
                 "--with-system-zlib ", "--enable-__cxa_atexit ",
                 "--disable-libunwind-exceptions ",
                 "--enable-gnu-unique-object ", "--enable-linker-build-id ",
                 "--with-gcc-major-version-only ", "--enable-initfini-array ",
                 "--disable-multilib ", "--without-isl ", "--without-zstd ",
                 "--disable-nls "):
        assert flag in conf, flag
    for flag in ("--disable-bootstrap", "--enable-default-pie",
                 "--with-build-config", "stage1-checking"):
        assert flag not in conf, flag


def test_gcc_bootstraps_and_asserts_the_comparison():
    make = calls_of("gcc", "Make")
    assert len(make) == 1 and make[0][1]["dir"] == "build"
    args = make[0][0][0]
    assert re.search(r"-j\d+ .*\bbootstrap > \.\./bootstrap\.log 2>&1 \|\| "
                     r"\{ tail [^;]*; false; \}$", args), args
    assert "profiledbootstrap" not in args and "BOOT_CFLAGS" not in args
    check = gcc_step("Comparison successful")
    steps = [s.strip() for s in check.split("&&")]
    assert 'grep "Comparing stages 2 and 3" ../bootstrap.log' in steps
    assert 'grep "Comparison successful[.]" ../bootstrap.log' in steps
    assert '! grep "Bootstrap comparison failure" ../bootstrap.log' in steps
    assert "||" not in check
    code = code_of(load("gcc"))
    assert "compare_exclusions" not in code and "do-compare" not in code


def test_gcc_stops_when_a_toolchain_capsule_is_in_the_chroot():
    step = gcc_step("toolchain capsule is in the chroot")
    assert step.startswith("conary query glibc:lib && ")
    for name in ("glibc:rpm", "glibc-common", "glibc-devel",
                 "glibc-minimal-langpack", "binutils:rpm", "gmp:rpm",
                 "mpfr:rpm", "libmpc:rpm", "kernel-headers:rpm", "gcc:rpm",
                 "cpp", "gcc-c++", "libstdc++-devel"):
        assert " %s" % name in step, name
    assert "exit 1" in step


S1 = "/localhost@warren:1-stage1/16.2.0-1-1"
STAGE1_CHROOT = {"glibc:lib": "/localhost@warren:1-stage1/2.44-1-1",
                 "gcc:runtime": S1}


@pytest.mark.parametrize("change, version, ok", [
    ({}, "16.2.0", True),
    ({"gcc:rpm": "/localhost@bootstrap:fc45-devel/16.2.1-1-1"}, "16.2.0", False),
    ({"cpp": "/localhost@bootstrap:fc45-devel/16.2.1-1-1"}, "16.2.0", False),
    ({"gcc-c++": "/localhost@bootstrap:fc45-devel/16.2.1-1-1"}, "16.2.0", False),
    ({"libstdc++-devel": "/localhost@bootstrap:fc45-devel/16.2.1-1-1"},
     "16.2.0", False),
    ({"gcc:runtime": None}, "16.2.0", False),
    ({"gcc:runtime": "/localhost@warren:1/16.2.0-1-1"}, "16.2.0", False),
    ({"gcc:runtime": "/localhost@warren:1-stage1/16.2.1-1-1"}, "16.2.0", False),
    ({}, "16.2.1", False),
], ids=["stage1", "gcc-capsule", "cpp-capsule", "g++-capsule",
        "libstdc++-devel-capsule", "no-gcc", "other-label", "other-version",
        "other-compiler-on-path"])
def test_gcc_is_built_by_the_stage1_gcc_and_no_capsule(tmp_path, change,
                                                       version, ok):
    # the two guard steps run as the cook runs them, with a conary that knows
    # the installed troves and a gcc that says its version
    troves = dict(STAGE1_CHROOT, **change)
    (tmp_path / "db").write_text("".join(
        "%s=%s\n" % (n, v) for n, v in troves.items() if v))
    for tool, body in (
            ("conary", 'for a; do last=$a; done\ngrep "^$last=" "%s"'
             % (tmp_path / "db")),
            ("gcc", "echo %s" % version)):
        f = tmp_path / tool
        f.write_text("#!/bin/sh\n%s\n" % body)
        f.chmod(0o755)
    env = dict(os.environ, PATH="%s:%s" % (tmp_path, os.environ["PATH"]))
    done = [subprocess.run(
        ["sh", "-ec", gcc_step(mark).replace("%(version)s", "16.2.0")],
        env=env, cwd=tmp_path, capture_output=True, text=True)
        for mark in ("toolchain capsule is in the chroot", "gcc.query")]
    assert all(d.returncode == 0 for d in done) == ok, [d.stdout for d in done]


def test_gcc_bounds_the_testsuite_and_requires_a_minimum_of_passes():
    step = gcc_step("check-gcc")
    limits = [int(x) for x in re.findall(r"timeout (\d+) make -k", step)]
    assert len(limits) == 2 and sum(limits) <= 2400
    assert "RUNTESTFLAGS=execute.exp" in step and "dg.exp=eh/*" in step
    # a timeout or a failed make ends the step, before the results are read
    assert re.search(r"\{ tail [^;]*testsuite\.log; false; \}; \} && "
                     r"sh \.\./check-results\.sh ", step)
    floors = dict(re.findall(r"\b(gcc|g\+\+):(\d+)\b", step))
    assert int(floors["gcc"]) >= 10000 and int(floors["g++"]) >= 500
    assert '[ "$n" -ge ${s#*:} ] || { ' in step and "exit 1; }; done" in step


def test_gcc_check_results_is_the_file_of_binutils():
    def read(name):
        with open(os.path.join(HERE, "recipes", name, "check-results.sh")) as f:
            return f.read()
    assert read("gcc") == read("binutils")


def test_gcc_strips_libexec_and_keeps_its_private_directory():
    _, macros, calls = recorded("gcc")
    # the absent eu-strip would be skipped without an error
    assert macros.strip == "strip -g"
    strip = gcc_step("-exec strip")
    assert "%(destdir)s%(libexecdir)s/gcc " in strip
    assert "-exec strip -g {} +" in strip
    fix = calls_of("gcc", "FixupMultilibPaths")
    assert fix == [((), {"exceptions": "%(prefix)s/lib/gcc/"})]


def component_of(path):
    """The component the recipe's ComponentSpec calls give PATH, first match;
    a filter ending in / is a directory, others are anchored, as Conary's."""
    dirs = {"libdir": "/usr/lib64", "prefix": "/usr", "gccmajor": "16",
            "includedir": "/usr/include", "bindir": "/usr/bin",
            "libexecdir": "/usr/libexec"}
    for args, _ in calls_of("gcc", "ComponentSpec"):
        for rx in args[1:]:
            rx = rx % dirs
            if re.match(rx + ("" if rx.endswith("/") else "$"), path):
                return args[0]
    return None


G = "/usr/lib/gcc/aarch64-unknown-linux-gnu/16"


@pytest.mark.parametrize("component, path", [
    ("lib", "/usr/lib64/libgcc_s.so.1"),
    ("lib", "/usr/lib64/libstdc++.so.6"),
    ("lib", "/usr/lib64/libstdc++.so.6.0.35"),
    ("lib", "/usr/lib64/libasan.so.8.0.0"),
    ("lib", "/usr/lib64/libubsan.so.1"),
    ("lib", "/usr/lib64/libgomp.so.1.0.0"),
    ("devellib", "/usr/lib64/libgcc_s.so"),
    ("devellib", "/usr/lib64/libstdc++.so"),
    ("devellib", "/usr/lib64/libstdc++.a"),
    ("devellib", "/usr/lib64/libasan_preinit.o"),
    ("devellib", "/usr/lib64/libgomp.spec"),
    ("devellib", "/usr/lib64/libstdc++.modules.json"),
    ("runtime", G + "/plugin/gtype.state"),
    ("devel", G + "/plugin/include/tree.h"),
    ("devellib", G + "/libgcc.a"),
    ("runtime", G + "/crtbeginS.o"),
    ("runtime", "/usr/bin/gcc"),
    ("runtime", "/usr/libexec/gcc/aarch64-unknown-linux-gnu/16/cc1plus"),
    ("runtime", "/usr/libexec/gcc/aarch64-unknown-linux-gnu/16/liblto_plugin.so"),
    ("runtime", "/usr/lib/cpp"),
    ("devel", G + "/include/stddef.h"),
    ("devel", "/usr/include/c++/16/iostream"),
])
def test_gcc_components(component, path):
    assert component_of(path) == component


def test_gcc_runtime_requires_what_a_link_needs_and_lib_nothing():
    got = calls_of("gcc", "Requires")
    assert {a[1] for a, _ in got} == {"%(bindir)s/gcc"}
    assert {a[0] for a, _ in got} == {
        "gcc:devel", "gcc:devellib", "gcc:lib", "binutils:runtime",
        "glibc:devel", "glibc:devellib", "kernel-headers:devel"}
    assert component_of("/usr/bin/gcc") == "runtime"


def test_gcc_links_cc_and_the_old_cpp_path():
    links = {a for a, _ in calls_of("gcc", "Symlink")}
    assert ("gcc", "%(bindir)s/cc") in links
    assert ("../bin/cpp", "%(prefix)s/lib/cpp") in links


def test_gcc_provides_the_rpm_names_without_a_fedora_version():
    deps = {a[0] for a, _ in calls_of("gcc", "Provides")}
    for name in ("gcc", "cpp", "libgcc", "libgomp", "libatomic", "libasan",
                 "libubsan"):
        assert "rpm: %s" % name in deps and "rpm: %s[aarch-64]" % name in deps
    for so in ("libasan.so.8", "libubsan.so.1"):
        assert "rpm: %s[64bit]" % so in deps
    versions = class_of(load("gcc"))
    for so, v in attr(versions, "soname_versions").items():
        assert "rpm: %s[64bit]%s" % (so, "(%s)" % v if v else "") in deps
    # conary's parser refuses a '+' in an rpm: name (the cook dies in the
    # policy, after the bootstrap)
    assert not [d for d in deps if "+" in d]
    for so, first in (("libgcc_s.so.1", "GCC_"), ("libgomp.so.1", "GOACC_"),
                      ("libatomic.so.1", "LIBATOMIC_")):
        assert [d for d in deps if d.startswith("rpm: %s[64bit](%s" % (so, first))]
    for d in deps:
        assert d.startswith("rpm: ")
        assert "fc45" not in d and "fc4" not in d, d
        assert not re.search(r"-\d+\.\d+\.\d+", d), d


def test_gcc_compares_the_provided_symbol_versions_with_readelf(tmp_path):
    # the step is run as the cook runs it, with a readelf that prints the
    # fake library it is given
    versions = attr(class_of(load("gcc")), "soname_versions")
    libdir = tmp_path / "dest" / "usr" / "lib64"
    libdir.mkdir(parents=True)
    fake = tmp_path / "bin" / "readelf"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\ncat "$2"\n')
    fake.chmod(0o755)
    step = (gcc_step("readelf -V")
            .replace("%(destdir)s", str(tmp_path / "dest"))
            .replace("%(libdir)s", "/usr/lib64"))
    env = dict(os.environ,
               PATH="%s:%s" % (fake.parent, os.environ["PATH"]))

    def write(so, names):
        (libdir / so).write_text("".join(
            "  0x001c:   Rev: 1  Name: %s\n" % n for n in [so] + names))

    def check():
        return subprocess.run(["sh", "-ec", step], env=env,
                              capture_output=True, text=True)

    for so, want in versions.items():
        write(so, want.split())
    good = check()
    assert good.returncode == 0, good.stdout + good.stderr
    assert "provision of" not in good.stdout
    # every library, not only the last of the loop
    for so, want in versions.items():
        write(so, want.split() + ["WRONG_1.0"])
        wrong = check()
        assert wrong.returncode != 0, so
        assert "provision of %s says" % so in wrong.stdout
        (libdir / so).unlink()
        assert check().returncode != 0, so
        write(so, want.split())


def test_gcc_program_checks_use_the_installed_compiler_and_libraries():
    _, _, calls = recorded("gcc")
    install = [i for i, (n, _, _) in enumerate(calls) if n == "MakeInstall"]
    step = gcc_step("hello-cc.out")
    at = [i for i, t in runs("gcc") if t == step]
    assert install[0] < at[0]
    assert step.startswith("D=$(realpath %(destdir)s) && ")
    assert "export LD_LIBRARY_PATH=$D%(libdir)s" in step
    assert "G=$D%(bindir)s/gcc && X=$D%(bindir)s/g++" in step
    for part in ("case $cc1 in $D%(libexecdir)s/gcc/*)",
                 "case $cc1plus in $D%(libexecdir)s/gcc/*)",
                 'grep -qx "$D%(includedir)s/c++/16" dirs.txt',
                 '! grep -q "^%(includedir)s/c++" dirs.txt',
                 "$G -v -o hello-c hello.c", "$X -v -o hello-cc hello.cc",
                 "./hello-c && ./hello-cc > hello-cc.out",
                 'grep -q " $D%(libdir)s/libstdc++[.]so[.]6" hello-cc.out',
                 'grep -q " $D%(libdir)s/libgcc_s[.]so[.]1" hello-cc.out'):
        assert part in step, part
    # only the installed drivers, never the capsule gcc or g++ of the PATH
    assert not re.search(r"(?<![$/\w-])(gcc|g\+\+) -", step)
    assert "-static" not in step


def test_gcc_hello_programs_throw_and_use_a_container():
    with open(os.path.join(HERE, "recipes", "gcc", "hello.cc")) as f:
        cc = f.read()
    for part in ("<iostream>", "std::vector", "throw ", "catch (",
                 "/proc/self/maps"):
        assert part in cc, part


def test_gcc_autodoc_exceptions_are_a_list():
    # conary reads a tuple as (path regex, mode): the cook then dies in the
    # policy, after the whole bootstrap
    (_, kwargs), = calls_of("gcc", "AutoDoc")
    assert isinstance(kwargs["exceptions"], list)
    # everything below the top of the tree, the build directory included
    assert "/[^/]+/.*" in kwargs["exceptions"]


def test_gcc_ships_the_licence_texts():
    (args, _), = calls_of("gcc", "Doc")
    assert set(args) == {"COPYING3", "COPYING.RUNTIME", "COPYING.LIB",
                         "COPYING3.LIB"}


# ---- branch protection: BTI, PAC and GCS (task 16.1) ----

def step_index(name, mark):
    found = [i for i, (n, a, _) in enumerate(recorded(name)[2])
             if n == "Run" and mark in a[0] and "sha256sum" not in a[0]]
    assert len(found) == 1, mark
    return found[0]


def actions(name, action):
    return [i for i, (n, _, _) in enumerate(recorded(name)[2]) if n == action]


@pytest.mark.parametrize("name", REBUILT)
def test_every_installed_elf_file_is_checked_for_bti_pac_and_gcs(name):
    at = step_index(name, "check-branch-protection.sh %(destdir)s")
    # after the last step that adds or removes a file of the destdir
    assert at > max(actions(name, "MakeInstall") + actions(name, "Remove"))
    step = recorded(name)[2][at][1][0]
    # nothing after the script hides its exit status: a failure may only add
    # what names the unmarked inputs, and still ends the step
    assert re.fullmatch(r"sh check-branch-protection\.sh %\(destdir\)s"
                        r"( branch-protection-exceptions\.txt)?"
                        r"( \|\| \{ find [^;|]*; false; \})?", step)


def run_step(tmp_path, step, tools, **macros):
    """The r.Run step STEP as the cook runs it, in TMP_PATH, with the fake
    TOOLS (name -> sh body) first on PATH and the macros replaced."""
    for k, v in macros.items():
        step = step.replace("%%(%s)s" % k, str(v))
    bin = tmp_path / "bin"
    bin.mkdir(exist_ok=True)
    for tool, body in tools.items():
        (bin / tool).write_text("#!/bin/sh\n%s\n" % body)
        (bin / tool).chmod(0o755)
    return subprocess.run(
        ["sh", "-ec", step], cwd=tmp_path, capture_output=True, text=True,
        stdin=subprocess.DEVNULL, timeout=60,
        env=dict(os.environ, PATH="%s:%s" % (bin, os.environ["PATH"])))


def test_gcc_target_libraries_and_programs_default_to_branch_protection():
    conf = gcc_step("../configure").split()
    assert "--enable-standard-branch-protection" in conf
    # and no flag that would force the marking on unmarked code
    for name in REBUILT:
        assert "force-bti" not in code_of(load(name))
        assert "-z,gcs=always" not in code_of(load(name))


def test_gcc_checks_the_objects_every_link_takes_in():
    step = gcc_step("--objects %(destdir)s")
    d = "%(destdir)s%(prefix)s/lib/gcc/*/*/"
    assert step == "sh check-branch-protection.sh --objects " + " ".join(
        d + f for f in ("libgcc.a", "libgcc_eh.a", "crtbegin*.o",
                        "crtend*.o", "crtfastmath.o"))
    assert step_index("gcc", "--objects %(destdir)s") > max(
        actions("gcc", "MakeInstall") + actions("gcc", "Remove"))


def test_gcc_checks_the_marking_of_programs_the_installed_compiler_links():
    step = gcc_step("hello-cc.out")
    # linked without any -mbranch-protection option, then checked
    assert "-mbranch-protection" not in step
    assert ("mkdir hello-marks && cp hello-c hello-cc hello-marks/ && "
            "sh check-branch-protection.sh hello-marks") in step
    assert step.index("-o hello-cc hello.cc") < step.index("mkdir hello-marks")


BTI_YES = "checking if toolchain is enabled to support BTI... yes"
GCS_YES = "checking if toolchain is enabled to support GCS... yes"


@pytest.mark.parametrize("said, status, ok", [
    ([BTI_YES, GCS_YES], 0, True),
    ([BTI_YES.replace("yes", "no"), GCS_YES], 0, False),
    ([BTI_YES, GCS_YES.replace("yes", "no")], 0, False),
    ([BTI_YES], 0, False),
    ([BTI_YES, GCS_YES], 1, False)],
    ids=["yes", "no-bti", "no-gcs", "not-asked", "configure-failed"])
def test_glibc_fails_unless_configure_finds_bti_and_gcs(tmp_path, said, status,
                                                        ok):
    configure = tmp_path / "configure"
    configure.write_text("#!/bin/sh\n%s\nexit %d\n" % (
        "\n".join("echo '%s'" % l for l in said), status))
    configure.chmod(0o755)
    (tmp_path / "config.log").write_text("the config log\n")
    r = run_step(tmp_path, glibc_configure_step(), {},
                 includedir="/usr/include")
    assert (r.returncode == 0) == ok, r.stdout + r.stderr
    # configure's output is in the build log either way
    assert BTI_YES[:40] in r.stdout


def glibc_configure_step():
    return only_run("../configure", "glibc")


ARM64_FEATURES = ["__ARM_FEATURE_BTI_DEFAULT 1", "__ARM_FEATURE_PAC_DEFAULT 1",
                  "__ARM_FEATURE_GCS_DEFAULT 1", "__ELF__ 1"]


def gmp_features(tmp_path, predefined):
    (tmp_path / "Makefile").write_text("CC = x\nCFLAGS = -O2 -pipe\n")
    (tmp_path / "config.m4").write_text("include_mpn(<arm64/arm64-defs.m4>)\n")
    fake = 'echo "$*" >> gcc.args\n' + "".join(
        "echo '#define %s'\n" % d for d in predefined)
    return run_step(tmp_path, only_run("arm64-features.m4", "gmp"),
                    {"gcc": fake})


def test_gmp_defines_the_features_of_the_compiler_before_config_m4(tmp_path):
    r = gmp_features(tmp_path, ARM64_FEATURES)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = (tmp_path / "config.m4").read_text().splitlines()
    # before the include: after it, arm64-defs.m4 has already decided
    assert sorted(lines[:4]) == [
        "define(ARM64_ELF, 1)dnl", "define(ARM64_FEATURE_BTI_DEFAULT, 1)dnl",
        "define(ARM64_FEATURE_GCS_DEFAULT, 1)dnl",
        "define(ARM64_FEATURE_PAC_DEFAULT, 1)dnl"]
    assert lines[4:] == ["include_mpn(<arm64/arm64-defs.m4>)"]
    # asked of the compiler with the CFLAGS the build uses
    assert "-O2 -pipe -dM -E" in (tmp_path / "gcc.args").read_text()


@pytest.mark.parametrize("lacking", range(4), ids=["bti", "pac", "gcs", "elf"])
def test_gmp_fails_when_the_compiler_lacks_a_feature(tmp_path, lacking):
    have = [d for i, d in enumerate(ARM64_FEATURES) if i != lacking]
    r = gmp_features(tmp_path, have)
    assert r.returncode != 0, r.stdout
    assert (tmp_path / "config.m4").read_text().count("define(") == 0


def test_gmp_patches_and_defines_before_it_builds():
    _, _, calls = recorded("gmp")
    runs_ = runs("gmp")
    extract = [i for i, t in runs_ if t.startswith("tar -x")][0]
    patch = [i for i, t in runs_ if t == "patch -p1 -i gmp-arm64-bti.patch"]
    conf = actions("gmp", "Configure")[0]
    make = actions("gmp", "Make")[0]
    assert len(patch) == 1 and extract < patch[0] < conf
    assert conf < step_index("gmp", "arm64-features.m4") < make
    assert make < step_index("gmp", "no landing pad") < actions("gmp", "MakeInstall")[0]
    assert "patch" in attr(class_of(load("gmp")), "buildRequires")


def test_gmp_patch_records_its_origin_and_licence_and_sets_the_gcs_bit():
    with open(os.path.join(HERE, "recipes", "gmp", "gmp-arm64-bti.patch")) as f:
        text = f.read()
    header = text[:text.index("\n--- a/")]
    for part in ("Bill Roberts", "gmp-devel-arm64-pac-bti.patch",
                 "31c0c024883dd7f4bc3d86281be802993a131ef0",
                 "fedb2a9b3aa7ec2f1c2b6c579393b529bffe009d41bf68a41e990710c4333da1",
                 "LGPL version 3 or later", "GNU GPL\nversion 2 or later"):
        assert part in header, part
    changed = re.findall(r"(?m)^\+\+\+ b/(\S+)", text)
    assert changed == ["mpn/arm64/arm64-defs.m4", "mpn/arm64/divrem_1.asm"]
    assert "ARM64_FEATURE_GCS_DEFAULT, `1'" in text
    assert "indir(`GNU_PROPERTY_AARCH64_GCS'));" in text


def objdump_of(*entries):
    """What objdump -d --no-show-raw-insn says of an object with those
    (function, first instruction) pairs."""
    return "".join("printf '%%s\\n' '' '0000000000000000 <%s>:' "
                   "'   0:\t%s' '   4:\tret'\n" % e for e in entries)


@pytest.mark.parametrize("entries, ok", [
    ([("__gmpn_add_n", "bti\tc")], True),
    ([("__gmpn_divrem_1", "paciasp")], True),
    ([("__gmpn_add_nc", "bti\tc"), ("__gmpn_add_n", "mov\tx4, xzr")], False),
    ([("__gmpn_add_n", "bti\tj")], False),
    ([], False)], ids=["bti-c", "paciasp", "second-without", "bti-j", "empty"])
def test_gmp_fails_unless_every_assembly_entry_has_a_landing_pad(tmp_path,
                                                                 entries, ok):
    (tmp_path / "mpn" / ".libs").mkdir(parents=True)
    (tmp_path / "mpn" / "add_n.asm").write_text("x\n")
    (tmp_path / "mpn" / ".libs" / "add_n.o").write_text("x\n")
    r = run_step(tmp_path, only_run("no landing pad", "gmp"),
                 {"objdump": objdump_of(*entries) or ":"})
    assert (r.returncode == 0) == ok, r.stdout + r.stderr


def test_gmp_landing_pad_check_fails_without_assembly_objects(tmp_path):
    (tmp_path / "mpn").mkdir()
    r = run_step(tmp_path, only_run("no landing pad", "gmp"),
                 {"objdump": "exit 1"})
    assert r.returncode != 0


def test_gcc_names_exactly_the_two_unmarked_libraries_with_their_reason():
    step = recorded("gcc")[2][step_index("gcc", "sh check-branch-protection.sh "
                                                "%(destdir)s")][1][0]
    assert step.startswith(
        "sh check-branch-protection.sh %(destdir)s " + EXCEPTIONS + " || { ")
    with open(os.path.join(HERE, "recipes", "gcc", EXCEPTIONS)) as f:
        rows = [l.split("\t") for l in f.read().splitlines()
                if l and not l.startswith("#")]
    assert [(p, m) for p, m, _ in rows] == [
        ("/usr/lib64/libhwasan.so.0.0.0", "BTI PAC GCS"),
        ("/usr/lib64/libitm.so.1.0.0", "GCS")]
    assert "hwasan_setjmp_x86_64.o" in rows[0][2] and "sjlj.S" in rows[1][2]
    # and no other recipe needs one
    for name in REBUILT:
        if name != "gcc":
            assert EXCEPTIONS not in code_of(load(name))
