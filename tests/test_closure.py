"""Offline tests for closure.py: synthetic package records, no network."""
import pytest
import rpm

import closure
from closure import Package

RPMLIB = {"rpmlib(Foo)": "4.0-1", "rpmlib(CompressedFileNames)": "3.0.4-1"}


def unsatisfied(pkgs, rpmlib=None):
    return closure.check(pkgs, RPMLIB if rpmlib is None else rpmlib)


def reqs(*names):
    return [(n, 0, "") for n in names]


# ---- plain names -----------------------------------------------------------

def test_plain_name_satisfied_and_missing():
    a = Package.make("a", requires=["b"])
    assert unsatisfied([a, Package.make("b")]) == []
    assert [(u.package, u.requirement) for u in unsatisfied([a])] == [
        ("a-0:1.0-1.aarch64", "b")]


def test_package_satisfies_its_own_requires():
    assert unsatisfied([Package.make("a", requires=["a = 1.0-1", "a"])]) == []


# ---- versioned -------------------------------------------------------------

VERSIONED = [
    # requirement, provider (epoch, version, release), expected satisfied
    ("b >= 1.0", (1, "0.5", "1"), True),       # epoch beats version
    ("b >= 1.0", (0, "0.5", "1"), False),
    ("b >= 2", (0, "1.9", "1"), False),
    ("b = 1.0", (0, "1.0", "3"), True),        # no release in req: any release
    ("b = 1.0-3", (0, "1.0", "4"), False),
    ("b = 1.0-3", (0, "1.0", "3"), True),
    ("b = 1:1.0", (0, "1.0", "1"), False),     # epoch differs
    ("b = 1:1.0", (1, "1.0", "1"), True),
    ("b < 2.0-1", (0, "2.0", "2"), False),
    ("b < 2.0-2", (0, "2.0", "1"), True),
    ("b < 2.0", (0, "2.0", "1"), False),       # 2.0 vs 2.0-1: equal, not less
    ("b > 1.0-1", (0, "1.0", "1"), False),
    ("b > 1.0-1", (0, "1.0", "2"), True),
    ("b <= 1.0", (0, "1.0", "5"), True),
    ("b >= 1.0~rc1", (0, "1.0", "1"), True),   # tilde sorts before release
    ("b < 1.0", (0, "1.0~rc1", "1"), True),
]


@pytest.mark.parametrize("req,evr,expected", VERSIONED)
def test_versioned(req, evr, expected):
    epoch, version, release = evr
    pkgs = [Package.make("a", requires=[req]),
            Package.make("b", epoch=epoch, version=version, release=release)]
    assert (unsatisfied(pkgs) == []) is expected


def test_versioned_virtual_provides():
    def run(req, provides):
        return unsatisfied([Package.make("a", requires=[req]),
                            Package.make("b", provides=provides)]) == []
    assert run("virt >= 1.5", ["virt = 2.0"])
    assert not run("virt >= 3", ["virt = 2.0"])
    # rpm semantics: an unversioned provide satisfies any version range.
    assert run("virt >= 5", ["virt"])


# ---- file requirements -----------------------------------------------------

FILES = [
    ("/usr/bin/foo", dict(files=["/usr/bin/foo"]), True),
    ("/usr/bin/foo", dict(files=["/usr/bin/foo2"]), False),
    ("/bin/sh", dict(provides=["/bin/sh"]), True),     # path-shaped provide
    ("/bin/foo", dict(files=["/usr/bin/foo"]), False),  # no symlink resolution
]


@pytest.mark.parametrize("req,kwargs,expected", FILES)
def test_file_requirement(req, kwargs, expected):
    pkgs = [Package.make("a", requires=[req]), Package.make("b", **kwargs)]
    assert (unsatisfied(pkgs) == []) is expected


# ---- rich dependencies -----------------------------------------------------

def rich_world(extra=()):
    """b and c are present; x and y are not; extras are added verbatim."""
    return [Package.make("b"), Package.make("c")] + list(extra)


