"""rmake_scan_secret (lib/rmake.sh) finds the repository password and the bus
private keys in rMake's logs and job databases, and the build stage in
build-source.sh fails on a hit.  rmake_write_config makes the bus certificates
and writes the settings into the three configurations.

The scan (rMake's extra/rmake-host.sh, sourced by lib/rmake.sh) reads the
directories in RMAKE_SCAN_DIRS, which the tests point at temporary ones; a
test pins the default to the three real directories.  The password is a generated dummy,
kept only in a 0600 file and in memory; nothing here prints or passes it on
a command line.  The bus keys are real throwaway keys made by rMake's
commands/rmake-bus-certs (RMAKE_SRC, default /rmake, the rMake checkout in the
container); the tests are skipped where that checkout is not mounted.
"""
import os
import secrets
import sqlite3
import subprocess
import sys

import pytest

import repository

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(HERE, "lib", "rmake.sh")
BUILD = os.path.join(HERE, "build-source.sh")
RMAKE_SRC = os.environ.get("RMAKE_SRC") or "/rmake"
BUS_CMD = os.path.join(RMAKE_SRC, "commands", "rmake-bus-certs")
BASH = "/bin/bash" if os.path.exists("/bin/bash") else "bash"
pytestmark = pytest.mark.skipif(
    not os.path.exists(BUS_CMD),
    reason="the rMake checkout (RMAKE_SRC, /rmake) is not mounted")
REAL_DIRS = ["/var/log/rmake", "/srv/rmake", "/var/lib/rmake"]


