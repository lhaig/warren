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

STAGES = ["fetch", "recipes", "repo", "conary", "source", "group", "root", "image",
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
    rdevenv = tmp_path / "run-rmake"
    for p, name in ((devenv, "devenv"), (boot, "bootvm"), (rdevenv, "rdevenv")):
        p.write_text(STUB.replace('$STUB_NAME', name))
        p.chmod(0o755)
    # the real script copied next to a work/ of its own
    d = tmp_path / "distro"
    d.mkdir()
    (d / "run-proof.sh").write_text(open(SCRIPT).read())
    (d / "work").mkdir()
    e = dict(os.environ, CONARY_SRC=str(src), DEVENV=str(devenv), BOOT_VM=str(boot),
             RMAKE_DEVENV=str(rdevenv),
             STUB_DIR=str(stub), STUB_FAIL_MATCH="")
    e["_script"] = str(d / "run-proof.sh")
    # an exported REPO_MODE on the host must not switch the default tests
    e.pop("REPO_MODE", None)
    e.pop("REPO_URL", None)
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
        "devenv bash /distro/commit-tools.sh /distro/work",
        "rdevenv --root bash /distro/build-source.sh /distro/work",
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
    logs = sorted(os.listdir(os.path.join(work(env), "proof", "logs")),
                  key=lambda f: int(f.split("-")[0]))
    assert logs == ["%d-%s.log" % (i + 1, s) for i, s in enumerate(STAGES)]


def test_root_flag_only_on_root_and_image(env):
    run(env)
    with_root = [l.split(" | ")[0] for l in calls(env) if " --root " in l]
    assert len(with_root) == 3
    assert "build-source" in with_root[0] and "install-root" in with_root[1]
    assert "make-image" in with_root[2]


@pytest.mark.parametrize("k", range(len(STAGES)))
def test_stops_at_first_failure(env, k):
    marks = ["fetch-rpms", "make-capsules", "commit-capsules", "check-conary",
             "build-source", "commit-group", "install-root", "make-image", "qemu", "lima"]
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


def test_source_stage_stops_when_commit_tools_fails(env):
    rc, out = run(dict(env, STUB_FAIL_MATCH="commit-tools"))
    assert rc != 0 and "FAIL source" in out
    assert not any("build-source" in l for l in calls(env))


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


# --- hosted repository mode (5.9)

URL = "https://host.docker.internal:8443/conary/"
PW = "s3cr3t-tok-9f8a7b6c5d4e"
PREFIX = "env REPO_MODE=hosted REPO_URL=%s " % URL
REPO_USING = {"commit-capsules", "commit-conary", "commit-tools", "check-conary", "build-source",
              "commit-group", "install-root"}


def vm_files(env, pw=PW):
    d = os.path.join(work(env), "repo-vm")
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "ca.crt"), "w").write("CA\n")
    open(os.path.join(d, "admin-password"), "w").write(pw + "\n")


def argvs(env):
    return [x.split(" | ")[0] for x in calls(env)]


def test_hosted_flag_prefixes_exactly_the_repo_using_calls(env):
    vm_files(env)
    rc, out = run(env, "--repo", "hosted")
    assert rc == 0, out
    assert "run-proof: repository hosted %s" % URL in out
    a = argvs(env)
    assert len(a) == 12
    for line in a:
        uses = any(n in line for n in REPO_USING)
        assert (PREFIX in line) == uses, line
    assert "devenv --root %sbash /distro/install-root.sh /distro/work --force" % PREFIX in a
    assert "rdevenv --root %sbash /distro/build-source.sh /distro/work" % PREFIX in a
    assert "devenv %sbash /distro/commit-tools.sh /distro/work" % PREFIX in a
    assert a.index("devenv %sbash /distro/commit-tools.sh /distro/work" % PREFIX) + 1 == \
        a.index("rdevenv --root %sbash /distro/build-source.sh /distro/work" % PREFIX)
    assert "devenv %sbash /distro/commit-capsules.sh /distro/work" % PREFIX in a
    assert "devenv --root bash /distro/make-image.sh" in a


def test_repo_mode_env_equals_flag(env):
    vm_files(env)
    rc, out = run(env, "--repo", "hosted")
    flag = argvs(env)
    os.remove(os.path.join(env["STUB_DIR"], "calls.log"))
    rc, out = run(dict(env, REPO_MODE="hosted"))
    assert rc == 0, out
    assert argvs(env) == flag


def test_flag_wins_over_env(env):
    rc, out = run(dict(env, REPO_MODE="hosted"), "--repo", "local")
    assert rc == 0, out
    assert not any("REPO_MODE" in l for l in calls(env))
    assert "repository hosted" not in out


def test_local_mode_prints_nothing_extra_and_has_no_prefix(env):
    rc, out = run(env, "--repo", "local")
    assert rc == 0
    assert "repository" not in out
    assert not any("REPO_" in l for l in calls(env))


