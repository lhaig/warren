"""source_state: decisions of build-source.sh (which recipe, build or skip)
and the lookup of source-built packages that group_state pins."""
import os

import pytest

import source_state

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LABEL = "localhost@bootstrap:fc45"

CAPSULE = "zlib-ng-compat=2.3.3-1-1\n  zlib-ng-compat:rpm=2.3.3-1-1\n"
BUILT = ("zlib-ng-compat=2.3.3-2-1\n  zlib-ng-compat:devel=2.3.3-2-1\n"
         "  zlib-ng-compat:lib=2.3.3-2-1\n  zlib-ng-compat:runtime=2.3.3-2-1\n")


def test_read_names_skips_comments_and_blank_lines():
    text = "# the first\n\nzlib-ng-compat  # reason\n  other \n"
    assert source_state.read_names(text) == ["zlib-ng-compat", "other"]


def test_read_names_rejects_a_bad_name():
    with pytest.raises(ValueError):
        source_state.read_names("a b\n")


def test_the_tracked_list_names_recipes_that_exist():
    with open(os.path.join(HERE, "source-built.txt")) as f:
        names = source_state.read_names(f.read())
    assert "zlib-ng-compat" in names
    for n in names:
        assert os.path.isfile(os.path.join(HERE, "recipes", n, n + ".recipe"))


def test_parse_troves_reads_components_with_or_without_a_label():
    text = ("a=localhost@x:y/1.0-1-1\n  a:rpm=localhost@x:y/1.0-1-1\n"
            "b=2.0-3-1\n  b:lib=2.0-3-1\n")
    got = source_state.parse_troves(text)
    assert got == [("a", "1.0-1-1", {"rpm"}), ("b", "2.0-3-1", {"lib"})]


def test_parse_troves_rejects_a_garbled_line():
    with pytest.raises(ValueError):
        source_state.parse_troves("what is this\n")


def test_a_capsule_is_not_a_source_build():
    assert source_state.source_build(CAPSULE, "zlib-ng-compat", "2.3.3") is None


def test_the_non_capsule_binary_is_the_source_build():
    assert source_state.source_build(BUILT, "zlib-ng-compat", "2.3.3") == "2.3.3-2-1"


def test_the_source_build_is_found_next_to_the_capsule_and_wins_by_count():
    both = CAPSULE + BUILT
    assert source_state.source_build(both, "zlib-ng-compat", "2.3.3") == "2.3.3-2-1"
    assert source_state.source_build(both, "zlib-ng-compat", "2.3.4") is None


def test_the_highest_build_count_of_the_source_build_is_taken():
    text = BUILT + BUILT.replace("-2-1", "-2-3") + BUILT.replace("-2-1", "-3-1")
    assert source_state.source_build(text, "zlib-ng-compat", "2.3.3") == "2.3.3-3-1"


def test_latest_source_version_is_the_highest_count():
    assert source_state.latest_source("zlib-ng-compat:source=2.3.3-1\n"
                                      "zlib-ng-compat:source=2.3.3-2\n",
                                      "zlib-ng-compat") == "2.3.3-2"
    assert source_state.latest_source("", "zlib-ng-compat") is None


def test_latest_source_ranks_the_upstream_version_before_the_count():
    text = ("zlib-ng-compat:source=2.3.3-5\n"
            "zlib-ng-compat:source=2.3.4-1\n")
    assert source_state.latest_source(text, "zlib-ng-compat") == "2.3.4-1"
    text = "z:source=2.3.9-3\nz:source=2.3.10-1\nz:source=2.3.9-4\n"
    assert source_state.latest_source(text, "z") == "2.3.10-1"


def test_build_decision_skips_when_a_binary_is_built_from_the_current_source():
    action, detail = source_state.build_decision(
        "zlib-ng-compat:source=2.3.3-2\n", BUILT, "zlib-ng-compat")
    assert action == "skip"
    assert detail == "zlib-ng-compat=2.3.3 already built from 2.3.3-2 (2.3.3-2-1)"


@pytest.mark.parametrize("src, binaries", [
    # a new source count with the old binary
    ("zlib-ng-compat:source=2.3.3-3\n", BUILT),
    # only the capsule
    ("zlib-ng-compat:source=2.3.3-2\n", CAPSULE),
    # no binary at all
    ("zlib-ng-compat:source=2.3.3-2\n", ""),
    # a binary of another upstream version
    ("zlib-ng-compat:source=2.3.4-1\n", BUILT),
])
def test_build_decision_builds_otherwise(src, binaries):
    action, _ = source_state.build_decision(src, binaries, "zlib-ng-compat")
    assert action == "build"


def test_build_decision_without_a_source_is_an_error():
    with pytest.raises(ValueError):
        source_state.build_decision("", BUILT, "zlib-ng-compat")


def test_recipe_decision_commits_only_a_changed_recipe():
    assert source_state.recipe_decision("x = 1\n", "x = 1\n") == "unchanged"
    assert source_state.recipe_decision("x = 1\n", "x = 2\n") == "commit"
    assert source_state.recipe_decision("x = 1\n", None) == "commit"


