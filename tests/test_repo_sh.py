"""lib/repo.sh: the rendered component filter directories."""
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading

import pytest

import repository

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_render_config_copies_the_component_filter_subdirectories(tmp_path):
    src = tmp_path / "src"
    for d in ("arch", "use", "site", "components/base", "components/invariant"):
        (src / "config" / d).mkdir(parents=True)
    (src / "config" / "arch" / "aarch64").write_text("x\n")
    (src / "config" / "components" / "Makefile").write_text("all:\n")
    (src / "config" / "components" / "base" / "python.py").write_text("x\n")
    (src / "config" / "components" / "invariant" / "test.py").write_text("x\n")
    boot = tmp_path / "boot"
    (boot / "etc").mkdir(parents=True)
    (boot / "etc" / "password").write_text("pw\n")
    env = dict(os.environ, BOOT=str(boot), SRC=str(src),
               REPO_LIB=os.path.join(HERE, "lib", "repo.sh"))
    subprocess.run(["bash", "-c", '. "$REPO_LIB" && repo_render_config'],
                   env=env, check=True, capture_output=True)
    comp = boot / "etc" / "components"
    # without base/ and invariant/ every file of a package lands in :runtime
    assert (comp / "base" / "python.py").is_file()
    assert (comp / "invariant" / "test.py").is_file()
    assert not (comp / "Makefile").exists()
    assert (boot / "etc" / "arch" / "aarch64").is_file()


def test_repo_cvc_puts_usr_bin_before_usr_sbin_in_path(tmp_path):
    # the python dependency policy takes the interpreter from PATH; with
    # /usr/sbin first it would require file: /usr/sbin/python3
    src = tmp_path / "src"
    (src / "commands").mkdir(parents=True)
    (src / "commands" / "cvc").write_text(
        "import os\nprint(os.environ['PATH'])\n")
    env = dict(os.environ, BOOT=str(tmp_path / "boot"), SRC=str(src),
               REPO_LIB=os.path.join(HERE, "lib", "repo.sh"),
               PATH="/usr/local/sbin:/usr/sbin:" + os.environ["PATH"])
    out = subprocess.run(["bash", "-c", '. "$REPO_LIB" && repo_cvc cook'],
                         env=env, check=True, capture_output=True, text=True)
    parts = out.stdout.strip().split(":")
    assert parts[0] == "/usr/bin"
    assert parts.index("/usr/bin") < parts.index("/usr/sbin")


def test_render_config_as_root_hands_rewritten_files_to_the_owner(tmp_path):
    # install-root.sh runs as root; the component dirs it re-creates must
    # go back to $BOOT's owner or the uid-501 stages cannot replace them.
    src = tmp_path / "src"
    for d in ("arch", "use", "site", "components/base", "components/invariant"):
        (src / "config" / d).mkdir(parents=True)
    boot = tmp_path / "boot"
    (boot / "etc").mkdir(parents=True)
    (boot / "etc" / "password").write_text("pw\n")
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    log = tmp_path / "chown.log"
    (fakebin / "id").write_text("#!/bin/sh\necho 0\n")
    (fakebin / "chown").write_text('#!/bin/sh\necho "$@" >> "%s"\n' % log)
    for f in ("id", "chown"):
        (fakebin / f).chmod(0o755)
    env = dict(os.environ, BOOT=str(boot), SRC=str(src),
               REPO_LIB=os.path.join(HERE, "lib", "repo.sh"),
               PATH="%s:%s" % (fakebin, os.environ["PATH"]))
    subprocess.run(["bash", "-c", '. "$REPO_LIB" && repo_render_config'],
                   env=env, check=True, capture_output=True)
    st = os.stat(boot)
    args = log.read_text().split()
    assert "-R" in args and "%d:%d" % (st.st_uid, st.st_gid) in args
    assert str(boot / "etc") in args and str(boot / "home") in args


