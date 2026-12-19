"""install-root.sh in hosted mode leaves no ROOT.ok after a failure.

A byte copy of the script runs against a stub lib/repo.sh and PATH stubs for
id (so the root gate passes unprivileged), rpm and chroot; see script_stub.py.
The fixture is green in local mode (the positive control), so each failure
test fails only through the guard it names.  The source-built name s is
installed as a capsule, so check 3 never needs glibc's rpm.
"""
import os

import pytest

import manifest
from script_stub import run_copy, script_copy, stub_tools

SHA = "0" * 64
LABEL = "localhost@bootstrap:fc45"
ENTRIES = [manifest.Entry("aaa", "0", "1.0", "1.fc45", "aarch64", SHA),
           manifest.Entry("s", "0", "2.0", "1.fc45", "aarch64", SHA)]

# The update fills ROOT/etc even when it fails, so in local mode (green
# fixture) only the update guard stops a run that would write ROOT.ok.  The query lists manifest + 2 troves; s has an :rpm component.
STUB_REPO = r'''
repo_conary() {
    _log repo_conary "$@"
    case "$*" in
    "update group-bootstrap=$REPO_LABEL --root $ROOT")
        mkdir -p "$ROOT/etc"
        printf 'root:x:0:0::/root:/bin/sh\nsshd:x:74:74::/:/sbin/nologin\nsystemd-x:x:990:990::/:/sbin/nologin\n' > "$ROOT/etc/passwd"
        printf 'root:x:0:\nsshd:x:74:\nsystemd-x:x:990:\n' > "$ROOT/etc/group"
        return "${UPDATE_RC:-0}" ;;
    "query --root $ROOT") cat "$BOOT/stub-query.txt" ;;
    "query s --troves --root $ROOT") printf 's=2.0-1-1\n  s:rpm=2.0-1-1\n' ;;
    "query aaa --troves --root $ROOT") printf 'aaa=1.0-1-1\n  aaa:rpm=1.0-1-1\n' ;;
    "verify --all --root $ROOT") ;;
    *) return 99 ;;
    esac
}
'''

TOOLS = {
    "id": '[ "$1" = -u ] && { echo 0; exit 0; }; exec /usr/bin/id "$@"',
    "rpm": 'case "$*" in *FILEFLAGS*) ;; *) cat "$BOOT/stub-rpmqa.txt" ;; esac',
    "chroot": 'case "$*" in *--version*) echo 2.5.9 ;; '
              '*) cat "$BOOT/stub-query.txt" ;; esac',
}


def run_script(tmp_path, mode, update_rc=0, stale_marker=False):
    """Run install-root.sh; returns (process, calls.log text, ROOT.ok path)."""
    w = script_copy(tmp_path, "install-root.sh", STUB_REPO,
                    links=("lib/root_guard.sh", "root_checks.py",
                           "source_state.py"))
    (w / "source-built.txt").write_text("s\n")
    work = tmp_path / "work"
    work.mkdir()
    manifest.write_manifest(ENTRIES, str(work / "manifest.tsv"))
    boot = tmp_path / "boot"
    boot.mkdir()
    (boot / "stub-query.txt").write_text(
        "".join("%s=1-1-1\n" % n for n in ("aaa", "s", "conary", "group")))
    (boot / "stub-rpmqa.txt").write_text(
        "".join("%s\t%s\t%s\t%s\t%s\n" % (e.name, e.epoch, e.version,
                                          e.release, e.arch)
                for e in ENTRIES))
    root = tmp_path.resolve() / "root"     # the update stub fills it
    marker = tmp_path.resolve() / "root.ok"
    if stale_marker:
        marker.write_text("")
    stubs = stub_tools(tmp_path, TOOLS)
    env = dict(REPO_MODE=mode, REPO_LABEL=LABEL, ROOT=str(root),
               UPDATE_RC=str(update_rc),
               PATH=str(stubs) + os.pathsep + os.environ["PATH"])
    p, calls = run_copy(w, "install-root.sh", boot, [work], **env)
    return p, calls, marker


def test_green_fixture_writes_the_marker(tmp_path):
    p, calls, marker = run_script(tmp_path, "local")
    assert p.returncode == 0, p.stdout + p.stderr
    assert marker.exists()
    assert "check ok: 2 rpm -qa NEVRAs equal the manifest" in p.stdout


@pytest.mark.parametrize("mode", ["local", "hosted"])
def test_failed_update_leaves_no_marker_and_runs_no_check(tmp_path, mode):
    p, calls, marker = run_script(tmp_path, mode, update_rc=3,
                                  stale_marker=True)
    assert p.returncode == 1
    assert "install-root: FAILED (exit 3 after" in p.stderr
    assert not marker.exists()
    assert "repo_conary update" in calls
    for later in ("repo_conary query", "repo_conary verify", "rpm ", "chroot "):
        assert later not in calls


def test_hosted_capsule_instead_of_source_build_leaves_no_marker(tmp_path):
    p, calls, marker = run_script(tmp_path, "hosted", stale_marker=True)
    assert p.returncode == 1
    assert "source-built s is not installed as a non-capsule trove" in p.stdout
    assert "CHECK FAILED: 2 rpm -qa NEVRAs equal the manifest" in p.stdout
    assert "install-root: 1 check(s) FAILED" in p.stderr
    assert not marker.exists()
