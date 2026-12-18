"""rmake_scan_secret (lib/rmake.sh) finds the repository password in rMake's
logs and job databases, and the build stage in build-source.sh fails on a hit.

The function scans three hardcoded directories, so the test rewrites them to
temporary ones in a copy of the library.  The password is a generated dummy,
kept only in a 0600 file and in memory; nothing here prints or passes it on
a command line.
"""
import os
import secrets
import sqlite3
import subprocess

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(HERE, "lib", "rmake.sh")
BUILD = os.path.join(HERE, "build-source.sh")
BASH = "/bin/bash" if os.path.exists("/bin/bash") else "bash"
REAL_DIRS = {"/var/log/rmake": "log", "/srv/rmake": "srv",
             "/var/lib/rmake": "lib"}


class Secret(str):
    """A str that pytest's failure output cannot show."""
    def __repr__(self):
        return "<secret>"


@pytest.fixture
def env(tmp_path):
    for d in ("log", "srv", "lib", "scratch"):
        (tmp_path / d).mkdir()
    pw = Secret(secrets.token_hex(16))
    pwfile = tmp_path / "pw"
    fd = os.open(str(pwfile), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(pw)
    text = open(LIB).read()
    for real, name in REAL_DIRS.items():
        assert real in text, "rmake_scan_secret no longer scans %s" % real
        text = text.replace(real, str(tmp_path / name))
    for real in REAL_DIRS:
        assert real not in text
    lib = tmp_path / "rmake.sh"
    lib.write_text(text)
    # a clean tree: a log and a database without the password
    (tmp_path / "log" / "rmake-node.log").write_text("job started\n")
    con = sqlite3.connect(str(tmp_path / "srv" / "clean.db"))
    con.execute("create table t (v text)")
    con.execute("insert into t values ('nothing here')")
    con.commit()
    con.close()
    return tmp_path, pw, lib


def scan(tmp_path, lib):
    e = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
         "SCRATCH": str(tmp_path / "scratch"),
         "REPO_PWFILE": str(tmp_path / "pw")}
    r = subprocess.run([BASH, "-c", 'source "$1"; rmake_scan_secret', "x",
                        str(lib)], env=e, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0, r.stderr
    return int(r.stdout)


def plant_log(tmp_path, pw):
    (tmp_path / "log" / "rmake-server.log").write_text("login with %s\n" % pw)


def plant_db(tmp_path, pw):
    # UTF-16 text is invisible to the raw grep: only the dump path finds it
    con = sqlite3.connect(str(tmp_path / "lib" / "jobs.db"))
    con.execute("pragma encoding='UTF-16le'")
    con.execute("create table jobs (cfg text)")
    con.execute("insert into jobs values (?)", ("repo password " + pw,))
    con.commit()
    con.close()


def test_clean_tree_reports_zero(env):
    tmp_path, pw, lib = env
    assert scan(tmp_path, lib) == 0
    assert os.listdir(str(tmp_path / "scratch")) == []


def test_log_leak_is_reported(env):
    tmp_path, pw, lib = env
    plant_log(tmp_path, pw)
    assert scan(tmp_path, lib) == 1


def test_job_database_leak_is_reported(env):
    tmp_path, pw, lib = env
    plant_db(tmp_path, pw)
    assert scan(tmp_path, lib) == 1


def test_utf8_database_counts_file_and_row(env):
    tmp_path, pw, lib = env
    con = sqlite3.connect(str(tmp_path / "srv" / "clean.db"))
    con.execute("insert into t values (?)", (pw,))
    con.commit()
    con.close()
    assert scan(tmp_path, lib) == 2


def extract(pattern):
    out = subprocess.run(["sed", "-n", pattern, BUILD], capture_output=True,
                         text=True, stdin=subprocess.DEVNULL).stdout
    assert out.strip(), "build-source.sh no longer has %s" % pattern
    return out


def stage(tmp_path, lib):
    """The real die/log lines and the scan block of build-source.sh, which
    is top-level script code and so cannot be sourced whole."""
    helpers = extract('/^die()/p;/^log()/p')
    block = extract('/^if \\[ -n "\\$built_any" \\]; then/,/^fi$/p')
    assert "rmake_scan_secret" in block and "die" in block
    script = tmp_path / "stage.sh"
    script.write_text('set -u\nsource "%s"\n%s\nbuilt_any=1\n%s' %
                      (lib, helpers, block))
    return script


def run_stage(tmp_path, script):
    e = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
         "SCRATCH": str(tmp_path / "scratch"),
         "REPO_PWFILE": str(tmp_path / "pw")}
    return subprocess.run([BASH, str(script)], env=e, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=60)


def test_build_stage_passes_on_a_clean_tree(env):
    tmp_path, pw, lib = env
    r = run_stage(tmp_path, stage(tmp_path, lib))
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("plant", [plant_log, plant_db])
def test_build_stage_fails_on_a_leak(env, plant):
    tmp_path, pw, lib = env
    plant(tmp_path, pw)
    r = run_stage(tmp_path, stage(tmp_path, lib))
    assert r.returncode != 0
    assert "the repository password is in rMake's files" in r.stderr