RICH = [
    ("(b and c)", True), ("(b and x)", False), ("(x and c)", False),
    ("(b or x)", True), ("(x or c)", True), ("(x or y)", False),
    ("(b and c and x)", False), ("(x or y or c)", True),
    # if: A if B == B false, or A
    ("(x if b)", False), ("(x if y)", True), ("(b if x)", True),
    ("(b if c)", True),
    # if/else: B ? A : C
    ("(x if y else b)", True), ("(b if y else x)", False),
    ("(b if c else x)", True), ("(x if c else b)", False),
    # unless: A unless B == B true, or A
    ("(x unless b)", True), ("(x unless y)", False), ("(b unless y)", True),
    ("(b unless c)", True),
    # unless/else: B ? C : A
    ("(x unless b else c)", True), ("(x unless b else y)", False),
    ("(b unless y else x)", True), ("(x unless y else b)", False),
    # nesting and versions
    ("((b and c) or x)", True), ("(x or (y and b))", False),
    ("(b and (c or x) and (x if y))", True), ("((x or y) if b)", False),
    ("((b and c) if (c or x))", True), ("(b >= 1.0 and c < 2.0)", True),
    ("(b >= 5 or c >= 5)", False), ("(b >= 5 or c = 1.0-1)", True),
    ("(libx.so.1()(64bit) and b)", False),
]


@pytest.mark.parametrize("req,expected", RICH)
def test_rich_boolean(req, expected):
    pkgs = rich_world([Package.make("a", requires=[req])])
    assert (unsatisfied(pkgs) == []) is expected, req


def test_rich_operand_with_parens_in_name():
    pkgs = rich_world([Package.make("a", requires=["(libx.so.1()(64bit) and b)"]),
                       Package.make("lx", provides=["libx.so.1()(64bit)"])])
    assert unsatisfied(pkgs) == []


WITH = [
    # providers, requirement, expected
    ([("w", ["capa = 1.0", "capb"])], "(capa with capb)", True),
    ([("p1", ["capa"]), ("p2", ["capb"])], "(capa with capb)", False),
    ([("p1", ["capa"]), ("p2", ["capb"])], "(capa without capb)", True),
    ([("w", ["capa", "capb"])], "(capa without capb)", False),
    ([("w", ["capa", "capb"]), ("p1", ["capa"])], "(capa without capb)", True),
    ([("w", ["capa = 1.0"])], "(capa >= 1.0 with capa < 2.0)", True),
    ([("w", ["capa = 1.0"])], "(capa >= 1.0 with capa < 1.0)", False),
    ([("w", ["capa", "capb"])], "((capa with capb) and (capa without x))", True),
]


@pytest.mark.parametrize("providers,req,expected", WITH)
def test_rich_with_without(providers, req, expected):
    pkgs = [Package.make(n, provides=p) for n, p in providers]
    pkgs.append(Package.make("a", requires=[req]))
    assert (unsatisfied(pkgs) == []) is expected, req


@pytest.mark.parametrize("req", ["(b and", "(b xor c)", "()", "(b and c))",
                                 "(b if)"])
def test_unparseable_rich_dep_is_reported(req):
    out = unsatisfied(rich_world([Package.make("a", requires=[req])]))
    assert len(out) == 1
    assert out[0].package == "a-0:1.0-1.aarch64"
    assert out[0].requirement == req


# ---- rpmlib and missingok --------------------------------------------------

RPMLIB_CASES = [
    ("rpmlib(Foo) <= 4.0-1", True),
    ("rpmlib(Foo) <= 3.0", False),      # needs a newer rpm than provided
    ("rpmlib(Bar) <= 1.0", False),      # feature absent
    ("rpmlib(Bar)", False),
    ("rpmlib(Foo)", True),
]


@pytest.mark.parametrize("req,expected", RPMLIB_CASES)
def test_rpmlib(req, expected):
    pkgs = [Package.make("a", requires=[req])]
    assert (unsatisfied(pkgs) == []) is expected


def test_rpmlib_is_not_satisfied_by_a_package_provide():
    # Only rpm itself provides rpmlib(); a package claiming it does not count.
    pkgs = [Package.make("a", requires=["rpmlib(Bar)"]),
            Package.make("b", provides=["rpmlib(Bar)"])]
    assert len(unsatisfied(pkgs)) == 1