def bus_cmd(*args):
    """rMake's certificate script; fails the test on an error, prints
    nothing."""
    r = subprocess.run([sys.executable, BUS_CMD] + [str(a) for a in args],
                       capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    return r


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
    lib = LIB
    # a clean tree: a log and a database without the password
    (tmp_path / "log" / "rmake-node.log").write_text("job started\n")
    # the bus certificates, outside the scanned directories and the scratch
    bus = tmp_path / "bus"
    bus_cmd("ca", bus)
    bus_cmd("server", bus)
    bus_cmd("node", bus, "source-node")
    bus_cmd("client", bus, "cli")
    con = sqlite3.connect(str(tmp_path / "srv" / "clean.db"))
    con.execute("create table t (v text)")
    con.execute("insert into t values ('nothing here')")
    con.commit()
    con.close()
    return tmp_path, pw, lib


def scan_env(tmp_path):
    return {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
            "SCRATCH": str(tmp_path / "scratch"),
            "REPO_PWFILE": str(tmp_path / "pw"),
            "RMAKE_SRC": RMAKE_SRC, "RMAKE_BUS_DIR": str(tmp_path / "bus"),
            "RMAKE_SCAN_DIRS": " ".join(str(tmp_path / d)
                                        for d in ("log", "srv", "lib"))}


def scan_proc(tmp_path, lib):
    return subprocess.run([BASH, "-c", 'source "$1"; rmake_scan_secret', "x",
                           str(lib)], env=scan_env(tmp_path),
                          capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60)


def scan(tmp_path, lib):
    r = scan_proc(tmp_path, lib)
    assert r.returncode == 0, r.stderr
    return int(r.stdout)


def plant_log(tmp_path, pw):
    (tmp_path / "log" / "rmake-server.log").write_text("login with %s\n" % pw)


def bus_key_line(tmp_path, name="source-node"):
    """One full base64 body line of a bus private key, masked in output."""
    lines = [l for l in (tmp_path / "bus" / (name + ".key")).read_text()
             .splitlines() if len(l) == 64]
    assert lines
    return Secret(lines[0])


def plant_key_log(tmp_path, pw):
    (tmp_path / "log" / "rmake-node.log").write_text(
        "key dump %s\n" % bus_key_line(tmp_path))


def plant_key_db(tmp_path, pw):
    con = sqlite3.connect(str(tmp_path / "lib" / "jobs.db"))
    con.execute("pragma encoding='UTF-16le'")
    con.execute("create table jobs (cfg text)")
    con.execute("insert into jobs values (?)",
                ("bus key " + bus_key_line(tmp_path, "server"),))
    con.commit()
    con.close()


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


@pytest.mark.parametrize("name", ["ca", "server", "source-node", "cli"])
def test_every_bus_key_in_a_log_is_reported(env, name):
    tmp_path, pw, lib = env
    (tmp_path / "log" / "rmake-server.log").write_text(
        "oops %s\n" % bus_key_line(tmp_path, name))
    assert scan(tmp_path, lib) == 1


def test_bus_key_in_a_job_database_row_is_reported(env):
    tmp_path, pw, lib = env
    plant_key_db(tmp_path, pw)
    assert scan(tmp_path, lib) == 1


def test_bus_certificates_and_the_key_header_are_not_a_leak(env):
    tmp_path, pw, lib = env
    (tmp_path / "log" / "rmake-server.log").write_text(
        (tmp_path / "bus" / "server.crt").read_text() +
        "-----BEGIN PRIVATE KEY-----\n==\n-----END PRIVATE KEY-----\n")
    assert scan(tmp_path, lib) == 0


def test_scan_fails_without_bus_key_material(env):
    tmp_path, pw, lib = env
    for p in (tmp_path / "bus").glob("*.key"):
        p.unlink()
    r = scan_proc(tmp_path, lib)
    assert r.returncode != 0
    assert r.stdout.strip() == ""
    assert "no bus key material" in r.stderr
    assert os.listdir(str(tmp_path / "scratch")) == []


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
    assert "rmake_sampler_stop" in block and "argv.hits" in block
    script = tmp_path / "stage.sh"
    # the sampler runs in the real stage; here it is a stub and the hits file
    # is whatever the test planted
    script.write_text('set -u\nsource "%s"\n%s\nrmake_sampler_stop() { :; }\n'
                      ': >> "$SCRATCH/argv.hits"\nbuilt_any=1\n%s' %
                      (lib, helpers, block))
    return script


def run_stage(tmp_path, script):
    return subprocess.run([BASH, str(script)], env=scan_env(tmp_path),
                          capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60)


def test_build_stage_passes_on_a_clean_tree(env):
    tmp_path, pw, lib = env
    r = run_stage(tmp_path, stage(tmp_path, lib))
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("plant", [plant_log, plant_db, plant_key_log,
                                   plant_key_db])
def test_build_stage_fails_on_a_leak(env, plant):
    tmp_path, pw, lib = env
    plant(tmp_path, pw)
    r = run_stage(tmp_path, stage(tmp_path, lib))
    assert r.returncode != 0
    assert "the repository password or a bus private key is in rMake's files" in r.stderr
    assert "BEGIN" not in r.stderr and "BEGIN" not in r.stdout


def test_build_stage_fails_on_an_argv_hit(env):
    tmp_path, pw, lib = env
    (tmp_path / "scratch" / "argv.hits").write_text("4242:rmake-node\n"
                                                    "4242:rmake-node\n")
    r = run_stage(tmp_path, stage(tmp_path, lib))
    assert r.returncode != 0
    assert "rMake processes with the repository password or a bus private key in argv: 1" in r.stdout
    assert "argv leak: 4242:rmake-node" in r.stderr
    assert "in a process's argv" in r.stderr


def test_build_stage_reports_zero_argv_hits(env):
    tmp_path, pw, lib = env
    r = run_stage(tmp_path, stage(tmp_path, lib))
    assert r.returncode == 0, r.stderr
    assert "in argv: 0" in r.stdout


def test_default_scan_directories_are_the_three_real_ones():
    r = subprocess.run([BASH, "-c", 'source "$1"; printf "%s" "$RMAKE_SCAN_DIRS"',
                        "x", LIB], env={"PATH": "/usr/bin:/bin",
                                        "RMAKE_SRC": RMAKE_SRC},
                       capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == REAL_DIRS


def test_build_source_does_not_take_the_scan_directories_from_the_environment():
    text = open(BUILD).read()
    assert text.index("unset RMAKE_SCAN_DIRS") < text.index('. "$HERE/lib/rmake.sh"')


def test_library_is_a_clear_error_without_the_shared_file(tmp_path):
    r = subprocess.run([BASH, "-c", 'source "$1"', "x", LIB],
                       env={"PATH": "/usr/bin:/bin", "RMAKE_SRC": str(tmp_path)},
                       capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    assert r.returncode != 0
    assert "extra/rmake-host.sh is missing" in r.stderr


# -- the bus bind check and the argv sampler of the source stage --------------

def test_start_rmake_runs_the_sampler_and_the_bind_check():
    text = open(BUILD).read()
    body = text[text.index("start_rmake() {"):text.index("# wait_job")]
    order = [body.index(s) for s in (
        "rmake_secret_pattern", "rmake_argv_control", "rmake_sampler_start",
        "rmake_start ", "rmake_check_bus_bind 127.0.0.1")]
    assert order == sorted(order)
    assert "message bus bound to" in body
    assert "rmake_sampler_stop" in text[text.index("cleanup() {"):text.index("trap cleanup")]


def test_argv_sampler_finds_a_canary_process_through_the_library(tmp_path):
    pat = tmp_path / "pattern"
    pat.write_text("canary-warren-sampler\n")
    out = tmp_path / "hits"
    script = ('source "$1"; rmake_sampler_start "$2" "$3"\n'
              'bash -c \'exec -a "$0" sleep 5\' "$CANARY" & p=$!\n'
              'sleep 1.5; rmake_sampler_stop; echo $p; kill $p; true')
    r = subprocess.run([BASH, "-c", script, "x", LIB, str(pat), str(out)],
                       env={"PATH": "/usr/bin:/bin", "RMAKE_SRC": RMAKE_SRC,
                            "CANARY": "canary-warren-sampler"},
                       capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "%s:sleep" % r.stdout.split()[0] in out.read_text().split()


def bind_check(port):
    return subprocess.run([BASH, "-c", 'source "$1"; rmake_check_bus_bind 127.0.0.1 "$2"',
                           "x", LIB, str(port)],
                          env={"PATH": "/usr/bin:/bin", "RMAKE_SRC": RMAKE_SRC},
                          capture_output=True, text=True,
                          stdin=subprocess.DEVNULL)


def test_bus_bind_check_through_the_library():
    import socket
    s = socket.socket()
    s.bind(("0.0.0.0", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        r = bind_check(port)
        assert r.returncode != 0 and r.stdout.startswith("open ")
        s.close()
        s = socket.socket()
        s.bind(("127.0.0.1", port))
        s.listen(1)
        r = bind_check(port)
        assert (r.returncode, r.stdout) == (0, "127.0.0.1\n")
    finally:
        s.close()


# -- rmake_write_config ----------------------------------------------------

def write_config(tmp_path, bus=None, extra=""):
    scratch = tmp_path / "scratch"
    pwfile = tmp_path / "pw"
    e = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
         "SCRATCH": str(scratch), "REPO_PWFILE": str(pwfile),
         "RMAKE_SRC": RMAKE_SRC, "REPO_URL": "https://repo.example:8443/c/",
         "REPO_CA": "/ca.crt", "REPO_ARCH": "x86_64", "POLICY": "/policy"}
    if bus:
        e["RMAKE_BUS_DIR"] = str(bus)
    # chown to the rmake user is not possible here: record it instead
    script = ('chown() { echo "$*" >> "$SCRATCH/../chown.log"; }\n'
              'source "$1"\n%s\nrmake_write_config lbl "ilp"\n' % extra)
    r = subprocess.run([BASH, "-c", script, "x", LIB], env=e,
                       capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0, r.stderr
    return r


def settings(path):
    out = {}
    for line in path.read_text().splitlines():
        parts = line.split()
        if parts and parts[0].startswith("messageBus"):
            out[parts[0]] = parts[1]
    return out


def test_write_config_names_both_hosts_of_the_repository(env):
    tmp_path, pw, lib = env
    write_config(tmp_path)
    hosts = [repository.CAPSULE_HOST, repository.WARREN_HOST]

    def found(name, key):
        text = (tmp_path / "scratch" / name).read_text()
        return [line.split()[1:] for line in text.splitlines()
                if line.split()[:1] == [key]]

    assert found("rmakerc", "repositoryMap") == [
        [host, "https://repo.example:8443/c/"] for host in hosts]
    for name, key in (("rmakerc", "user"), ("serverrc", "reposUser")):
        accounts = [a for a in found(name, key) if a[0] in hosts]
        assert [a[:2] for a in accounts] == [[h, "admin"] for h in hosts], name


def test_write_config_makes_certificates_and_settings(env):
    tmp_path, pw, lib = env
    scratch = tmp_path / "scratch"
    r = write_config(tmp_path)
    bus = scratch / "buscerts"
    assert (bus.stat().st_mode & 0o7777) == 0o700
    for key in bus.glob("*.key"):
        assert (key.stat().st_mode & 0o7777) == 0o600, key
    expect = {"serverrc": "server", "noderc": "source-node", "rmakerc": "cli"}
    for rc, name in expect.items():
        assert (scratch / rc).stat().st_mode & 0o077 == 0
        assert settings(scratch / rc) == {
            "messageBusCert": str(bus / (name + ".crt")),
            "messageBusKey": str(bus / (name + ".key")),
            "messageBusCA": str(bus / "ca.crt")}
    # the node certificate is the node's name, verifiable with the CA
    subj = subprocess.run(["openssl", "x509", "-noout", "-subject", "-in",
                           str(bus / "source-node.crt")],
                          capture_output=True, text=True,
                          stdin=subprocess.DEVNULL).stdout
    assert "source-node" in subj
    ok = subprocess.run(["openssl", "verify", "-CAfile", str(bus / "ca.crt"),
                         str(bus / "server.crt")], capture_output=True,
                        text=True, stdin=subprocess.DEVNULL)
    assert ok.returncode == 0
    # server and node files and the directory go to the rmake user, the CA
    # key does not
    chown = (tmp_path / "chown.log").read_text()
    assert chown.startswith("rmake:rmake " + str(bus))
    assert "ca.crt" in chown
    assert "server.key" in chown and "source-node.key" in chown
    assert "ca.key" not in chown and "cli.key" not in chown
    # no key data on stdout or stderr, none in a configuration
    for line in [l for l in (bus / "server.key").read_text().splitlines()
                 if len(l) == 64]:
        assert line not in r.stdout + r.stderr
        for rc in expect:
            assert line not in (scratch / rc).read_text()


def test_write_config_reuses_an_existing_ca(env):
    tmp_path, pw, lib = env
    bus = tmp_path / "bus"
    ca = (bus / "ca.key").read_bytes()
    cert = (bus / "ca.crt").read_bytes()
    write_config(tmp_path, bus=bus)
    assert (bus / "ca.key").read_bytes() == ca
    assert (bus / "ca.crt").read_bytes() == cert
    assert settings(tmp_path / "scratch" / "serverrc")["messageBusCA"] == \
        str(bus / "ca.crt")
