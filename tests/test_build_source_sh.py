"""build-source.sh: the mode handling that needs no container, and its shape."""
import os
import subprocess

import pytest

from script_stub import run_copy, script_copy, stub_tools

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "build-source.sh")
BASH = "/bin/bash" if os.path.exists("/bin/bash") else "bash"


def run(tmp_path, *args, **env):
    # a PATH with nothing on it but the shell's own builtins' needs: the local
    # mode must not call rmake, cvc or conary
    bin = tmp_path / "bin"
    bin.mkdir(exist_ok=True)
    for tool in ("rmake", "rmake-server", "rmake-node", "cvc", "conary"):
        p = bin / tool
        p.write_text("#!/bin/sh\necho CALLED %s >> %s/calls\nexit 9\n"
                     % (tool, tmp_path))
        p.chmod(0o755)
    e = {"PATH": "%s:/usr/bin:/bin" % bin, "HOME": str(tmp_path)}
    e.update(env)
    r = subprocess.run([BASH, SCRIPT, *args], env=e, capture_output=True,
                       text=True, stdin=subprocess.DEVNULL, timeout=60)
    return r


def test_local_mode_logs_a_skip_and_calls_nothing(tmp_path):
    r = run(tmp_path, str(tmp_path), REPO_MODE="local")
    assert r.returncode == 0, r.stderr
    assert "source: --repo local builds no source packages" in r.stdout
    assert "keeps the zlib-ng-compat capsule" in r.stdout
    assert not (tmp_path / "calls").exists()


def test_default_mode_is_local(tmp_path):
    r = run(tmp_path, str(tmp_path))
    assert r.returncode == 0, r.stderr
    assert "builds no source packages" in r.stdout


def test_usage_and_bad_mode(tmp_path):
    assert run(tmp_path).returncode == 2
    r = run(tmp_path, str(tmp_path), REPO_MODE="both")
    assert r.returncode == 2 and "REPO_MODE" in r.stderr


def test_no_tls_opt_out_and_no_password_on_a_command_line():
    text = open(SCRIPT).read() + open(os.path.join(HERE, "lib", "rmake.sh")).read()
    # the password is written by rMake's shared start-up library
    shared = os.path.join(os.environ.get("RMAKE_SRC") or "/rmake", "extra", "rmake-host.sh")
    if not os.path.exists(shared):
        pytest.skip("the rMake checkout (RMAKE_SRC, /rmake) is not mounted")
    text += open(shared).read()
    low = text.lower()
    for bad in ("--no-verify", "verify=false", "-k ", "--insecure", "sslverify",
                "tlsverify", "verify_off"):
        assert bad not in low, bad
    # the password is read from a file into a 0600 rc file, never echoed
    assert "echo \"$PW\"" not in text and "echo $PW" not in text
    assert "umask 077" in text


def test_runs_cvc_as_the_owner_not_as_root():
    text = open(SCRIPT).read()
    assert "setpriv" in text or "runuser" in text


# ---- hosted mode against stubs: which label the chroot is built against ----

TOOLS = "localhost@warren:tools"
STUB_RMAKE_LIB = r'''
rmake_prepare() { :; }
rmake_stop() { :; }
rmake_sampler_stop() { :; }
rmake_write_config() { echo "rmake_write_config $*" >> "$TEST_LOG"; exit 7; }
'''
STUB_COMMIT_SOURCE = r'''#!/bin/bash
echo "commit-source $*" >> "$TEST_LOG"
case $1 in
rq) case "$*" in
    *"$TOOLS_AT"*) echo "conary=$TOOLS_AT/1-1-1"; echo "conary-policy=$TOOLS_AT/1-1-1" ;;
    esac ;;
recipe-state) echo unchanged ;;
decision) printf 'build\tx\n' ;;
esac
'''


def hosted_run(tmp_path, tools_at):
    """build-source.sh in hosted mode, up to rmake_write_config (the stub
    library exits 7 there); the files it needs are stubs."""
    if os.getuid() == 0:
        pytest.skip("the stub owner of /build must not be root")
    w = script_copy(tmp_path, "build-source.sh", "", links=(
        "source_state.py", "source-built.txt",
        "recipes/zlib-ng-compat/zlib-ng-compat.recipe"))
    (w / "lib" / "rmake.sh").write_text(STUB_RMAKE_LIB)
    cs = w / "commit-source.sh"
    cs.write_text(STUB_COMMIT_SOURCE)
    boot = tmp_path / "boot"
    boot.mkdir()
    (tmp_path / "rmake" / "rmake").mkdir(parents=True)
    for f in ("ca.crt", "pw"):
        (tmp_path / f).write_text("x\n")
    stubs = stub_tools(tmp_path, {
        "id": "echo 0",
        "awk": "echo 0000000000200000",
        "getent": "exit 0",
        "stat": "echo %d:%d" % (os.getuid(), os.getgid()),
        "setpriv": 'while [ "$1" != env ]; do shift; done; exec "$@"',
    })
    log = tmp_path / "test.log"
    p, _ = run_copy(
        w, "build-source.sh", boot, [tmp_path], REPO_MODE="hosted",
        PATH="%s:%s" % (stubs, os.environ["PATH"]), RMAKE_SRC=str(tmp_path / "rmake"),
        REPO_CA=str(tmp_path / "ca.crt"), REPO_PWFILE=str(tmp_path / "pw"),
        TEST_LOG=str(log), TOOLS_AT=tools_at)
    return p, log.read_text() if log.exists() else ""


def test_hosted_uses_the_warren_tools_label(tmp_path):
    p, log = hosted_run(tmp_path, TOOLS)
    assert p.returncode == 7, p.stderr
    assert "commit-source rq conary conary-policy --install-label %s" % TOOLS in log
    assert "rmake:support" not in log
    assert ("rmake_write_config localhost@bootstrap:fc45 %s localhost@bootstrap:fc45 "
            "localhost@bootstrap:fc45-devel" % TOOLS) in log
    assert "source: conary and conary-policy found on %s" % TOOLS in p.stdout


def test_hosted_stops_when_the_tools_are_only_on_rmake_support(tmp_path):
    p, log = hosted_run(tmp_path, "localhost@rmake:support")
    assert p.returncode == 1
    assert TOOLS in p.stderr and "commit-tools.sh" in p.stderr
    assert "prep-hosted" not in p.stderr
    assert "rmake_write_config" not in log
