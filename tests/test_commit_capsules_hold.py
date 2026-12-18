"""commit-capsules.sh stops on a hold row before any commit or cook.

The script sources lib/repo.sh from its own directory, so the test runs a
byte copy of it in a scratch directory with a stub lib/repo.sh that only
records calls.  capsule_state.py is symlinked from the real tree, so the gate
sees the real plan output.  Nothing starts a server or touches a repository.
"""
import os
import shutil
import subprocess

import manifest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHA = "0" * 64

STUB_REPO = r'''
: "${BOOT:?}"
REPO_LABEL=localhost@bootstrap:fc45
_log() { echo "$*" >> "$BOOT/calls.log"; }
repo_init() { mkdir -p "$BOOT/logs" "$BOOT/tmp" "$BOOT/checkouts"; _log repo_init; }
repo_start() { _log repo_start; }
repo_stop() { _log repo_stop; }
repo_cvc() { _log repo_cvc "$@"; }
repo_conary() {
    _log repo_conary "$@"
    case "$*" in
    "rq --labels") cat "$BOOT/stub-rq.txt" ;;
    "rq --ls") cat "$BOOT/stub-ls.txt" ;;
    esac
}
'''


def test_hold_row_exits_nonzero_before_any_commit(tmp_path):
    w = tmp_path / "w"
    (w / "lib").mkdir(parents=True)
    shutil.copy(os.path.join(HERE, "commit-capsules.sh"), w)
    (w / "lib" / "repo.sh").write_text(STUB_REPO)
    os.symlink(os.path.join(HERE, "capsule_state.py"), w / "capsule_state.py")
    (w / "source-built.txt").write_text("s\n")

    boot = tmp_path / "boot"
    boot.mkdir()
    label = "localhost@bootstrap:fc45"
    (boot / "stub-rq.txt").write_text(
        "s:source=%s/1.0-2\ns=%s/1.0-2-1\n" % (label, label))
    # no rpm among the files: the source-built name is held
    (boot / "stub-ls.txt").write_text("1.0.tar.gz\ns.recipe\n/usr/lib/x\n")

    work = tmp_path / "work"
    work.mkdir()
    manifest.write_manifest(
        [manifest.Entry("s", "0", "1.1", "1.fc45", "aarch64", SHA)],
        str(work / "manifest.tsv"))

    p = subprocess.run(["bash", str(w / "commit-capsules.sh"), str(work)],
                       env=dict(os.environ, BOOT=str(boot)),
                       capture_output=True, text=True, timeout=60)

    assert p.returncode != 0
    assert ("commit-capsules: s is built from source and the manifest "
            "wants 1.1") in p.stderr
    assert "capsules, label" not in p.stdout
    assert "s\t1.1\thold" in (boot / "plan.tsv").read_text()
    calls = (boot / "calls.log").read_text()
    assert "repo_cvc" not in calls
    assert "repo_stop" in calls
