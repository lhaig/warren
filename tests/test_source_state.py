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
