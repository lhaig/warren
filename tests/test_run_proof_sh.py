"""run-proof.sh with a stub DEVENV and a stub BOOT_VM.

Nothing real runs: the stubs record argv, cwd and whether stdin was at EOF
(/dev/null) and can be told to fail on a stage.  The tests run on the host
(bash 3.2) and in the container.
"""
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "run-proof.sh")
BASH = "/bin/bash" if os.path.exists("/bin/bash") else "bash"

STAGES = ["fetch", "recipes", "repo", "conary", "group", "root", "image",
          "boot-qemu", "boot-lima"]

STUB = r"""#!/bin/bash
# stdin: a runner that forgot </dev/null leaves the pipe open and read times out
if read -t 1 _x; then in=data; else
    if [ $? -gt 128 ]; then in=open; else in=eof; fi
fi
echo "$STUB_NAME $* | cwd=$PWD | stdin=$in" >> "$STUB_DIR/calls.log"
for i in $(seq 1 60); do echo "stub line $i"; done
case "$*" in
    *"$STUB_FAIL_MATCH"*) [ -n "${STUB_FAIL_MATCH:-}" ] && exit "${STUB_FAIL_RC:-3}" ;;
esac
exit 0
"""


@pytest.fixture
def env(tmp_path):
    src = tmp_path / "conary"
    (src / "devenv").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    stub = tmp_path / "stub"
    stub.mkdir()
    devenv = src / "devenv" / "run"
    boot = tmp_path / "boot-vm.sh"
    for p, name in ((devenv, "devenv"), (boot, "bootvm")):
        p.write_text(STUB.replace('$STUB_NAME', name))
        p.chmod(0o755)
    # the real script copied next to a work/ of its own
    d = tmp_path / "distro"
    d.mkdir()
    (d / "run-proof.sh").write_text(open(SCRIPT).read())
    (d / "work").mkdir()
    e = dict(os.environ, CONARY_SRC=str(src), DEVENV=str(devenv), BOOT_VM=str(boot),
             STUB_DIR=str(stub), STUB_FAIL_MATCH="")
    e["_script"] = str(d / "run-proof.sh")
    return e