def test_render_config_as_non_root_does_not_chown(tmp_path):
    src = tmp_path / "src"
    for d in ("arch", "use", "site", "components/base", "components/invariant"):
        (src / "config" / d).mkdir(parents=True)
    boot = tmp_path / "boot"
    (boot / "etc").mkdir(parents=True)
    (boot / "etc" / "password").write_text("pw\n")
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    log = tmp_path / "chown.log"
    (fakebin / "id").write_text("#!/bin/sh\necho 501\n")
    (fakebin / "chown").write_text('#!/bin/sh\necho "$@" >> "%s"\n' % log)
    for f in ("id", "chown"):
        (fakebin / f).chmod(0o755)
    env = dict(os.environ, BOOT=str(boot), SRC=str(src),
               REPO_LIB=os.path.join(HERE, "lib", "repo.sh"),
               PATH="%s:%s" % (fakebin, os.environ["PATH"]))
    subprocess.run(["bash", "-c", '. "$REPO_LIB" && repo_render_config'],
                   env=env, check=True, capture_output=True)
    assert not log.exists()


# --- hosted mode (5.9)

LIB = os.path.join(HERE, "lib", "repo.sh")
PW = "hosted-pw-4f3e2d1c0b9a"


def fake_src(tmp_path):
    """A SRC whose server.py, cvc and conary record their argv."""
    src = tmp_path / "src"
    for d in ("arch", "use", "site", "components/base", "components/invariant"):
        (src / "config" / d).mkdir(parents=True)
    (src / "conary" / "server").mkdir(parents=True)
    (src / "commands").mkdir()
    rec = "import os, sys\nopen(os.environ['ARGV_LOG'], 'a').write(%r + ' '.join(sys.argv[1:]) + '\\n')\n"
    (src / "conary" / "server" / "server.py").write_text(rec % "server ")
    (src / "commands" / "cvc").write_text(rec % "cvc ")
    (src / "commands" / "conary").write_text(rec % "conary ")
    return src


def make_ca(tmp_path):
    """A throwaway CA and a localhost/127.0.0.1 server certificate."""
    d = tmp_path / "pki"
    d.mkdir(parents=True)
    ext = d / "ext"
    ext.write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\nauthorityKeyIdentifier=keyid\n")

    def sh(*a):
        subprocess.run(a, cwd=d, check=True, capture_output=True)

    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key",
       "-out", "ca.crt", "-days", "2", "-subj", "/CN=test-ca",
       "-addext", "basicConstraints=critical,CA:true",
       "-addext", "keyUsage=critical,keyCertSign")
    sh("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", "srv.key",
       "-out", "srv.csr", "-subj", "/CN=localhost")
    sh("openssl", "x509", "-req", "-in", "srv.csr", "-CA", "ca.crt", "-CAkey", "ca.key",
       "-CAcreateserial", "-out", "srv.crt", "-days", "2", "-extfile", str(ext))
    return d


