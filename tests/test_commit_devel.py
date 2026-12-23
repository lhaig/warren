"""commit-devel.sh stops on a bad glibc pin and does not skip a re-pin.

A byte copy of the script runs against a stub lib/repo.sh with canned rq
output (see script_stub.py).  dnf and curl are stubs on PATH that log and
fail, so a run that gets past the idempotent skip ends at "dnf download
failed" without any network access.
"""
import hashlib
import os
import stat
import subprocess

import pytest

import capsules
import manifest
from script_stub import script_copy

SHA = "0" * 64
RT = "localhost@bootstrap:fc45"
DEV = RT + "-devel"

STUB_REPO = r'''
repo_conary() {
    _log repo_conary "$@"
    case "$*" in
    "rq --labels --install-label localhost@bootstrap:fc45") cat "$BOOT/stub-rq-runtime.txt" ;;
    "rq --ls --install-label localhost@bootstrap:fc45 glibc:source") cat "$BOOT/stub-glibc-ls.txt" ;;
    "rq --labels --install-label localhost@bootstrap:fc45-devel") cat "$BOOT/stub-rq-devel.txt" ;;
    "rq --ls --install-label localhost@bootstrap:fc45-devel") cat "$BOOT/stub-ls-devel.txt" ;;
    *) return 99 ;;
    esac
}
'''

ENTRIES = [manifest.Entry("glibc-devel", "0", "2.44", "3.fc45", "aarch64", SHA),
           manifest.Entry("make", "1", "4.4.1", "X.fc45", "aarch64", SHA)]


def run_script(tmp_path, runtime_release, devel_files=None, epochs=None,
               entries=ENTRIES, runtime_extra="", signatures=None, **env):
    """Run commit-devel.sh; the devel label holds ENTRIES, whose glibc-devel
    rpm file name is replaced by devel_files[name] where given; epochs is the
    stub's capsule_epochs.py output (default: the manifest's epochs; False:
    the stub fails); runtime_extra is added to the runtime label's list.  With
    signatures (what the stub rpm -K prints) the steps after the download run
    too: the real manifest.py, then stubs that log."""
    w = script_copy(tmp_path, "commit-devel.sh", STUB_REPO,
                    links=("manifest.py",))
    (w / "make-capsules.py").write_text("")
    (w / "commit-capsules.sh").write_text(
        'echo "commit-capsules $REPO_LABEL" >> "$BOOT/calls.log"\n')
    (w / "devel").mkdir()
    manifest.write_manifest(entries, str(w / "devel" / "manifest-devel.tsv"))
    boot = tmp_path / "boot"
    boot.mkdir()
    (boot / "stub-rq-runtime.txt").write_text(
        "glibc=%s/2.44-1-1\nbash=%s/5.2-1-1\n" % (RT, RT) + runtime_extra)
    (boot / "stub-glibc-ls.txt").write_text(
        "glibc-2.44-2.fc45.aarch64.rpm\nglibc-2.44-%s.aarch64.rpm\n"
        % runtime_release)
    rq, files = [], []
    for e in entries:
        v = capsules.conary_version(e.version)
        rq.append("%s:source=%s/%s-1\n%s=%s/%s-1-1\n"
                  % (e.name, DEV, v, e.name, DEV, v))
        files.append((devel_files or {}).get(e.name, manifest.filename(e)))
    (boot / "stub-rq-devel.txt").write_text("".join(rq))
    (boot / "stub-ls-devel.txt").write_text("\n".join(files) + "\n")
    if epochs is None:
        epochs = "".join("%s\t%s\t%s\n" % (e.name,
                                             capsules.conary_version(e.version),
                                             e.epoch) for e in entries)
    if epochs is not False:
        (boot / "stub-epochs.txt").write_text(epochs)

    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for tool in ("dnf", "curl"):
        f = stubs / tool
        f.write_text('#!/bin/sh\necho "%s $*" >> "$BOOT/calls.log"\nexit 1\n'
                     % tool)
        f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if signatures is not None:
        (boot / "stub-signatures.txt").write_text(signatures)
        f = stubs / "rpm"
        f.write_text('#!/bin/sh\necho "rpm $1" >> "$BOOT/calls.log"\n'
                     'cat "$BOOT/stub-signatures.txt"\n')
        f.chmod(0o755)
    base = {k: v for k, v in os.environ.items() if k != "DEVEL_RPM_POOL"}
    env = dict(base, BOOT=str(boot), REPO_MODE="hosted",
               PATH=str(stubs) + os.pathsep + os.environ["PATH"], **env)
    work = tmp_path / "work"
    p = subprocess.run(["bash", str(w / "commit-devel.sh"), str(work)],
                       env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=60)
    return p, (boot / "calls.log").read_text()


