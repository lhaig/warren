"""recipes/{m4,gmp,mpfr,libmpc,tcl,expect,dejagnu,binutils}/*.recipe: the
pinned sources and the builds of the stage-1 toolchain (tasks 12.4 and 13.1).
One table, one test per rule; PROFILE says where a package differs."""
import hashlib
import os
import re
import shutil
import subprocess

import pytest

from recipe_ast import (attr, checksum_before_extraction, class_of, code_of,
                        recorded_setup, source_urls)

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
}
NAMES = list(PINNED)
NEW = ["tcl", "expect", "dejagnu", "binutils"]

# Where a package differs from the libraries (m4, gmp, mpfr, libmpc):
#   fedora   dist-git commit of the Fedora patches and (file, SHA-256, -p level)
#            of each, in the order applied; the commit is pinned, not a branch
#   local    the other files of recipes/NAME, added as sources
#   check    text of the step that runs the package's own tests, which are
#            not `make check` (and what it runs before the install)
#   static   True when the package has no --disable-static
FEDORA = "https://src.fedoraproject.org/rpms/%s/raw/%%(fedora_commit)s/f/%s"
PROFILE = {
    "m4": {"static": True},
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
        "local": ["check-results.sh", "expected-fail.txt", "hello.c", "hello.s"],
        "check": "check-gas check-ld check-binutils", "static": True},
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
    got = [macros.format(a[0]) for n, a, _ in calls if n == "addSource"]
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


def test_gmp_provides_the_rpm_name_capsules_require():
    # python3-pycryptodomex requires rpm: gmp[aarch-64]; without this the gmp
    # capsule is pulled into the chroot next to the source gmp
    code = code_of(load("gmp"))
    assert "r.Provides('rpm: gmp[aarch-64]', '%(libdir)s/libgmp.so.10.5.0')" in code


# ---- tcl, expect, dejagnu, binutils (task 13.1) ----

PATCHED = [n for n in NEW if prof(n, "fedora")]
LOCAL = [n for n in NEW if prof(n, "local")]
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
        if name == "binutils":
            assert re.match(r"(FAIL|XPASS|UNRESOLVED|ERROR): \S", test), test
    assert len(names) == len(set(names))
    assert len(names) <= 30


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


def test_binutils_needs_the_testsuite_and_still_the_capsule_binutils():
    reqs = attr(class_of(load("binutils")), "buildRequires")
    for c in ("dejagnu:runtime", "expect:runtime", "tcl:runtime", "tcl:lib"):
        assert c in reqs
    # the bare name is the fc45-devel capsule: the as and ld its gcc needs to
    # build this package
    assert "binutils" in reqs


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