@pytest.mark.parametrize("args,e", [(["--repo", "bogus"], {}), ([], {"REPO_MODE": "bogus"}),
                                    (["--repo"], {})])
def test_bad_repo_mode_exits_2(env, args, e):
    rc, out = run(dict(env, **e), *args)
    assert rc == 2 and "usage" in out
    assert calls(env) == []


@pytest.mark.parametrize("url", ["http://host.docker.internal:8443/conary/",
                                 "https://h/conary/ x", "https://h/\nuser x y",
                                 "ftp://h/", "https://", "https://h:8443"])
def test_bad_repo_url_exits_2(env, url):
    vm_files(env)
    rc, out = run(dict(env, REPO_URL=url), "--repo", "hosted")
    assert rc == 2 and "REPO_URL" in out
    assert calls(env) == []


def test_repo_url_override_is_passed(env):
    vm_files(env)
    u = "https://127.0.0.1:9443/conary/"
    rc, out = run(dict(env, REPO_URL=u), "--repo", "hosted", "--only", "group")
    assert rc == 0, out
    assert argvs(env) == ["devenv env REPO_MODE=hosted REPO_URL=%s bash "
                          "/distro/commit-group.sh /distro/work" % u]


@pytest.mark.parametrize("missing", ["ca.crt", "admin-password"])
@pytest.mark.parametrize("empty", [False, True])
def test_missing_vm_files_exit_2_naming_the_file(env, missing, empty):
    vm_files(env)
    p = os.path.join(work(env), "repo-vm", missing)
    if empty:
        open(p, "w").close()
    else:
        os.remove(p)
    rc, out = run(env, "--repo", "hosted", "--only", "repo")
    assert rc == 2
    assert missing in out and "repo-vm.sh up" in out
    assert calls(env) == []


@pytest.mark.parametrize("stage", ["fetch", "recipes", "image", "boot-qemu"])
def test_hosted_non_repo_stages_do_not_need_the_files(env, stage):
    rc, out = run(env, "--repo", "hosted", "--only", stage)
    assert rc == 0, out
    assert not any("REPO_MODE" in l for l in calls(env))


def test_hosted_from_image_does_not_need_the_files(env):
    rc, out = run(env, "--repo", "hosted", "--from", "image")
    assert rc == 0, out


def test_hosted_from_group_needs_the_files(env):
    rc, out = run(env, "--repo", "hosted", "--from", "group")
    assert rc == 2 and "repo-vm.sh up" in out


def test_hosted_password_never_in_calls_logs_or_output(env):
    vm_files(env)
    rc, out = run(env, "--repo", "hosted")
    assert rc == 0, out
    assert PW not in out
    assert PW not in open(os.path.join(env["STUB_DIR"], "calls.log")).read()
    ld = os.path.join(work(env), "proof", "logs")
    for f in os.listdir(ld):
        assert PW not in open(os.path.join(ld, f)).read()


def test_hosted_stage_times_printed(env):
    vm_files(env)
    rc, out = run(env, "--repo", "hosted")
    for s in STAGES:
        assert "PASS %s (" % s in out
    assert "stage times" in out and "total" in out
    assert "repo " in out.split("stage times")[1]


def test_source_stage_needs_the_vm_files_in_hosted_mode(env):
    rc, out = run(env, "--repo", "hosted", "--only", "source")
    assert rc == 2 and "repo-vm.sh up" in out
    assert calls(env) == []


def test_hosted_from_source_checks_the_files(env):
    rc, out = run(env, "--repo", "hosted", "--from", "source")
    assert rc == 2 and "repo-vm.sh up" in out


def test_source_stage_in_local_mode_needs_no_files_and_has_no_prefix(env):
    rc, out = run(env, "--only", "source")
    assert rc == 0, out
    assert argvs(env) == ["devenv bash /distro/commit-tools.sh /distro/work",
                          "rdevenv --root bash /distro/build-source.sh /distro/work"]


def test_source_stage_runs_between_conary_and_group(env):
    rc, out = run(env)
    order = [m for m in out.splitlines() if m.startswith("run-proof: stage ") and m.split()[2].isdigit()]
    names = [m.split()[3].rstrip(",") for m in order]
    assert names == STAGES


def test_rmake_devenv_defaults_to_run_rmake_next_to_devenv_run(env, tmp_path):
    e = dict(env)
    del e["RMAKE_DEVENV"]
    src = e["CONARY_SRC"]
    # the default is $CONARY_SRC/devenv/run-rmake
    rr = os.path.join(src, "devenv", "run-rmake")
    open(rr, "w").write(open(e["DEVENV"]).read().replace('echo "devenv ', 'echo "rdevenv '))
    os.chmod(rr, 0o755)
    rc, out = run(e, "--only", "source")
    assert rc == 0, out
    assert argvs(e) == ["devenv bash /distro/commit-tools.sh /distro/work",
                        "rdevenv --root bash /distro/build-source.sh /distro/work"]