def test_runtime_glibc_release_differs_stops_before_commit(tmp_path):
    p, calls = run_script(tmp_path, "4.fc45")
    assert p.returncode != 0
    assert ("glibc-devel is not the glibc release on %s" % RT) in p.stderr
    assert ("glibc-devel is 2.44-3.fc45, the runtime glibc is 2.44-4.fc45"
            in p.stderr)
    assert "fc45-devel" not in calls
    assert "dnf" not in calls
    assert "repo_cvc" not in calls


def test_release_only_repin_is_not_skipped(tmp_path):
    # same Conary versions, so verify passes; only the rpm file name differs
    p, calls = run_script(
        tmp_path, "3.fc45",
        {"glibc-devel": "glibc-devel-2.44-2.fc45.aarch64.rpm"})
    assert "already holds" not in p.stderr
    assert p.returncode != 0
    assert "dnf download failed" in p.stderr
    assert any(l.startswith("dnf ") and " download " in l
               for l in calls.splitlines())
    assert "repo_cvc" not in calls


def test_label_holds_manifest_takes_skip(tmp_path):
    p, calls = run_script(tmp_path, "3.fc45")
    assert p.returncode == 0, p.stderr
    assert "already holds the 2 toolchain capsules" in p.stderr
    assert "dnf" not in calls
    assert "repo_cvc" not in calls


def test_epoch_only_change_is_not_skipped(tmp_path):
    # same Conary versions and rpm file names; only make's epoch differs
    p, calls = run_script(
        tmp_path, "3.fc45",
        epochs="glibc-devel\t2.44\t0\nmake\t4.4.1\t0\n")
    assert "already holds" not in p.stderr
    assert p.returncode != 0
    assert "dnf download failed" in p.stderr
    assert "capsule_epochs localhost@bootstrap:fc45-devel" in calls
    assert "repo_cvc" not in calls


def test_failing_epochs_query_stops_the_stage(tmp_path):
    # no stub-epochs.txt: the stub capsule_epochs.py exits 3
    p, calls = run_script(tmp_path, "3.fc45", epochs=False)
    assert p.returncode != 0
    assert "already holds" not in p.stderr
    assert "cannot read the capsule epochs" in p.stderr
    assert "dnf" not in calls and "repo_cvc" not in calls


def test_a_name_on_the_runtime_label_stops_before_anything(tmp_path):
    p, calls = run_script(tmp_path, "3.fc45",
                          runtime_extra="make=%s/4.4.1-1-1\n" % RT)
    assert p.returncode != 0
    assert "on the runtime label already: make" in p.stderr
    assert "a toolchain name is already on %s" % RT in p.stderr
    assert "already holds" not in p.stderr
    for later in ("fc45-devel", "dnf", "commit-capsules"):
        assert later not in calls, later


def staged_run(tmp_path, signatures):
    """A run whose rpms are all in the pool with the pinned sha256, up to
    commit-capsules.sh; signatures are the two lines of rpm -K."""
    tmp_path.mkdir(exist_ok=True)
    pool = tmp_path / "pool"
    pool.mkdir()
    entries = []
    for e in ENTRIES:
        data = ("rpm of " + e.name).encode()
        (pool / manifest.filename(e)).write_bytes(data)
        entries.append(e._replace(sha256=hashlib.sha256(data).hexdigest()))
    return run_script(
        tmp_path, "3.fc45", {"make": "make-4.4.1-W.fc45.aarch64.rpm"},
        entries=entries, DEVEL_RPM_POOL=str(pool),
        signatures="".join("%s: %s\n" % (manifest.filename(e), s)
                           for e, s in zip(entries, signatures)))


@pytest.mark.parametrize("second", [
    "digests SIGNATURES NOT OK", "digests OK",
    "digests signatures OK NOKEY", None])
def test_an_unsigned_rpm_stops_before_the_first_commit(tmp_path, second):
    ok = "digests signatures OK"
    p, calls = staged_run(tmp_path, [ok] + ([second] if second else []))
    assert "rpm -K" in calls
    assert p.returncode != 0
    assert "an rpm is not signed by a key the container trusts" in p.stderr
    assert "commit-capsules" not in calls
    # the positive control: both signed, the commit is reached
    p, calls = staged_run(tmp_path / "ok", [ok, ok])
    assert p.returncode == 0, p.stderr
    assert "commit-capsules %s" % DEV in calls
