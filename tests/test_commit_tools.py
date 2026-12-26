"""commit-tools.sh: conary and conary-policy go to repo.warrenlinux.org@warren:tools only.

Runs a byte copy of the script against a stub lib/repo.sh and a stub
commit-conary.sh that only record calls; no server, no repository.
"""
import subprocess

from script_stub import script_copy, run_copy

TOOLS = "repo.warrenlinux.org@warren:tools"
STUB_REPO = r'''
repo_init() { mkdir -p "$BOOT/logs" "$BOOT/tmp" "$BOOT/checkouts"; _log repo_init REPO_LABEL=$REPO_LABEL; }
repo_conary() { _log repo_conary REPO_LABEL=$REPO_LABEL "$@"; cat "$BOOT/stub-rq.txt" 2>/dev/null || true; }
'''
STUB_COMMIT_CONARY = '''#!/bin/bash
echo "commit-conary REPO_LABEL=$REPO_LABEL BOOT=$BOOT $*" >> "$BOOT/calls.log"
'''


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   cwd=cwd, check=True, capture_output=True)


def setup(tmp_path):
    w = script_copy(tmp_path, "commit-tools.sh", STUB_REPO, links=(
        "conary_state.py", "capsules.py", "source_state.py",
        "recipes/conary-policy/conary-policy.recipe"))
    (w / "commit-conary.sh").write_text(STUB_COMMIT_CONARY)
    pol = tmp_path / "policy"
    (pol / "policy").mkdir(parents=True)
    (pol / "policy" / "x.py").write_text("x = 1\n")
    (pol / "Makefile").write_text("VERSION=1.4\nNAMEVER=x-$(VERSION)\n")
    git("init", "-q", cwd=pol)
    git("add", ".", cwd=pol)
    git("commit", "-q", "-m", "x", cwd=pol)
    commit = subprocess.run(["git", "-C", str(pol), "rev-parse", "--short=12", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()
    boot = tmp_path / "boot"
    (boot / "tools").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    return w, boot, work, pol, "1.4_git" + commit


def run(tmp_path, rq=None, mode="hosted", **env):
    w, boot, work, pol, version = setup(tmp_path)
    if rq is not None:
        (boot / "tools" / "stub-rq.txt").write_text(rq.replace("@V@", version))
    p, _ = run_copy(w, "commit-tools.sh", boot, [work], REPO_MODE=mode,
                    POLICY_SRC=str(pol), POLICY=str(pol / "policy"), **env)
    calls = boot / "tools" / "calls.log"
    return p, calls.read_text() if calls.exists() else "", version


def test_hosted_commits_on_the_tools_label_only(tmp_path):
    p, calls, v = run(tmp_path)
    assert p.returncode == 0, p.stderr
    assert "commit-conary REPO_LABEL=%s " % TOOLS in calls
    for verb in ("newpkg", "add", "commit", "cook"):
        assert "repo_cvc %s" % verb in calls, verb
    assert "newpkg --dir . conary-policy" in calls
    labels = {w.split("=", 1)[1] for l in calls.splitlines()
              for w in l.split() if w.startswith("REPO_LABEL=")}
    assert labels == {TOOLS}
    assert "fc45" not in calls and "rmake:support" not in calls
    # the stage's trees and logs are apart from the conary stage's
    assert "BOOT=%s/tools " % (tmp_path / "boot") in calls
    assert (work_of(tmp_path) / "tools" / "conary-policy" /
            ("conary-policy-%s.tar.gz" % v)).exists()


def work_of(tmp_path):
    return tmp_path / "work"


def test_label_is_pinned_not_inherited(tmp_path):
    p, calls, _ = run(tmp_path, REPO_LABEL="localhost@bootstrap:fc45")
    assert p.returncode == 0, p.stderr
    assert "fc45" not in calls
    assert "REPO_LABEL=%s" % TOOLS in calls


def test_current_label_skips(tmp_path):
    rq = ("conary-policy:source=%s/@V@-1\nconary-policy=%s/@V@-1-1\n"
          % (TOOLS, TOOLS))
    p, calls, v = run(tmp_path, rq=rq)
    assert p.returncode == 0, p.stderr
    assert "skip" in p.stdout and v in p.stdout
    for verb in ("newpkg", "commit", "cook"):
        assert "repo_cvc %s" % verb not in calls, verb


def test_source_without_binary_cooks_only(tmp_path):
    rq = "conary-policy:source=%s/@V@-1\n" % TOOLS
    p, calls, _ = run(tmp_path, rq=rq)
    assert p.returncode == 0, p.stderr
    assert "repo_cvc cook" in calls
    assert "newpkg" not in calls and "repo_cvc commit" not in calls


def test_local_mode_skips_and_calls_nothing(tmp_path):
    p, calls, _ = run(tmp_path, mode="local")
    assert p.returncode == 0, p.stderr
    assert "skip" in p.stdout
    assert calls == ""
