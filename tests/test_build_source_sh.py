"""build-source.sh: the mode handling that needs no container, and its shape."""
import os
import subprocess

import pytest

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
