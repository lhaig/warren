"""commit-source.sh commit: the recipe and the other files of recipes/NAME (the
sources a recipe adds: patches, check scripts, lists) are committed with it.
The repository tools are stubs that log to $BOOT/calls.log; the last tests run
real cvc and conary against a scratch repository."""
import os
import shutil
import subprocess
import sys

import pytest

import source_state
from script_stub import run_copy, script_copy

TESTS = os.path.dirname(os.path.abspath(__file__))
HERE = os.path.dirname(TESTS)

# repo_conary rq NAME:source answers from $HAVE_SOURCE; repo_cvc newpkg and
# checkout make the directory the script works in
STUB_REPO = r'''
REPO_LABEL=repo.warrenlinux.org@warren:1-stage1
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


# ---- the real service recipes, committed with real cvc ----

TEST_LABEL = "repo.warrenlinux.org@warren:1-test"
# lib/repo.sh as it is, with cvc and conary on the in-process repository
SCRATCH_REPO = r'''
repo_probe() { :; }
_scratch() {
    HOME=$BOOT/home PYTHONPATH=$SRC CONARY_POLICY_PATH=$POLICY \
        PATH=/usr/bin:$PATH python3 "$SCRATCH_CONARY" --command "$SCRATCH_REPO" "$@"
}
repo_cvc() { _scratch cvc "$@"; }
repo_conary() { _scratch conary "$@"; }
'''


class Committed:
    """commit-source.sh on a copy of recipes/NAME and a scratch repository."""

    def __init__(self, tmp_path, name):
        if not os.environ.get("CONARY_POLICY_PATH"):
            pytest.skip("CONARY_POLICY_PATH is not set (run in devenv)")
        self.name, self.tmp = name, tmp_path
        self.w = script_copy(tmp_path, "commit-source.sh", "",
                             links=("source_state.py",))
        with open(os.path.join(HERE, "lib", "repo.sh")) as f:
            (self.w / "lib" / "repo.sh").write_text(f.read() + SCRATCH_REPO)
        self.tree = self.w / "recipes" / name
        shutil.copytree(os.path.join(HERE, "recipes", name), self.tree)
        self.recipe = self.tree / (name + ".recipe")
        (tmp_path / "boot").mkdir()
        (tmp_path / "repository").mkdir()
        for f in ("ca.crt", "pw"):
            (tmp_path / f).write_text("x\n")
        # nothing of the hosted repository: every setting is a temporary one
        self.env = dict(
            REPO_MODE="hosted",
            REPO_URL="https://127.0.0.1:1/conary/",
            REPO_CA=str(tmp_path / "ca.crt"), REPO_PWFILE=str(tmp_path / "pw"),
            REPO_LABEL=TEST_LABEL,
            SCRATCH_CONARY=os.path.join(TESTS, "scratch_conary.py"),
            SCRATCH_REPO=str(tmp_path / "repository"))

    def __call__(self, command):
        p, _ = run_copy(self.w, "commit-source.sh", self.tmp / "boot",
                        [command, self.name], **self.env)
        assert p.returncode == 0, p.stdout + p.stderr
        return p.stdout.strip()

    def checkout(self):
        """{file: bytes} of the label's :source."""
        d = self.tmp / "checkout"
        shutil.rmtree(d, ignore_errors=True)
        p = subprocess.run(
            [sys.executable, self.env["SCRATCH_CONARY"], "--command",
             self.env["SCRATCH_REPO"], "cvc", "checkout", "--dir", str(d),
             "%s=%s" % (self.name, TEST_LABEL)],
            env=dict(os.environ, HOME=str(self.tmp / "boot" / "home")),
            cwd=str(self.tmp), stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=60)
        assert p.returncode == 0, p.stdout + p.stderr
        return {f.name: f.read_bytes() for f in d.iterdir() if f.name != "CONARY"}

    def files(self):
        return {f.name: f.read_bytes() for f in self.tree.iterdir()}

    def set_version(self, version):
        """Change the version line of the recipe and nothing else."""
        old = source_state.recipe_version(self.recipe.read_text())
        text = self.recipe.read_text()
        line = "    version = '%s'\n"
        assert text.count(line % old) == 1
        self.recipe.write_text(text.replace(line % old, line % version))

    def commit_and_check(self, source):
        assert self("dir-state") == "commit"
        self("commit")
        assert self.checkout() == self.files()
        assert self("dir-state") == "unchanged"
        action, _, why = self("decision").partition("\t")
        assert action == "build" and why.endswith("no binary built from " + source), why


def test_versions_of_the_tag_handlers_commit_one_after_another(tmp_path):
    pkg = Committed(tmp_path, "warren-tag-handlers")
    pkg.commit_and_check("1.0-1")
    # 10 sorts below 9 as text
    for version in ("9", "10"):
        pkg.set_version(version)
        pkg.commit_and_check(version + "-1")


def test_a_change_to_an_extra_file_only_is_a_new_source(tmp_path):
    pkg = Committed(tmp_path, "warren-tag-handlers")
    pkg.commit_and_check("1.0-1")
    units = pkg.tree / "30-units"
    data = units.read_bytes()
    # the same size
    units.write_bytes(data.replace(b"a", b"A", 1))
    # the recipe alone does not show it
    assert pkg("recipe-state") == "unchanged"
    pkg.commit_and_check("1.0-2")
    # a file more, then that file gone
    (pkg.tree / "extra.conf").write_text("x\n")
    pkg.commit_and_check("1.0-3")
    (pkg.tree / "extra.conf").unlink()
    pkg.commit_and_check("1.0-4")


def test_the_test_service_commits_a_second_version(tmp_path):
    pkg = Committed(tmp_path, "warren-test-service")
    # the recipe in the tree stays at the last version committed for real
    pkg.set_version("1")
    pkg.commit_and_check("1-1")
    pkg.set_version("2")
    pkg.commit_and_check("2-1")