def test_real_rpmlib_features_from_showrc():
    feats = closure.rpmlib_features()
    assert feats["rpmlib(CompressedFileNames)"] == "3.0.4-1"
    assert all(k.startswith("rpmlib(") for k in feats)


def test_missingok_is_skipped_but_plain_is_not():
    a = Package.make("a", requires=[("x", rpm.RPMSENSE_MISSINGOK, "")])
    assert unsatisfied([a]) == []
    a = Package.make("a", requires=[("x", 0, "")])
    assert len(unsatisfied([a])) == 1


# ---- conflicts (rpm's ts.check() reports these too) ---------------------------

CONFLICTS = [
    # conflict declared by a, provider b (version, extra provides), conflicts?
    ("b", ("1.0", []), True),
    ("c", ("1.0", []), False),
    ("b < 2", ("1.0", []), True),
    ("b < 2", ("3.0", []), False),
    ("virt", ("1.0", ["virt"]), True),
    ("virt >= 2", ("1.0", ["virt = 1.5"]), False),
]


@pytest.mark.parametrize("conflict,provider,expected", CONFLICTS)
def test_conflicts(conflict, provider, expected):
    version, provides = provider
    a = Package.make("a", conflicts=[conflict])
    b = Package.make("b", version=version, provides=provides)
    out = closure.conflicts([a, b])
    assert bool(out) is expected
    if expected:
        assert out[0].package == "a-0:1.0-1.aarch64"
        assert "conflicts" in out[0].requirement and "b-0:" in out[0].requirement


def test_package_does_not_conflict_with_itself():
    a = Package.make("a", conflicts=["a"], provides=["virt"])
    assert closure.conflicts([a]) == []


def test_conflict_found_in_real_rpms_and_by_oracle(tiny_rpms):
    d = tiny_rpms(["a", "b"], conflicts={"a": ["b"]})
    assert len(closure.conflicts(closure.load_packages(d))) == 1
    assert len(closure.rpm_check(d)) >= 1


def test_cli_check_reports_conflicts(tiny_rpms):
    import subprocess
    import sys
    d = tiny_rpms(["a", "b"], conflicts={"a": ["b"]})
    r = subprocess.run([sys.executable, closure.__file__, "check", str(d),
                        "--oracle"], capture_output=True, text=True)
    assert r.returncode == 1
    assert "a-0:1.0-1.noarch: conflicts with b-0:1.0-1.noarch" in r.stdout


# ---- report ---------------------------------------------------------------

def test_broken_set_report_names_package_and_requirement():
    pkgs = [Package.make("a", epoch=2, requires=["gone >= 1", "b"]),
            Package.make("b", requires=["(nope if b)", "(x or y)"])]
    out = unsatisfied(pkgs)
    lines = sorted(closure.format_unsatisfied(out))
    # (nope if b): b is in the set, so nope is required and missing
    assert lines == ["a-2:1.0-1.aarch64: gone >= 1",
                     "b-0:1.0-1.aarch64: (nope if b)",
                     "b-0:1.0-1.aarch64: (x or y)"]