class TlsServer:
    def __init__(self, pki, status=401):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(pki / "srv.crt"), str(pki / "srv.key"))
        self.sock = ctx.wrap_socket(socket.socket(), server_side=True)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.status = status
        self.stop = False
        self.t = threading.Thread(target=self.loop, daemon=True)
        self.t.start()

    def loop(self):
        while not self.stop:
            try:
                c, _ = self.sock.accept()
            except (OSError, ssl.SSLError):
                continue
            try:
                c.recv(4096)
                c.sendall(b"HTTP/1.1 %d X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                          % self.status)
            except OSError:
                pass
            finally:
                c.close()

    def close(self):
        self.stop = True
        self.sock.close()


def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def hosted(tmp_path):
    src = fake_src(tmp_path)
    pki = make_ca(tmp_path)
    pwf = tmp_path / "admin-password"
    pwf.write_text(PW + "\n")
    boot = tmp_path / "boot"
    log = tmp_path / "argv.log"

    def run(script, url, **extra):
        env = dict(os.environ, BOOT=str(boot), SRC=str(src), REPO_MODE="hosted",
                   REPO_URL=url, REPO_CA=str(pki / "ca.crt"), REPO_PWFILE=str(pwf),
                   ARGV_LOG=str(log))
        env.update(extra)
        return subprocess.run(["bash", "-c", '. "%s" && %s' % (LIB, script)], env=env,
                              capture_output=True, text=True, timeout=60)

    class H:
        pass

    h = H()
    h.run, h.boot, h.log, h.pki, h.pwf, h.src = run, boot, log, pki, pwf, src
    return h


def test_hosted_render_config_points_at_the_vm(hosted):
    url = "https://host.docker.internal:8443/conary/"
    r = hosted.run("repo_init", url)
    assert r.returncode == 0, r.stderr
    rc = (hosted.boot / "conaryrc").read_text()
    lines = rc.splitlines()
    assert "repositoryMap     localhost %s" % url in lines
    assert "trustedCerts      %s" % (hosted.pki / "ca.crt") in lines
    assert "user              localhost admin %s" % PW in lines
    assert "127.0.0.1:17710" not in rc
    assert (hosted.boot / "conaryrc").stat().st_mode & 0o777 == 0o600
    assert (hosted.boot / "serverrc").stat().st_mode & 0o777 == 0o600
    assert os.path.realpath(hosted.boot / "home" / ".conaryrc") == \
        os.path.realpath(hosted.boot / "conaryrc")
    # the VM serves both hosts; each is mapped once, with its account
    assert "repositoryMap     %s %s" % (repository.WARREN_HOST, url) in lines
    assert "user              %s admin %s" % (repository.WARREN_HOST, PW) in lines
    assert sum(l.startswith("repositoryMap") for l in lines) == 2
    assert sum(l.startswith("user ") for l in lines) == 2
    # non-repository lines as in local mode
    assert "buildLabel        localhost@bootstrap:fc45" in lines
    assert "buildFlavor       is: aarch64" in lines


def test_a_warren_label_still_reaches_the_capsules(hosted):
    url = "https://host.docker.internal:8443/conary/"
    r = hosted.run("repo_init", url, REPO_LABEL=repository.ONE)
    assert r.returncode == 0, r.stderr
    lines = (hosted.boot / "conaryrc").read_text().splitlines()
    assert "buildLabel        " + repository.ONE in lines
    assert sorted(l.split()[1] for l in lines
                  if l.startswith("repositoryMap")) == \
        [repository.CAPSULE_HOST, repository.WARREN_HOST]


@pytest.mark.parametrize("url", [
    "http://host.docker.internal:8443/conary/",
    "https://host.docker.internal:8443/conary/\nuser x y z",
    "https://host docker/conary/",
    "https://",
])
def test_hosted_render_rejects_a_bad_url(hosted, url):
    r = hosted.run("repo_init", url)
    assert r.returncode != 0
    assert "REPO_URL must look like" in r.stderr
    assert not (hosted.boot / "conaryrc").exists()


def test_hosted_default_trusted_cert_path_is_the_container_path():
    out = subprocess.run(["bash", "-c", '. "%s" && echo "$REPO_CA $REPO_PWFILE"' % LIB],
                         env=dict(os.environ, REPO_MODE="hosted"), capture_output=True,
                         text=True, check=True).stdout.split()
    assert out == ["/distro/work/repo-vm/ca.crt", "/distro/work/repo-vm/admin-password"]


def test_hosted_init_and_start_never_run_the_server(hosted):
    srv = TlsServer(hosted.pki)
    try:
        r = hosted.run("repo_init && repo_start && repo_stop", "https://localhost:%d/conary/" % srv.port)
    finally:
        srv.close()
    assert r.returncode == 0, r.stderr
    assert not hosted.log.exists() or "server" not in hosted.log.read_text()
    for f in ("etc/password", "etc/user-added", "server.pid"):
        assert not (hosted.boot / f).exists()


def test_hosted_stop_leaves_the_local_pid_file(hosted):
    (hosted.boot).mkdir(parents=True)
    (hosted.boot / "server.pid").write_text("123\n")
    r = hosted.run("repo_stop", "https://localhost:1/conary/")
    assert r.returncode == 0
    assert (hosted.boot / "server.pid").read_text() == "123\n"


@pytest.mark.parametrize("status", [200, 401, 403])
def test_probe_passes_for_any_http_response(hosted, status):
    srv = TlsServer(hosted.pki, status)
    try:
        r = hosted.run("repo_init && repo_start", "https://localhost:%d/conary/" % srv.port)
    finally:
        srv.close()
    assert r.returncode == 0, r.stderr


def test_probe_fails_on_a_closed_port_naming_url_and_hints(hosted):
    url = "https://localhost:%d/conary/" % closed_port()
    r = hosted.run("repo_init && repo_start", url)
    assert r.returncode != 0
    assert url in r.stderr
    assert "repo-vm.sh status" in r.stderr and "repo-vm.sh up" in r.stderr


def test_probe_fails_on_an_untrusted_certificate(hosted, tmp_path):
    srv = TlsServer(hosted.pki)
    other = make_ca(tmp_path / "other")
    try:
        r = hosted.run("repo_init && repo_start", "https://localhost:%d/conary/" % srv.port,
                       REPO_CA=str(other / "ca.crt"))
    finally:
        srv.close()
    assert r.returncode != 0
    assert "cannot reach the hosted repository" in r.stderr


def test_probe_fails_on_a_hostname_mismatch(hosted):
    srv = TlsServer(hosted.pki)
    try:
        # the certificate covers localhost and 127.0.0.1 only
        r = hosted.run("repo_init && repo_start", "https://127.0.0.2:%d/conary/" % srv.port)
    finally:
        srv.close()
    assert r.returncode != 0
    assert "cannot reach the hosted repository" in r.stderr


@pytest.mark.parametrize("which", ["pw", "ca"])
def test_hosted_render_fails_on_missing_inputs(hosted, which):
    extra = {"REPO_PWFILE": "/nonexistent/pw"} if which == "pw" else {"REPO_CA": "/nonexistent/ca"}
    r = hosted.run("repo_init", "https://localhost:1/conary/", **extra)
    assert r.returncode != 0
    assert "/nonexistent/" in r.stderr and "repo-vm.sh up" in r.stderr


def test_unreachable_hosted_repo_stops_commit_capsules_before_any_cvc(hosted, tmp_path):
    url = "https://localhost:%d/conary/" % closed_port()
    work = tmp_path / "work"
    work.mkdir()
    (work / "manifest.tsv").write_text("")
    (work / "recipes").mkdir()
    script = os.path.join(HERE, "commit-capsules.sh")
    env = dict(os.environ, BOOT=str(hosted.boot), SRC=str(hosted.src), REPO_MODE="hosted",
               REPO_URL=url, REPO_CA=str(hosted.pki / "ca.crt"),
               REPO_PWFILE=str(hosted.pwf), ARGV_LOG=str(hosted.log),
               REPO_LIB=LIB)
    r = subprocess.run(["bash", script, str(work)], env=env, capture_output=True,
                       text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert r.returncode != 0
    assert url in r.stderr
    assert not hosted.log.exists()


def test_password_never_in_argv_or_output(hosted):
    srv = TlsServer(hosted.pki)
    try:
        r = hosted.run("repo_init && repo_start && repo_conary rq --labels && "
                       "repo_cvc commit -m x && repo_stop",
                       "https://localhost:%d/conary/" % srv.port)
    finally:
        srv.close()
    assert r.returncode == 0, r.stderr
    assert PW not in r.stdout and PW not in r.stderr
    assert PW not in hosted.log.read_text()
    assert "conary rq --labels" in hosted.log.read_text()
