"""commit-source.sh commit: the recipe and the other files of recipes/NAME (the
sources a recipe adds: patches, check scripts, lists) are committed with it.
The repository tools are stubs that log to $BOOT/calls.log."""


from script_stub import run_copy, script_copy

# repo_conary rq NAME:source answers from $HAVE_SOURCE; repo_cvc newpkg and
# checkout make the directory the script works in
STUB_REPO = r'''
REPO_LABEL=localhost@warren:1-stage1
repo_conary() {
    _log repo_conary "$@"
    case $1 in rq) [ -n "$HAVE_SOURCE" ] && echo "tcl:source=1-1" ;; esac
}
repo_cvc() {
    _log repo_cvc "$@"
    case $1 in
    checkout) mkdir -p "$3"; : > "$3/CONARY"; for f in $CHECKOUT_FILES; do : > "$3/$f"; done ;;
    esac
}
'''


def commit(tmp_path, recipe_files, have_source="", checkout_files=""):
    w = script_copy(tmp_path, "commit-source.sh", STUB_REPO,
                    links=("source_state.py",))
    d = w / "recipes" / "tcl"
    d.mkdir(parents=True)
    d.joinpath("tcl.recipe").write_text("class Tcl(CPackageRecipe):\n    version = '9.0.4'\n")
    for f in recipe_files:
        d.joinpath(f).write_text("content of %s\n" % f)
    boot = tmp_path / "boot"
    boot.mkdir()
    return run_copy(w, "commit-source.sh", boot, ["commit", "tcl"],
                    REPO_MODE="hosted", HAVE_SOURCE=have_source,
                    CHECKOUT_FILES=checkout_files)


def cvc(calls):
    return [l for l in calls.splitlines() if l.startswith("repo_cvc")]


def test_a_new_package_adds_every_other_file_of_its_directory(tmp_path):
    p, calls = commit(tmp_path, ["check-results.sh", "expected-fail.txt"])
    assert p.returncode == 0, p.stderr
    lines = cvc(calls)
    assert lines == ["repo_cvc newpkg --dir . tcl",
                     "repo_cvc add --text check-results.sh",
                     "repo_cvc add --text expected-fail.txt",
                     "repo_cvc commit -m tcl 9.0.4: build from source"]


def test_a_package_with_only_a_recipe_commits_as_before(tmp_path):
    p, calls = commit(tmp_path, [])
    assert p.returncode == 0, p.stderr
    assert cvc(calls) == ["repo_cvc newpkg --dir . tcl",
                          "repo_cvc commit -m tcl 9.0.4: build from source"]


def test_a_package_on_the_label_keeps_tracked_files_and_adds_new_ones(tmp_path):
    p, calls = commit(tmp_path, ["check-results.sh", "expected-fail.txt"],
                      have_source="1", checkout_files="tcl.recipe tcl-2.4.rpm "
                      "check-results.sh")
    assert p.returncode == 0, p.stderr
    lines = cvc(calls)
    # the capsule's rpm goes, the tracked script stays (no remove, no add), the
    # new list is added
    assert "repo_cvc remove tcl-2.4.rpm" in lines
    assert not [l for l in lines if "check-results.sh" in l]
    assert "repo_cvc add --text expected-fail.txt" in lines
    assert lines[-1].startswith("repo_cvc commit")