def run(env, *args):
    e = dict(env)
    script = e.pop("_script")
    # stdin is a pipe whose write end stays open (communicate() would close
    # it), so a stage run without </dev/null never sees EOF
    r, w = os.pipe()
    try:
        p = subprocess.Popen([BASH, script, *args], env=e, stdin=r,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out, _ = p.communicate(timeout=120)
    finally:
        os.close(r)
        os.close(w)
    return p.returncode, out


def calls(env):
    path = os.path.join(env["STUB_DIR"], "calls.log")
    return open(path).read().splitlines() if os.path.exists(path) else []


def work(env):
    return os.path.join(os.path.dirname(env["_script"]), "work")


def test_all_stages_in_order_with_exact_argv(env):
    rc, out = run(env)
    assert rc == 0, out
    assert "ALL STAGES PASSED" in out
    for s in STAGES:
        assert "PASS %s (" % s in out
    c = calls(env)
    src = env["CONARY_SRC"]
    cw = os.path.realpath(src)
    assert [x.split(" | ")[0] for x in c] == [
        "devenv bash /distro/fetch-rpms.sh /distro/roots.txt /distro/work",
        "devenv python3 /distro/make-capsules.py /distro/work",
        "devenv bash /distro/commit-capsules.sh /distro/work",
        "devenv bash /distro/commit-conary.sh /distro/work",
        "devenv bash /distro/check-conary.sh",
        "devenv bash /distro/commit-group.sh /distro/work",
        "devenv --root bash /distro/install-root.sh /distro/work --force",
        "devenv --root bash /distro/make-image.sh",
        "bootvm qemu %s/image.raw" % os.path.realpath(work(env)),
        "bootvm lima %s/image.raw" % os.path.realpath(work(env)),
    ]
    for line in c[:8]:
        assert "cwd=%s" % cw in line
    assert all(l.endswith("stdin=eof") for l in c), c
    # one log per stage
    logs = sorted(os.listdir(os.path.join(work(env), "proof", "logs")))
    assert logs == ["%d-%s.log" % (i + 1, s) for i, s in enumerate(STAGES)]


def test_root_flag_only_on_root_and_image(env):
    run(env)
    with_root = [l.split(" | ")[0] for l in calls(env) if " --root " in l]
    assert len(with_root) == 2
    assert "install-root" in with_root[0] and "make-image" in with_root[1]


@pytest.mark.parametrize("k", range(len(STAGES)))
def test_stops_at_first_failure(env, k):
    marks = ["fetch-rpms", "make-capsules", "commit-capsules", "check-conary",
             "commit-group", "install-root", "make-image", "qemu", "lima"]
    e = dict(env, STUB_FAIL_MATCH=marks[k], STUB_FAIL_RC="7")
    rc, out = run(e)
    assert rc == 7
    assert "FAIL %s (rc=7)" % STAGES[k] in out
    assert "stub line 60" in out and "stub line 21" in out
    assert "stub line 20\n" not in out  # only the last 40 lines
    assert "%d-%s.log" % (k + 1, STAGES[k]) in out
    assert "ALL STAGES PASSED" not in out
    for later in STAGES[k + 1:]:
        assert "PASS %s" % later not in out and "FAIL %s" % later not in out
    ran = [l for l in calls(env)]
    assert not any(marks[j] in l for l in ran for j in range(k + 1, len(STAGES))
                   if marks[j] not in marks[k])


def test_conary_stage_check_not_run_after_commit_failure(env):
    rc, out = run(dict(env, STUB_FAIL_MATCH="commit-conary"))
    assert rc != 0 and "FAIL conary" in out
    assert not any("check-conary" in l for l in calls(env))


def test_from_runs_selected_stages_only(env):
    rc, out = run(env, "--from", "boot-qemu")
    assert rc == 0
    assert [l.split()[1] for l in calls(env)] == ["qemu", "lima"]
    assert "SELECTED STAGES PASSED" in out and "ALL STAGES PASSED" not in out


def test_only_runs_one_stage(env):
    rc, out = run(env, "--only", "group")
    assert rc == 0
    assert [l.split(" | ")[0] for l in calls(env)] == [
        "devenv bash /distro/commit-group.sh /distro/work"]
    assert "SELECTED STAGES PASSED: group" in out and "ALL STAGES PASSED" not in out


@pytest.mark.parametrize("args", [["--only", "nope"], ["--from", "nope"],
                                   ["--from", "fetch", "--only", "group"],
                                   ["--bogus"], ["--only"], ["extra"]])
def test_usage_errors_exit_2(env, args):
    rc, out = run(env, *args)
    assert rc == 2 and "usage" in out
    assert calls(env) == []


def test_missing_devenv_is_an_error(env):
    rc, out = run(dict(env, CONARY_SRC="/nonexistent"), "--only", "fetch")
    assert rc == 2 and "devenv/run" in out


def test_dirty_checkout_warns_before_conary_stage(env):
    src = env["CONARY_SRC"]
    open(os.path.join(src, "f"), "w").write("x")
    subprocess.run(["git", "-C", src, "add", "f"], check=True)
    rc, out = run(env, "--only", "conary")
    assert rc == 0
    assert "WARNING" in out and "uncommitted" in out
    rc, out = run(env, "--only", "group")
    assert "WARNING" not in out


def test_clean_removes_only_the_listed_paths(env):
    w = work(env)
    gone = ["rpms", "rpms.new", "recipes", "conary", "group-bootstrap", "proof"]
    gone_files = ["manifest.tsv", "manifest.tsv.pending", "image.raw", "image.raw.tmp",
                  "image.env", "boot-qemu.log", "boot-lima.log", "lima-x.yaml"]
    keep = ["t_small", "keep.txt", "diag.log", "stage2.log", "work.prev-1"]
    for d in gone + keep:
        os.makedirs(os.path.join(w, d))
        open(os.path.join(w, d, "f"), "w").write("x")
    for f in gone_files:
        open(os.path.join(w, f), "w").write("x")
    rc, out = run(env, "--clean", "--only", "fetch")
    assert rc == 0, out
    left = sorted(os.listdir(w))
    assert left == sorted(keep + ["proof"]), left
    # proof/ holds this run's logs only
    assert os.listdir(os.path.join(w, "proof", "logs")) == ["1-fetch.log"]
    c = calls(env)
    reset = [l for l in c if "rm" in l.split(" | ")[0]]
    assert len(reset) == 1
    argv = reset[0].split(" | ")[0]
    assert argv.startswith("devenv --root ")
    for p in ("/build/bootstrap", "/build/image-work", "/build/image.raw"):
        assert p in argv
    assert "/build/*" not in argv and "/build " not in argv + " "
    assert "dnf" not in argv


def test_clean_alone_runs_all_stages(env):
    rc, out = run(env, "--clean")
    assert rc == 0 and "ALL STAGES PASSED" in out


def test_clean_refuses_when_work_is_not_the_scripts_work(env):
    rc, out = run(dict(env, WORK="/"), "--clean")
    assert rc == 2
    rc, out = run(dict(env, WORK=""), "--clean")
    assert rc == 2
    assert calls(env) == []


def test_time_table_printed(env):
    rc, out = run(env)
    assert "total" in out.lower()


def test_missing_work_dir_is_created(env):
    shutil.rmtree(work(env))
    rc, out = run(env, "--only", "fetch")
    assert rc == 0, out
    assert os.path.isdir(work(env))
