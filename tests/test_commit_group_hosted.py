"""commit-group.sh in hosted mode stops on a missing or failed source build,
a failed cook or commit, and logs a source-built name missing from the manifest.

A byte copy of the script runs against a stub lib/repo.sh with canned rq
output (see script_stub.py).  Each failure test asserts the exit status, the
message and that no later step (commit, cook, verify) was called.
"""
import pytest

import manifest
from script_stub import run_copy, script_copy

SHA = "0" * 64
LABEL = "localhost@bootstrap:fc45"

# repo_conary answers from canned files; SRC_RQ_EXIT/SRC_RQ_ERR decide the
# query of the source-built name s; FAIL_CVC names a repo_cvc subcommand that
# fails.
STUB_REPO = r'''
repo_conary() {
    _log repo_conary "$@"
    case "$*" in
    "rq --labels") cat "$BOOT/stub-labels.txt" ;;
    "rq s --troves --all-versions --install-label localhost@bootstrap:fc45")
        echo "$SRC_RQ_ERR" >&2; return "$SRC_RQ_EXIT" ;;
    "rq group-bootstrap=localhost@bootstrap:fc45 --troves")
        cat "$BOOT/stub-group-troves.txt" ;;
    *) return 99 ;;
    esac
}
repo_cvc() {
    _log repo_cvc "$@"
    [ "$1" != "${FAIL_CVC:-}" ]
}
'''

ENTRIES = [manifest.Entry("aaa", "0", "1.0", "1.fc45", "aarch64", SHA),
           manifest.Entry("s", "0", "2.0", "1.fc45", "aarch64", SHA)]
NOTFOUND = "error: trove s was not found on path"


def run_script(tmp_path, mode="hosted", entries=ENTRIES, source_built="s\n",
               src_rq=(1, NOTFOUND), fail_cvc=""):
    """Run commit-group.sh; returns (process, calls.log text)."""
    w = script_copy(tmp_path, "commit-group.sh", STUB_REPO,
                    links=("group_state.py", "source_state.py"))
    (w / "source-built.txt").write_text(source_built)
    work = tmp_path / "work"
    work.mkdir()
    manifest.write_manifest(entries, str(work / "manifest.tsv"))
    boot = tmp_path / "boot"
    boot.mkdir()
    (boot / "stub-labels.txt").write_text(
        "conary=%s/2.5.9-1-1\n" % LABEL)
    (boot / "stub-group-troves.txt").write_text("")
    return run_copy(w, "commit-group.sh", boot, [work], REPO_MODE=mode,
                    REPO_LABEL=LABEL, SRC=str(tmp_path / "no-src"),
                    SRC_RQ_EXIT=str(src_rq[0]), SRC_RQ_ERR=src_rq[1],
                    FAIL_CVC=fail_cvc)


def test_source_built_name_missing_from_manifest_is_logged(tmp_path):
    p, calls = run_script(tmp_path, entries=ENTRIES[:1])
    assert "commit-group: s (source-built.txt) is not in" in p.stderr
    assert "not pinning it" in p.stderr
    assert "repo_conary rq s " not in calls          # skipped, not queried
    assert "commit-group: group-bootstrap " in p.stdout   # and the run went on


def test_hosted_without_source_build_stops_before_cvc(tmp_path):
    p, calls = run_script(tmp_path)
    assert p.returncode == 1
    assert ("s has no non-capsule build on the label; run the source stage "
            "first") in p.stderr
    assert "repo_cvc" not in calls
    assert "rq group-bootstrap=" not in calls


@pytest.mark.parametrize("mode", ["local", "hosted"])
def test_source_query_error_stops_before_cvc(tmp_path, mode):
    # local mode has no require-build behind it, so the error branch alone
    # keeps the capsule from being pinned in place of the source build
    p, calls = run_script(tmp_path, mode=mode, src_rq=(2, "boom"))
    assert p.returncode == 1
    assert ("commit-group: the query for s on %s failed (exit 2)" % LABEL
            in p.stderr)
    assert "repo_cvc" not in calls
    assert "rq group-bootstrap=" not in calls


@pytest.mark.parametrize("fail,later", [
    ("cook", ["rq group-bootstrap="]),
    ("commit", ["repo_cvc cook", "rq group-bootstrap="]),
])
def test_failed_cook_or_commit_runs_no_later_step(tmp_path, fail, later):
    p, calls = run_script(tmp_path, entries=ENTRIES[:1], fail_cvc=fail)
    assert p.returncode == 1
    assert "FAILED group-bootstrap, log" in p.stderr
    assert "repo_cvc %s" % fail in calls
    assert "cooked" not in p.stdout
    for step in later:
        assert step not in calls