def test_recipe_version_is_read_from_the_class():
    text = "class A(CPackageRecipe):\n    name = 'a'\n    version = '2.3.3'\n"
    assert source_state.recipe_version(text) == "2.3.3"
    with pytest.raises(ValueError):
        source_state.recipe_version("x = 1\n")


@pytest.mark.parametrize("mode, action", [("local", "skip"), ("hosted", "run")])
def test_mode_decision(mode, action):
    assert source_state.mode_decision(mode) == action


def test_mode_decision_rejects_another_mode():
    with pytest.raises(ValueError):
        source_state.mode_decision("both")


def test_cli_build_decision_and_source_version(tmp_path, capsys):
    s = tmp_path / "s"
    b = tmp_path / "b"
    s.write_text("zlib-ng-compat:source=2.3.3-2\n")
    b.write_text(BUILT)
    assert source_state.main(["build-decision", "zlib-ng-compat", str(s), str(b)]) == 0
    assert capsys.readouterr().out.startswith("skip\t")
    b.write_text(CAPSULE)
    assert source_state.main(["build-decision", "zlib-ng-compat", str(s), str(b)]) == 0
    assert capsys.readouterr().out.startswith("build\t")
    b.write_text(BUILT)
    assert source_state.main(["version", "zlib-ng-compat", "2.3.3", str(b)]) == 0
    assert capsys.readouterr().out == "2.3.3-2-1\n"
    b.write_text(CAPSULE)
    assert source_state.main(["version", "zlib-ng-compat", "2.3.3", str(b)]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("rc,err,status", [
    (0, "", "ok"),
    (1, "zlib-ng-compat was not found on path localhost@bootstrap:fc45\n",
     "notfound"),
    (1, "error: cannot connect to host.docker.internal:8443\n", "error"),
    (1, "", "error"),
    (2, "x was not found on path y\n", "error"),
])
def test_query_status_tells_not_found_from_a_failed_query(rc, err, status):
    assert source_state.query_status(rc, err) == status


def test_cli_query_status_and_require_build(tmp_path, capsys):
    e = tmp_path / "err"
    e.write_text("boom\n")
    assert source_state.main(["query-status", "1", str(e)]) == 0
    assert capsys.readouterr().out == "error\n"
    # hosted: the source stage ran, a source-built name must have its build
    assert source_state.main(["require-build", "hosted", "zlib-ng-compat", ""]) == 1
    assert "no non-capsule build" in capsys.readouterr().err
    assert source_state.main(["require-build", "hosted", "zlib-ng-compat",
                              "2.3.3-2-1"]) == 0
    assert source_state.main(["require-build", "local", "zlib-ng-compat", ""]) == 0


# ---- the toolchain stages (build-source.sh with STAGE=1 or 2) ----

def test_stage_config_labels_and_install_label_path():
    assert source_state.stage_config("1") == (
        "toolchain-stage1.txt", "repo.warrenlinux.org@warren:1-stage1",
        "repo.warrenlinux.org@warren:tools repo.warrenlinux.org@warren:1-stage1 "
        "localhost@bootstrap:fc45 localhost@bootstrap:fc45-devel")
    # fc45-devel last: make, patch and tar are only there; :1 and :1-devel are
    # not on the path, so a chroot never holds two builds of a library
    assert source_state.stage_config("2") == (
        "toolchain-stage2.txt", "repo.warrenlinux.org@warren:1",
        "repo.warrenlinux.org@warren:tools repo.warrenlinux.org@warren:1-stage1 "
        "localhost@bootstrap:fc45 localhost@bootstrap:fc45-devel")
    with pytest.raises(ValueError):
        source_state.stage_config("3")


def test_stage_list_runtime_is_the_default_and_devel_is_stage_two_only():
    text = "# order\nmake devel  # build only\ngmp\nmpfr runtime\n"
    assert source_state.read_stage_list(text, "2") == [
        ("make", "repo.warrenlinux.org@warren:1-devel"), ("gmp", "repo.warrenlinux.org@warren:1"),
        ("mpfr", "repo.warrenlinux.org@warren:1")]
    assert source_state.read_stage_list("gmp\n", "1") == [
        ("gmp", "repo.warrenlinux.org@warren:1-stage1")]
    for text, stage in (("make devel\n", "1"), ("gmp other\n", "2"),
                        ("gmp devel extra\n", "2"), ("gmp\ngmp\n", "1"),
                        ("bad/name\n", "1")):
        with pytest.raises(ValueError):
            source_state.read_stage_list(text, stage)


def test_the_tracked_stage_lists_parse_and_name_recipes_that_exist():
    # the lists are comments only until the recipes exist; a name
    # on one must have its recipe
    for stage in ("1", "2"):
        path = os.path.join(HERE, source_state.stage_config(stage)[0])
        text = open(path).read() if os.path.exists(path) else ""
        for name, _ in source_state.read_stage_list(text, stage):
            assert os.path.exists(os.path.join(HERE, "recipes", name, name + ".recipe"))


# ---- the service stages (build-source.sh with STAGE=test or release) ----

ONE, TEST = "repo.warrenlinux.org@warren:1", "repo.warrenlinux.org@warren:1-test"
SERVICES = "handlers\nservice test  # never released\ndaemon release\n"


def test_service_stage_labels_and_install_label_paths():
    common = ("repo.warrenlinux.org@warren:1 repo.warrenlinux.org@warren:1-devel "
              "localhost@bootstrap:fc45 localhost@bootstrap:fc45-devel")
    assert source_state.stage_config("test") == (
        "services.txt", TEST,
        "repo.warrenlinux.org@warren:tools repo.warrenlinux.org@warren:1-test " + common)
    # no test package can satisfy a released build's requirement
    assert source_state.stage_config("release") == (
        "services.txt", ONE, "repo.warrenlinux.org@warren:tools " + common)


def test_service_list_test_builds_all_and_release_the_unmarked():
    assert source_state.read_stage_list(SERVICES, "test") == [
        ("handlers", TEST), ("service", TEST), ("daemon", TEST)]
    assert source_state.read_stage_list(SERVICES, "release") == [
        ("handlers", ONE), ("daemon", ONE)]


@pytest.mark.parametrize("stage", ["test", "release"])
@pytest.mark.parametrize("text", [
    "a devel\n", "a runtime\n", "a tset\n", "a test x\n", "bad/name\n",
    "a test\na\n", "a\na test\n"])
def test_service_list_is_validated_whole_in_both_stages(stage, text):
    with pytest.raises(ValueError):
        source_state.read_stage_list(text, stage)


@pytest.mark.parametrize("stage", ["1", "2"])
def test_toolchain_lists_refuse_the_service_words(stage):
    for word in ("test", "release"):
        with pytest.raises(ValueError):
            source_state.read_stage_list("gmp %s\n" % word, stage)


@pytest.mark.parametrize("text, stage", [
    ("warren-test-service\n", "release"), ("warren-test-x release\n", "release"),
    ("warren-test-service\n", "1"), ("warren-test-service\n", "2"),
    ("warren-test-service devel\n", "2")])
def test_a_warren_test_name_is_never_listed_for_another_label(text, stage):
    with pytest.raises(ValueError, match="test package"):
        source_state.read_stage_list(text, stage)
    assert source_state.read_stage_list("warren-test-service test\n", "release") == []


def test_refuse_test_label_refuses_a_marked_name_on_any_other_label(tmp_path):
    source_state.refuse_test_label(SERVICES, "service", TEST)
    source_state.refuse_test_label(SERVICES, "handlers", ONE)
    for label in (ONE, ONE + "-devel", ONE + "-stage1"):
        with pytest.raises(ValueError, match="test package"):
            source_state.refuse_test_label(SERVICES, "service", label)
    f = tmp_path / "services.txt"
    f.write_text(SERVICES)
    cmd = ["refuse-test-label", str(f)]
    assert source_state.main(cmd + ["service", ONE]) == 1
    assert source_state.main(cmd + ["service", TEST]) == 0
    # no list, nothing marked
    assert source_state.main(["refuse-test-label", str(tmp_path / "none"),
                              "service", ONE]) == 0


def test_the_tracked_service_list():
    with open(os.path.join(HERE, "services.txt")) as f:
        text = f.read()
    assert source_state.read_stage_list(text, "test") == [
        ("warren-tag-handlers", TEST), ("warren-test-service", TEST),
        ("chrony", TEST)]
    assert source_state.read_stage_list(text, "release") == [
        ("warren-tag-handlers", ONE), ("chrony", ONE)]
    for name, _ in source_state.read_stage_list(text, "test"):
        assert os.path.exists(os.path.join(HERE, "recipes", name, name + ".recipe"))


def test_dir_decision_compares_names_and_bytes_of_every_file(tmp_path, capsys):
    tree, held = tmp_path / "tree", tmp_path / "held"
    for d in (tree, held):
        d.mkdir()
        (d / "a.recipe").write_bytes(b"r\n")
        (d / "run").write_bytes(b"x\n")
    # conary's state file is no source
    (held / "CONARY").write_text("state\n")
    cmd = ["dir-decision", str(tree), str(held)]

    def said():
        assert source_state.main(cmd) == 0
        return capsys.readouterr().out

    assert said() == "unchanged\n"
    (tree / "run").write_bytes(b"y\n")      # the same size
    assert said() == "commit\n"
    (tree / "run").write_bytes(b"x\n")
    (tree / "new").write_bytes(b"")
    assert said() == "commit\n"
    (tree / "new").unlink()
    (tree / "run").unlink()
    assert said() == "commit\n"


@pytest.mark.parametrize("old, new", [("1", "2"), ("9", "10"), ("1.0", "1.1")])
def test_a_later_version_is_the_latest_source_and_needs_a_build(old, new):
    sources = "a:source=%s-1\na:source=%s-1\n" % (new, old)
    binaries = "a=%s-1-1\n  a:runtime=%s-1-1\n" % (old, old)
    assert source_state.latest_source(sources, "a") == new + "-1"
    assert source_state.build_decision(sources, binaries, "a")[0] == "build"


def test_a_lower_version_committed_later_is_not_the_latest_source():
    # a limit: going back to a lower version is answered with the higher one
    action, why = source_state.build_decision(
        "a:source=1-2\na:source=6-1\n", "a=6-1-1\n  a:runtime=6-1-1\n", "a")
    assert action == "skip" and why.startswith("a=6 already built from")


CAPSULE_TROVES = "glibc=2.43-1-1\n  glibc:rpm=2.43-1-1\n"
BUILT_TROVES = "glibc=2.43-2-1\n  glibc:runtime=2.43-2-1\n  glibc:devel=2.43-2-1\n"


def test_refuse_capsules_on_an_rpm_component_or_a_capsule_file():
    source_state.refuse_capsules("glibc", BUILT_TROVES, "")
    with pytest.raises(ValueError, match="rpm"):
        source_state.refuse_capsules("glibc", CAPSULE_TROVES, "")
    # the same component listed at top level, not indented under its package
    with pytest.raises(ValueError, match="rpm"):
        source_state.refuse_capsules("glibc", "glibc:rpm=2.43-1-1\n", "")
    # a trove list without :rpm that still lists a capsule file
    with pytest.raises(ValueError, match="capsule"):
        source_state.refuse_capsules("glibc", BUILT_TROVES,
                                     "glibc-2.43-1.fc45.aarch64.rpm\n")
    # no troves at all proves nothing
    with pytest.raises(ValueError, match="empty"):
        source_state.refuse_capsules("glibc", "\n", "")


def test_recipe_is_capsule():
    cap = "class Zlib(CapsuleRecipe):\n    version = '1'\n"
    qual = "class Zlib(recipe.CapsuleRecipe):\n    version = '1'\n"
    src = "class Zlib(AutoPackageRecipe):\n    version = '1'\n"
    assert source_state.recipe_is_capsule(cap)
    assert source_state.recipe_is_capsule(qual)
    assert not source_state.recipe_is_capsule(src)


def test_buildreq_labels_counts_the_installing_blocks_only():
    text = open(os.path.join(HERE, "tests", "fixtures",
                             "rmake-installing.log")).read()
    # an Erase line and the lines after the last block are not requirements
    assert source_state.buildreq_labels(text) == {
        "localhost@bootstrap:fc45": 3, "repo.warrenlinux.org@warren:tools": 2,
        "repo.warrenlinux.org@warren:1-stage1": 2}
    assert source_state.buildreq_labels("no blocks here\n") == {}


def test_cli_stage_commands(tmp_path, capsys):
    lst = tmp_path / "l.txt"
    lst.write_text("gmp\nmake devel\n")
    assert source_state.main(["stage-config", "2"]) == 0
    assert capsys.readouterr().out.split("\t")[1] == "repo.warrenlinux.org@warren:1"
    assert source_state.main(["stage-list", "2", str(lst)]) == 0
    assert capsys.readouterr().out == (
        "gmp\trepo.warrenlinux.org@warren:1\nmake\trepo.warrenlinux.org@warren:1-devel\n")
    # an absent list is an empty one
    assert source_state.main(["stage-list", "1", str(tmp_path / "none")]) == 0
    assert capsys.readouterr().out == ""
    assert source_state.main(["stage-list", "9", str(lst)]) == 1
    tr = tmp_path / "t"
    tr.write_text(CAPSULE_TROVES)
    assert source_state.main(["refuse-capsules", "glibc", str(tr)]) == 1
    tr.write_text(BUILT_TROVES)
    assert source_state.main(["refuse-capsules", "glibc", str(tr)]) == 0


# ---- compare-files: the capsule's file list against the source build's ----

CAPSULE_LS = """\
/usr/include
/usr/include/asm
/usr/include/asm/a.h
/usr/include/b.h

/usr/include/linux/
/usr/include/linux/c.h
"""
EMPTY_DIR_LS = "/usr/include/empty\n/usr/include/x.h\n"


@pytest.mark.parametrize("capsule, source, missing, extra", [
    # equal; directories (a path with entries below it), blank lines and
    # a trailing slash do not matter
    (CAPSULE_LS, "/usr/include/asm/a.h\n/usr/include/b.h\n"
     "/usr/include/linux/c.h\n", [], []),
    # a header the source build lacks, one it adds
    (CAPSULE_LS, "/usr/include/asm/a.h\n/usr/include/b.h\n/usr/include/z.h\n",
     ["/usr/include/linux/c.h"], ["/usr/include/z.h"]),
    # a directory only in the source listing is not a file
    ("/usr/include/b.h\n", "/usr/include/b.h\n/usr/include/d\n/usr/include/d/e.h\n",
     [], ["/usr/include/d/e.h"]),
    # an empty directory is compared as a path
    (EMPTY_DIR_LS, "/usr/include/x.h\n", ["/usr/include/empty"], []),
    # an empty source listing: everything is missing
    ("/usr/include/b.h\n", "", ["/usr/include/b.h"], []),
])
def test_compare_files(capsule, source, missing, extra):
    assert source_state.compare_files(capsule, source) == (missing, extra)


def test_compare_files_cli_reports_and_exits_on_a_missing_file(tmp_path, capsys):
    cap = tmp_path / "cap"
    src = tmp_path / "src"
    cap.write_text("/usr/include/a.h\n/usr/include/b.h\n")
    src.write_text("/usr/include/a.h\n/usr/include/c.h\n")
    assert source_state.main(["compare-files", str(cap), str(src)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert "missing: /usr/include/b.h" in out
    assert "extra: /usr/include/c.h" in out
    assert "capsule files 2, source files 2, missing 1, extra 1" in out
    # extra files alone are reported but are not a failure
    cap.write_text("/usr/include/a.h\n")
    assert source_state.main(["compare-files", str(cap), str(src)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "extra: /usr/include/c.h" in out
    assert not [l for l in out if l.startswith("missing:")]
    # an empty capsule listing proves nothing
    cap.write_text("\n")
    assert source_state.main(["compare-files", str(cap), str(src)]) == 1


def test_installing_blocks_keeps_the_blocks_only(tmp_path, capsys):
    text = open(os.path.join(HERE, "tests", "fixtures",
                             "rmake-installing.log")).read()
    lines = [l for l, _ in source_state.installing_lines(text)]
    assert len(lines) == 11
    assert lines[0].endswith("installing 1 of 3:")
    assert not [l for l in lines if "notabuildreq" in l or "Creating" in l
                or "Running policy" in l]
    f = tmp_path / "info"
    f.write_text(text)
    assert source_state.main(["installing-blocks", str(f)]) == 0
    assert capsys.readouterr().out.splitlines() == lines


# ---- real output of the kernel-headers build ----

def fixture(name):
    with open(os.path.join(HERE, "tests", "fixtures", name)) as f:
        return f.read()


def test_buildreq_labels_of_the_real_kernel_headers_job():
    # five installing blocks of a real `rmake query JOB --info --troves --logs`
    # (timestamps with a date, no job id, no flavor); 258 + 28 + 10 troves
    text = fixture("rmake-installing-kernel-headers.log")
    assert source_state.buildreq_labels(text) == {
        "localhost@bootstrap:fc45": 258, "localhost@bootstrap:fc45-devel": 28,
        "repo.warrenlinux.org@warren:tools": 10}
    assert len([1 for _, h in source_state.installing_lines(text) if h]) == 5


def test_real_job_troves_parse_and_hold_no_capsule():
    text = fixture("kernel-headers-job.troves")
    # the build count of an uncommitted job is 0.1
    assert source_state.parse_troves(text) == [
        ("kernel-headers", "7.3.3-1-0.1", {"devel", "supdoc"})]
    source_state.refuse_capsules("kernel-headers", text)
    with pytest.raises(ValueError):
        source_state.refuse_capsules(
            "kernel-headers", text + "  kernel-headers:rpm=7.3.3-1-0.1\n")


# ---- refuse-toolchain-capsules (check-stage1-chroot.sh) ----

CLEAN_ROOT = (
    "gcc=repo.warrenlinux.org@warren:1-stage1/16.2.0-1-1\n"
    "  gcc:lib=repo.warrenlinux.org@warren:1-stage1/16.2.0-1-1\n"
    "glibc=repo.warrenlinux.org@warren:1-stage1/2.44-1-1\n"
    "filesystem=localhost@bootstrap:fc45/3.18-1-1\n"
    "make=localhost@bootstrap:fc45-devel/4.4-1-1\n"
    "libzstd=localhost@bootstrap:fc45/1.5-1-1\n")


def test_toolchain_check_accepts_a_source_toolchain_next_to_other_capsules():
    troves = source_state.check_toolchain_troves(CLEAN_ROOT)
    assert ("gcc", "repo.warrenlinux.org@warren:1-stage1") in troves
    assert ("filesystem", "localhost@bootstrap:fc45") in troves


@pytest.mark.parametrize("name", [
    "gcc", "cpp", "gcc-c++", "glibc", "glibc-common", "glibc-devel",
    "glibc-minimal-langpack", "binutils", "libgcc", "libstdc++",
    "libstdc++-devel", "libgomp", "libatomic", "libasan", "libubsan", "gmp",
    "mpfr", "libmpc", "kernel-headers", "libxcrypt", "libxcrypt-devel"])
@pytest.mark.parametrize("line", [
    "%s=localhost@bootstrap:fc45/1-1-1\n",
    "  %s:rpm=/localhost@bootstrap:fc45-devel/1-1-1[is: aarch64]\n",
    "[12:00:02] x installing 1 of 1:\n    %s:rpm="
    "localhost@bootstrap:fc45/1-1-1[is: aarch64]\n"])
def test_toolchain_check_refuses_each_capsule(name, line):
    with pytest.raises(ValueError) as exc:
        source_state.check_toolchain_troves(CLEAN_ROOT + line % name)
    assert "%s=localhost@bootstrap:" % name in str(exc.value)


@pytest.mark.parametrize("text", ["", "\n", "nothing here\n"])
def test_toolchain_check_refuses_an_empty_list(text):
    with pytest.raises(ValueError, match="no trove"):
        source_state.check_toolchain_troves(text)


def test_toolchain_check_needs_a_stage1_toolchain_trove():
    text = ("gcc-x=localhost@other:x/1-1-1\n"
            "filesystem=localhost@bootstrap:fc45/3.18-1-1\n"
            "m4=repo.warrenlinux.org@warren:1-stage1/1-1-1\n")
    with pytest.raises(ValueError, match="1-stage1"):
        source_state.check_toolchain_troves(text)


def test_toolchain_check_refuses_a_line_it_cannot_read():
    # an unreadable trove line must not pass unchecked
    with pytest.raises(ValueError, match="cannot parse"):
        source_state.check_toolchain_troves(CLEAN_ROOT + "glibc=garbage\n")


def test_toolchain_check_command(tmp_path, capsys):
    f = tmp_path / "troves"
    f.write_text(CLEAN_ROOT)
    assert source_state.main(["refuse-toolchain-capsules", str(f)]) == 0
    assert "no toolchain capsule" in capsys.readouterr().out
    f.write_text(CLEAN_ROOT + "glibc=localhost@bootstrap:fc45/1-1-1\n")
    assert source_state.main(["refuse-toolchain-capsules", str(f)]) == 1


# ---- the stage-2 build root (build-source.sh) ----

# the installing blocks of two real jobs: the stage-2 dry run of m4, and the
# stage-1 build of glibc, whose chroot held the capsule glibc and gcc
STAGE2_ROOT = "rmake-installing-stage2-m4.log"
CAPSULE_ROOT = "rmake-installing-stage1-glibc.log"


def test_real_stage_two_build_root_passes_with_the_libxcrypt_capsule_only():
    text = fixture(STAGE2_ROOT)
    troves = source_state.check_toolchain_troves(text, allow=("libxcrypt",))
    assert ("libxcrypt", "localhost@bootstrap:fc45") in troves
    for name in ("gcc", "glibc", "binutils", "kernel-headers"):
        assert (name, "repo.warrenlinux.org@warren:1-stage1") in troves
    with pytest.raises(ValueError) as exc:
        source_state.check_toolchain_troves(text)
    assert str(exc.value) == ("toolchain capsules: "
                              "libxcrypt=localhost@bootstrap:fc45")


def test_real_capsule_build_root_is_refused_and_every_capsule_named():
    with pytest.raises(ValueError) as exc:
        source_state.check_toolchain_troves(fixture(CAPSULE_ROOT),
                                            allow=("libxcrypt",))
    said = str(exc.value)
    for name, label in (("gcc", "fc45-devel"), ("glibc", "fc45"),
                        ("glibc-devel", "fc45-devel"),
                        ("libxcrypt-devel", "fc45-devel"), ("libgcc", "fc45")):
        assert "%s=localhost@bootstrap:%s" % (name, label) in said
    assert "libxcrypt=" not in said


@pytest.mark.parametrize("line", [
    "libxcrypt=localhost@bootstrap:fc45/4.5.2-1-1",
    "  libxcrypt:rpm=localhost@bootstrap:fc45/4.5.2-1-1"])
def test_the_allowance_takes_the_runtime_capsule_as_package_and_rpm(line):
    source_state.check_toolchain_troves(CLEAN_ROOT + line + "\n",
                                        allow=("libxcrypt",))


@pytest.mark.parametrize("line", [
    "libxcrypt-devel=localhost@bootstrap:fc45-devel/4.5.2-1-1",
    "  libxcrypt-devel:rpm=localhost@bootstrap:fc45-devel/4.5.2-1-1",
    "libxcrypt=localhost@bootstrap:fc45-devel/4.5.2-1-1",
    "  libxcrypt:devel=localhost@bootstrap:fc45/4.5.2-1-1",
    "glibc=localhost@bootstrap:fc45/2.44-2-1"])
def test_the_allowance_is_no_wider(line):
    with pytest.raises(ValueError, match="toolchain capsules"):
        source_state.check_toolchain_troves(CLEAN_ROOT + line + "\n",
                                            allow=("libxcrypt",))


def test_toolchain_check_command_takes_the_allowance(tmp_path):
    f = tmp_path / "troves"
    f.write_text(CLEAN_ROOT + "libxcrypt=localhost@bootstrap:fc45/1-1-1\n")
    cmd = ["refuse-toolchain-capsules", str(f)]
    assert source_state.main(cmd) == 1
    assert source_state.main(cmd + ["--allow", "libxcrypt"]) == 0
    assert source_state.main(cmd + ["--allow", "glibc"]) == 1


# ---- --require-label: the toolchain of the given labels only ----

STAGE2_LABELS = ("repo.warrenlinux.org@warren:1", "repo.warrenlinux.org@warren:1-devel")
STAGE2_TOOLCHAIN = (
    "gcc:runtime=repo.warrenlinux.org@warren:1/16.2.0-2-1\n"
    "binutils:runtime=repo.warrenlinux.org@warren:1-devel/2.47-2-1\n"
    "libxcrypt=localhost@bootstrap:fc45/4.5.2-1-1\n"
    "tcl:lib=repo.warrenlinux.org@warren:1-stage1/8.6-1-1\n"
    "make=localhost@bootstrap:fc45-devel/4.4-1-1\n")


def test_required_labels_take_the_toolchain_of_those_labels():
    source_state.check_toolchain_troves(
        STAGE2_TOOLCHAIN, allow=("libxcrypt",), require=STAGE2_LABELS)
    # without the option a stage-1 trove is still required
    with pytest.raises(ValueError, match="no toolchain trove of "
                                         "repo.warrenlinux.org@warren:1-stage1"):
        source_state.check_toolchain_troves(STAGE2_TOOLCHAIN,
                                            allow=("libxcrypt",))


@pytest.mark.parametrize("line", [
    "glibc:lib=repo.warrenlinux.org@warren:1-stage1/2.44-1-1",
    "gmp:lib=repo.warrenlinux.org@warren:tools/6.3.0-1-1",
    "cpp=localhost@other:1/16.2.0-1-1",
    "libgcc=localhost@bootstrap:fc45/16.2.1-1-1",
    "libxcrypt-devel=localhost@bootstrap:fc45-devel/4.5.2-1-1"])
def test_required_labels_refuse_a_toolchain_trove_of_any_other(line):
    with pytest.raises(ValueError) as exc:
        source_state.check_toolchain_troves(
            STAGE2_TOOLCHAIN + line + "\n", allow=("libxcrypt",),
            require=STAGE2_LABELS)
    assert line.rsplit("/", 1)[0] in str(exc.value)


def test_required_labels_need_one_toolchain_trove_of_them():
    with pytest.raises(ValueError, match="no toolchain trove of"):
        source_state.check_toolchain_troves(
            "make=localhost@bootstrap:fc45-devel/4.4-1-1\n",
            require=STAGE2_LABELS)


def test_toolchain_check_command_takes_required_labels(tmp_path, capsys):
    f = tmp_path / "troves"
    f.write_text(STAGE2_TOOLCHAIN)
    cmd = ["refuse-toolchain-capsules", str(f), "--allow", "libxcrypt"]
    assert source_state.main(cmd) == 1
    both = ["--require-label", STAGE2_LABELS[0],
            "--require-label", STAGE2_LABELS[1]]
    assert source_state.main(cmd + both) == 0
    assert source_state.main(cmd + both[:2]) == 1
    assert "binutils:runtime=repo.warrenlinux.org@warren:1-devel" in capsys.readouterr().err
    assert source_state.main(cmd + ["--require-label"]) == 2
    assert source_state.main(cmd + ["--requires", STAGE2_LABELS[0]]) == 2


def test_toolchain_troves_names_each_build_once(tmp_path, capsys):
    text = ("[10:00:00] installing 1 of 1:\n"
            "    gcc:lib=repo.warrenlinux.org@warren:1/16.2.0-2-1[is: aarch64]\n"
            "    gcc:devel=repo.warrenlinux.org@warren:1/16.2.0-2-1[is: aarch64]\n"
            "    glibc=/repo.warrenlinux.org@warren:1-stage1/2.44-1-1\n"
            "    glibc:lib=repo.warrenlinux.org@warren:1/2.44-2-1[is: aarch64]\n"
            "    make=localhost@bootstrap:fc45-devel/4.4-1-1\n"
            "    Erase binutils=localhost@bootstrap:fc45/2.47-1-1\n")
    f = tmp_path / "troves"
    f.write_text(text)
    assert source_state.main(["toolchain-troves", str(f)]) == 0
    assert capsys.readouterr().out == (
        "gcc=repo.warrenlinux.org@warren:1/16.2.0-2-1\n"
        "glibc=repo.warrenlinux.org@warren:1-stage1/2.44-1-1\n"
        "glibc=repo.warrenlinux.org@warren:1/2.44-2-1\n")


def test_toolchain_troves_of_nothing_is_an_error(tmp_path):
    f = tmp_path / "troves"
    f.write_text("make=localhost@bootstrap:fc45-devel/4.4-1-1\n")
    assert source_state.main(["toolchain-troves", str(f)]) == 1


@pytest.mark.parametrize("troves, said", [
    ("gmp=6.3.0-2-1\n  gmp:lib=6.3.0-2-1\n", "yes"),
    ("gmp=6.3.0-1-1\n  gmp:rpm=6.3.0-1-1\n", "no"),
    ("gmp=6.3.0-1-1\n  gmp:rpm=6.3.0-1-1\ngmp=6.3.0-2-1\n  gmp:lib=6.3.0-2-1\n",
     "yes"),
    ("", "no")])
def test_has_binary_says_whether_a_source_built_binary_is_listed(
        tmp_path, capsys, troves, said):
    f = tmp_path / "rq"
    f.write_text(troves)
    assert source_state.main(["has-binary", "gmp", str(f)]) == 0
    assert capsys.readouterr().out == said + "\n"


def test_the_stage_two_list_maps_each_package_to_its_label():
    # what a later root needs on :1, build-only packages on :1-devel.
    # A package on the wrong label cannot be taken back
    with open(os.path.join(HERE, "toolchain-stage2.txt")) as f:
        listed = source_state.read_stage_list(f.read(), "2")
    run, devel = "repo.warrenlinux.org@warren:1", "repo.warrenlinux.org@warren:1-devel"
    assert listed == [
        ("kernel-headers", devel), ("m4", devel), ("gmp", run), ("mpfr", run),
        ("libmpc", devel), ("binutils", devel), ("glibc", run), ("gcc", run)]


# ---- userinfo: and groupinfo: requirements ----

# captured with `conary showcs FILE.ccs --deps --all-troves` of locally cooked
# recipes: r.Ownership on files of several components and of a PackageSpec
# split, the same next to r.User, and a root-owned package
def test_owner_deps_names_each_component_that_requires_an_owner():
    both = ["userinfo: ownu", "groupinfo: owng"]
    assert source_state.owner_deps(fixture("showcs-deps-owned.txt")) == [
        ("owned-extra:data", both), ("owned:config", both),
        ("owned:data", ["groupinfo: owng"]), ("owned:debuginfo", both),
        ("owned:devel", both)]


def test_owner_deps_refuses_a_requirement_the_same_build_provides():
    assert source_state.owner_deps(fixture("showcs-deps-provided.txt")) == [
        ("info-ownu:user", ["groupinfo: ownu"]),
        ("both:data", ["userinfo: ownu", "groupinfo: ownu"])]


def test_owner_deps_accepts_a_root_owned_build():
    assert source_state.owner_deps(fixture("showcs-deps-clean.txt")) == []


def deps_of(requires, provides="trove: a:lib", header="a:lib=1.0-1-1"):
    return "%s\n  Provides:\n    %s\n\n  Requires:\n    %s\n\n" % (
        header, provides, requires)


@pytest.mark.parametrize("text", [
    # only provided, not required
    deps_of("None", provides="userinfo: a\n    groupinfo: a"),
    deps_of("CIL: System(4.0.0.0)\n    unknown-40: x\n    "
            "soname: ELF64/libc.so.6(GLIBC_2.34 aarch64)"),
    deps_of("None", header="a:lib=1.0-1-1[is: aarch64]"),
], ids=["provides-only", "other-classes", "flavored"])
def test_owner_deps_accepts(text):
    assert source_state.owner_deps(text) == []


OWNED = deps_of("userinfo: a")


@pytest.mark.parametrize("text", [
    "", "  \n\n",
    "a=1.0-1-1\n  a:lib=1.0-1-1\n",
    deps_of("None", header="a=1.0-1-1"),
    # cut off: no Requires section, an unclosed one, a half line
    "a:lib=1.0-1-1\n  Provides:\n    trove: a:lib\n\n",
    "a:lib=1.0-1-1\n  Requires:\n",
    "a:lib=1.0-1-1\n  Requires:\n\n",
    deps_of("trove: b:lib")[:-3],
    deps_of("None") + "b:lib=1.0-1-1\n",
    "  Requires:\n     None\n\n",
    deps_of("None") + "    userinfo: a\n",
    deps_of("None\n    userinfo: a"),
    deps_of("None") + "warning: something\n",
], ids=["empty", "blank", "troves", "no-component", "no-requires", "no-entry",
        "empty-section", "unclosed", "header-only", "no-header",
        "outside-section", "after-none", "noise"])
def test_owner_deps_refuses_what_it_cannot_read(text):
    with pytest.raises(ValueError):
        source_state.owner_deps(text)


def test_refuse_owner_deps_command(tmp_path, capsys):
    path = tmp_path / "deps"
    path.write_text(fixture("showcs-deps-clean.txt"))
    assert source_state.main(["refuse-owner-deps", "gmp", str(path)]) == 0
    path.write_text(fixture("showcs-deps-owned.txt"))
    assert source_state.main(["refuse-owner-deps", "gmp", str(path)]) == 1
    err = capsys.readouterr().err
    assert "gmp: " in err
    assert "owned:config requires userinfo: ownu, groupinfo: owng" in err
    assert "root:root" in err and "tmpfiles.d" in err
    assert "a d line for a directory" in err
    assert "a z line for a packaged file" in err