def test_cli_check_exit_codes_and_listing(tmp_path, tiny_rpms):
    import subprocess
    import sys
    good = tiny_rpms(["a", "b"], requires={"a": ["b"]})
    r = subprocess.run([sys.executable, closure.__file__, "check", str(good)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    bad = tiny_rpms(["a"], requires={"a": ["b"]})
    r = subprocess.run([sys.executable, closure.__file__, "check", str(bad)],
                       capture_output=True, text=True)
    assert r.returncode == 1
    assert "a-0:1.0-1.noarch: b" in r.stdout


# ---- real headers: loader and the rpm oracle --------------------------------

def test_loader_reads_headers_and_agrees_with_rpm_oracle(tiny_rpms):
    d = tiny_rpms(["a", "b", "c"], requires={
        "a": ["b >= 1.0", "(c if b)", "/usr/share/b/b.txt"], "b": ["c"]})
    pkgs = closure.load_packages(d)
    assert [p.name for p in pkgs] == ["a", "b", "c"]
    assert closure.check(pkgs) == []
    assert closure.rpm_check(d) == []


def test_oracle_and_checker_agree_on_a_broken_set(tiny_rpms):
    d = tiny_rpms(["a"], requires={"a": ["b >= 1.0", "(c or d)"]})
    mine = {(u.package, u.requirement) for u in closure.check(
        closure.load_packages(d))}
    assert mine == {("a-0:1.0-1.noarch", "b >= 1.0"),
                    ("a-0:1.0-1.noarch", "(c or d)")}
    theirs = closure.rpm_check(d)
    assert len(theirs) >= 1 and any("b" in t for t in theirs)


def test_loader_reports_the_epoch_in_the_nevra(tiny_rpms):
    d = tiny_rpms(["a"], requires={"a": ["b"]}, epochs={"a": 4})
    [pkg] = closure.load_packages(d)
    assert pkg.epoch == 4
    [u] = closure.check([pkg])
    assert u.package == "a-4:1.0-1.noarch"

# ---- set-level assertions ---------------------------------------------------

def test_forbidden_dnf_packages():
    pkgs = [Package.make(n) for n in ("bash", "dnf5", "libdnf5", "dnf")]
    assert closure.forbidden(pkgs) == ["dnf", "dnf5", "libdnf5"]
    assert closure.forbidden([Package.make("bash")]) == []
    for name in ("python3-libdnf5", "dnf-data"):
        assert closure.forbidden([Package.make(name)]) == [name]


def test_duplicate_names_and_arches():
    pkgs = [Package.make("a"), Package.make("a", version="2.0"),
            Package.make("b", arch="x86_64"), Package.make("c", arch="noarch")]
    msgs = closure.set_problems(pkgs)
    assert any("duplicate" in m and "a" in m for m in msgs)
    assert any("arch" in m and "b" in m for m in msgs)
    assert not any("c-" in m for m in msgs)


def test_roots_present_by_name_or_virtual_provide():
    pkgs = [Package.make("bash"), Package.make("real", provides=["virt"])]
    assert closure.missing_roots(pkgs, ["bash", "virt"]) == []
    assert closure.missing_roots(pkgs, ["bash", "nothing"]) == ["nothing"]


@pytest.mark.parametrize("line,ok", [
    ("kernel-core", True), ("python3-pycryptodomex", True), ("gcc-c++", True),
    ("bad name", False), ("a;b", False), ("$(x)", False), ("-rf", False),
    ("a/b", False), ("a\tb", False),
])
def test_root_name_validation(line, ok):
    if ok:
        assert closure.parse_roots([line]) == [line]
    else:
        with pytest.raises(ValueError):
            closure.parse_roots([line])


def test_parse_roots_comments_blank_and_dnf_rejected():
    assert closure.parse_roots(["# c", "", "  bash  # why", "sudo"]) == [
        "bash", "sudo"]
    with pytest.raises(ValueError, match="dnf"):
        closure.parse_roots(["bash", "dnf5"])


# ---- weak dependency report and subtrees ------------------------------------

def test_weak_report_shows_recommends_absent_from_set():
    pkgs = [Package.make("a", weak=[("recommends", "r1"), ("suggests", "s1"),
                                    ("recommends", "b")]),
            Package.make("b")]
    rep = closure.weak_report(pkgs, ["a"])
    assert rep == [("a-0:1.0-1.aarch64", "recommends", "b", True),
                   ("a-0:1.0-1.aarch64", "recommends", "r1", False),
                   ("a-0:1.0-1.aarch64", "suggests", "s1", False)]


def test_subtrees_reports_exclusive_closure_per_root():
    pkgs = [Package.make("r1", requires=["shared", "own1"], size=10),
            Package.make("r2", requires=["shared"], size=20),
            Package.make("shared", requires=["leaf"], size=30),
            Package.make("leaf", size=40),
            Package.make("own1", size=50)]
    rows = {r.root: r for r in closure.subtrees(pkgs, ["r1", "r2"])}
    assert rows["r1"].count == 5 - 1 and rows["r1"].size == 10 + 30 + 40 + 50
    assert rows["r1"].exclusive_count == 2          # r1 and own1
    assert rows["r1"].exclusive_size == 60
    assert rows["r2"].exclusive_count == 1
