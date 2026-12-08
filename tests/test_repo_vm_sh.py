"""repo-vm.sh with a fake limactl on PATH.

No VM is created.  The fake limactl keeps the instance state in STUB_DIR and
runs the real guest provisioner (lib/repo-vm-guest.sh) locally, with ROOT
pointing into a temp directory and fake dnf/rpm/systemctl/psql/semanage/...
on PATH, so "already done" is decided by the real check-then-act logic.  The
fakes keep their state in STUB_DIR/st between runs.
"""
import hashlib
import os
import shutil
import subprocess

import pytest
import yaml_lite

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "repo-vm.sh")
GUEST = os.path.join(HERE, "lib", "repo-vm-guest.sh")
STEPS = ["instance", "packages", "user", "selinux", "source", "build",
         "postgres", "database", "certs", "vhost", "admin", "units", "nginx",
         "start", "hostca", "hostpw"]
UNITS = ["postgresql", "conary-repos", "nginx"]

LIMACTL = r"""#!/bin/bash
printf '%s\t' "$@" >> "$STUB_DIR/limactl.calls"; echo >> "$STUB_DIR/limactl.calls"
st=$STUB_DIR/st; mkdir -p "$st"
state=$STUB_DIR/instance
last=${*: -1}
case $1 in
    list)
        if [ "$last" = conary-repo ]; then
            [ -f "$state" ] || { echo "no instance matching conary-repo" >&2; exit 1; }
            cat "$state"
        else
            printf 'NAME STATUS\nother-vm-a Stopped\nother-vm-b Stopped\n'
        fi ;;
    create)
        cp "$last" "$STUB_DIR/lima.yaml"; echo Stopped > "$state" ;;
    start) echo Running > "$state" ;;
    stop) echo Stopped > "$state" ;;
    delete) rm -f "$state" ;;
    shell)
        shift
        [ "$1" = --workdir ] && shift 2
        shift                       # the instance name
        [ "$1" = sudo ] && shift
        n=$(ls "$STUB_DIR" | grep -c '^stdin\.' || true)
        cat > "$STUB_DIR/stdin.$n"
        case $1 in
            install) cp "$STUB_DIR/stdin.$n" "$STUB_DIR/guest.sh" ;;
            bash) shift 2; bash "$STUB_DIR/guest.sh" "$@" < "$STUB_DIR/stdin.$n" ;;
            *) echo "unexpected guest command: $*" >&2; exit 99 ;;
        esac ;;
    *) echo "unexpected limactl $*" >&2; exit 98 ;;
esac
"""

STUBS = {
    "rpm": r"""#!/bin/bash
[ "$3" = --whatprovides ] || exit 64
shift 3; touch "$STUB_DIR/st/rpms"
for p in "$@"; do grep -qx "$p" "$STUB_DIR/st/rpms" || exit 1; done
""",
    "dnf": r"""#!/bin/bash
shift
for p in "$@"; do case $p in -*) ;; *) echo "$p" >> "$STUB_DIR/st/rpms" ;; esac; done
""",
    "id": r"""#!/bin/bash
touch "$STUB_DIR/st/users"; grep -qx "$2" "$STUB_DIR/st/users"
""",
    "useradd": r"""#!/bin/bash
echo "${*: -1}" >> "$STUB_DIR/st/users"
""",
    "chown": "#!/bin/bash\nexit 0\n",
    "restorecon": "#!/bin/bash\nexit 0\n",
    "selinuxenabled": "#!/bin/bash\nexit 0\n",
    "semanage": r"""#!/bin/bash
touch "$STUB_DIR/st/ports"
if [ "$1 $2" = "port -l" ]; then
    echo "http_port_t   tcp   80, 81, 443, $(tr '\n' ' ' < "$STUB_DIR/st/ports")"
else
    echo "${*: -1}" >> "$STUB_DIR/st/ports"
fi
""",
    "getsebool": r"""#!/bin/bash
touch "$STUB_DIR/st/sebool"
if [ -s "$STUB_DIR/st/sebool" ]; then echo "$1 --> on"; else echo "$1 --> off"; fi
""",
    "setsebool": r"""#!/bin/bash
echo "$*" > "$STUB_DIR/st/sebool"
""",
    "systemctl": r"""#!/bin/bash
st=$STUB_DIR/st
echo "$*" >> "$st/systemctl.calls"
[ -z "${STUB_WARN:-}" ] || echo "warning: stub noise" >&2
unit=${*: -1}
case $1 in
    is-active)
        case " ${STUB_DOWN:-} " in *" $unit "*) exit 3 ;; esac
        [ -e "$st/active.$unit" ]; exit $? ;;
    is-enabled) [ -e "$st/enabled.$unit" ]; exit $? ;;
    enable) touch "$st/enabled.$unit"; [ "$2" = --now ] && touch "$st/active.$unit"; exit 0 ;;
    restart | start) touch "$st/active.$unit" ;;
esac
exit 0
""",
    "postgresql-setup": r"""#!/bin/bash
mkdir -p "$ROOT/var/lib/pgsql/data"; touch "$ROOT/var/lib/pgsql/data/PG_VERSION"
""",
    "runuser": "#!/bin/bash\nshift 3\nexec \"$@\"\n",
    "psql": r"""#!/bin/bash
st=$STUB_DIR/st
while [ $# -gt 0 ] && [ "$1" != -c ]; do shift; done
sql=$(echo "$2" | tr 'A-Z' 'a-z')
case $sql in
    *pg_roles*) [ -f "$st/pg.role" ] && echo 1 ;;
    *pg_database*) [ -f "$st/pg.db" ] && echo 1 ;;
    "create role"*) touch "$st/pg.role" ;;
    "create database"*) touch "$st/pg.db" ;;
    *to_regclass* | *"from users"*)
        [ -z "${STUB_PSQL_FAIL:-}" ] || { echo "psql: stub failure" >&2; exit 2; } ;;&
    *to_regclass*) if [ -f "$st/pg.users" ]; then echo t; else echo f; fi ;;
    *"from users"*) if grep -qs admin "$st/pg.users"; then echo t; else echo f; fi ;;
    *) echo 1 ;;
esac
exit 0
""",
    "make": "#!/bin/bash\necho \"$*\" >> \"$STUB_DIR/st/make.calls\"\n",
    "nginx": "#!/bin/bash\nexit ${STUB_NGINX_RC:-0}\n",
    "fakepython": r"""#!/bin/bash
st=$STUB_DIR/st
case $1 in
    -) cat > "$st/ping.stdin"; echo "$PWFILE" > "$st/ping.pwfile"
       [ "${STUB_PING_RC:-0}" = 0 ] || { echo "ping: failed: stub"; exit 1; }
       n=$(cat "$st/ping.count" 2>/dev/null || echo 0); echo $((n + 1)) > "$st/ping.count"
       [ "$n" -ge "${STUB_PING_FAILS:-0}" ] || { echo "ping: failed: not yet"; exit 1; }
       echo "ping: authenticated as admin" ;;
    -m)
        case $2 in
            conary.server.server)
                echo "$*" > "$st/adduser.argv"; cat > "$st/adduser.stdin"
                echo admin >> "$st/pg.users" ;;
        esac ;;
esac
exit 0
""",
    "curl": r"""#!/bin/bash
echo "$*" >> "$STUB_DIR/curl.calls"
[ "${STUB_CURL_RC:-0}" = 0 ] || exit "$STUB_CURL_RC"
printf 404
""",
}


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def env(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    stub = tmp_path / "stub"
    (stub / "st").mkdir(parents=True)
    for name, body in dict(STUBS, limactl=LIMACTL).items():
        p = bin_ / name
        p.write_text(body)
        p.chmod(0o755)
    # a Conary checkout: tracked files, an ignored 512M-style tmp/, an
    # untracked file and a tracked file deleted from the worktree
    src = tmp_path / "conary"
    repos = src / "extra" / "repos"
    repos.mkdir(parents=True)
    (src / "conary" / "lib" / "ext").mkdir(parents=True)
    (src / "conary" / "lib" / "ext" / "x.c").write_text("int x;\n")
    (src / "tmp").mkdir()
    (src / "tmp" / "big").write_text("BIG")
    (src / ".gitignore").write_text("tmp/\n*.so\n")
    (src / "conary" / "lib" / "ext" / "x.so").write_text("host build")
    for name, body in {
        "gunicorn.conf": 'bind = ["127.0.0.1:7720"]\n',
        "nginx-includes": "client_max_body_size 0;\n",
        "nginx-globals": "log_format conary '$remote_addr';\n",
        "conary-repos.sysconfig": "CONARY_VHOST_DIR=/etc/conary-repos/vhosts\n",
        "conary-repos.service": "[Service]\nUser=conary\n",
        "nginx-site.conf": "server { listen @LISTEN@ ssl; server_name @SERVER_NAME@;"
        " ssl_certificate @CERT@; ssl_certificate_key @KEY@; include @INCLUDES@/x;"
        " access_log @ACCESS_LOG@ conary; proxy_pass http://127.0.0.1:@UPSTREAM@; }\n"
        "server { listen @HTTP_LISTEN@; }\n",
    }.items():
        (repos / name).write_text(body)
    git("init", "-q", cwd=src)
    git("add", ".", cwd=src)
    (src / "untracked.py").write_text("print(1)\n")
    gone = src / "gone.py"
    gone.write_text("x\n")
    git("add", "gone.py", cwd=src)
    gone.unlink()
    e = dict(os.environ, PATH=str(bin_) + os.pathsep + os.environ["PATH"],
             STUB_DIR=str(stub), WORK=str(tmp_path / "work"),
             ROOT=str(tmp_path / "root"), PYTHON=str(bin_ / "fakepython"),
             CONARY_SRC=str(src), LIMACTL=str(bin_ / "limactl"),
             REPO_VM_PORT="18443", TIMEOUT="20", POLL="1")
    for k in ("STUB_DOWN", "STUB_PING_RC", "STUB_PING_FAILS", "STUB_WARN", "STUB_CURL_RC", "STUB_NGINX_RC",
              "STUB_PSQL_FAIL"):
        e.pop(k, None)
    return e


def run(env, *args, stdin="", **extra):
    return subprocess.run(["bash", SCRIPT, *args], env=dict(env, **extra),
                          input=stdin, capture_output=True, text=True, timeout=120)


def calls(env):
    path = os.path.join(env["STUB_DIR"], "limactl.calls")
    with open(path) as f:
        return [line.rstrip("\n").split("\t")[:-1] for line in f]


def st(env, name):
    with open(os.path.join(env["STUB_DIR"], "st", name)) as f:
        return f.read()


def tree_hash(root):
    h = {}
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            h[os.path.relpath(p, root)] = hashlib.sha256(open(p, "rb").read()).hexdigest()
    return h


@pytest.fixture
def up(env):
    r = run(env, "up")
    assert r.returncode == 0, r.stdout + r.stderr
    return r


# --- usage -----------------------------------------------------------------

@pytest.mark.parametrize("args", [[], ["bogus"], ["up", "x"], ["destroy", "--bogus"],
                                  ["status", "--yes"], ["deploy", "x"]])
def test_usage(env, args):
    r = run(env, *args)
    assert r.returncode == 2
    assert "usage:" in r.stderr
    assert not os.path.exists(os.path.join(env["STUB_DIR"], "limactl.calls"))


# --- up --------------------------------------------------------------------

def test_up_from_nothing_creates_and_starts_only_conary_repo(env, up):
    c = calls(env)
    kinds = [x[0] for x in c]
    assert kinds.index("create") < kinds.index("start")
    create = next(x for x in c if x[0] == "create")
    assert "--name=conary-repo" in create
    start = next(x for x in c if x[0] == "start")
    assert start[-1] == "conary-repo"
    assert "https://127.0.0.1:18443/conary/" in up.stdout


def test_lima_yaml_settings(env, up):
    text = open(os.path.join(env["STUB_DIR"], "lima.yaml")).read()
    cfg = yaml_lite.parse(text)
    assert cfg["base"] == "template:_images/fedora-45"
    assert cfg["vmType"] == "vz"
    assert cfg["arch"] == "aarch64"
    assert cfg["disk"] == "40GiB"
    assert cfg["mounts"] == "[]"
    fwd = cfg["portForwards"]
    assert fwd[0] == {"guestPort": "443", "hostIP": "127.0.0.1", "hostPort": "18443"}
    # everything else on the guest stays off the host, and the rule comes last
    assert fwd[-1] == {"guestPortRange": "[1, 65535]", "ignore": "true"}
    assert len(fwd) == 2


def test_up_provisions_the_guest(env, up):
    root = env["ROOT"]
    for rel in ("etc/conary-repos/vhosts/localhost", "etc/nginx/conf.d/conary-repos.conf",
                "etc/nginx/conf.d/conary-common.conf", "etc/conary-repos/gunicorn.conf",
                "etc/sysconfig/conary-repos", "etc/systemd/system/conary-repos.service",
                "etc/systemd/system/conary-repos.service.d/pythonpath.conf",
                "etc/pki/conary-repos/ca.crt", "etc/pki/tls/certs/conary-repos.crt"):
        assert os.path.isfile(os.path.join(root, rel)), rel
    vhost = open(os.path.join(root, "etc/conary-repos/vhosts/localhost")).read()
    assert "serverName localhost\n" in vhost
    assert "repositoryDB postgresql conary\n" in vhost
    assert "proxyAllowedUpstreams" not in vhost
    site = open(os.path.join(root, "etc/nginx/conf.d/conary-repos.conf")).read()
    assert "listen 127.0.0.1:443 ssl" in site and "127.0.0.1:7720" in site
    assert "@" not in site
    assert "7720" in st(env, "ports")
    # enforcing stays on: only the narrow proxy boolean and the port label
    assert st(env, "sebool").split() == ["-P", "httpd_can_network_relay", "on"]
    assert "setenforce" not in open(GUEST).read()
    assert "extra/repos/gunicorn.conf" not in vhost
    # the host ca.crt is the VM's
    assert open(os.path.join(env["WORK"], "repo-vm", "ca.crt")).read() == \
        open(os.path.join(root, "etc/pki/conary-repos/ca.crt")).read()
    for unit in UNITS:
        assert os.path.exists(os.path.join(env["STUB_DIR"], "st", "enabled." + unit))


def test_source_tree_excludes_ignored_and_deleted_files(env, up):
    src = os.path.join(env["ROOT"], "opt", "conary", "src")
    assert os.path.isfile(os.path.join(src, "conary/lib/ext/x.c"))
    assert os.path.isfile(os.path.join(src, "untracked.py"))
    assert not os.path.exists(os.path.join(src, "tmp"))        # ignored
    assert not os.path.exists(os.path.join(src, ".git"))
    assert not os.path.exists(os.path.join(src, "conary/lib/ext/x.so"))
    assert not os.path.exists(os.path.join(src, "gone.py"))    # deleted in the worktree
    assert "-C" in st(env, "make.calls")


def test_second_up_is_all_already_done_and_changes_nothing(env, up):
    before = tree_hash(env["ROOT"])
    open(os.path.join(env["STUB_DIR"], "st", "systemctl.calls"), "w").close()
    second = run(env, "up")
    assert second.returncode == 0, second.stdout + second.stderr
    lines = second.stdout.splitlines()
    for step in STEPS:
        assert "repo-vm: %s: already done" % step in lines or \
            "%s: already done" % step in lines, (step, second.stdout)
    assert " done" not in second.stdout.replace("already done", "")
    assert tree_hash(env["ROOT"]) == before
    changing = [c for c in st(env, "systemctl.calls").splitlines()
                if c.split()[0] in ("restart", "reload", "daemon-reload", "enable", "start")]
    assert changing == []
    # one admin, created once, and the source was not shipped again
    assert st(env, "pg.users").splitlines() == ["admin"]
    assert len(open(os.path.join(env["STUB_DIR"], "st", "make.calls")).read().splitlines()) == 3


def test_up_after_down_starts_and_finds_everything_done(env, up):
    assert run(env, "down").returncode == 0
    assert open(os.path.join(env["STUB_DIR"], "instance")).read().strip() == "Stopped"
    again = run(env, "up")
    assert again.returncode == 0, again.stdout + again.stderr
    assert [x for x in calls(env) if x[0] == "create"].__len__() == 1
    for step in STEPS[1:]:
        assert "%s: already done" % step in again.stdout, step


def test_changed_source_is_shipped_and_rebuilt(env, up):
    with open(os.path.join(env["CONARY_SRC"], "untracked.py"), "w") as f:
        f.write("print(2)\n")
    r = run(env, "up")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "source: done" in r.stdout and "build: done" in r.stdout
    assert "nginx: already done" in r.stdout


def test_changed_source_restarts_the_server(env, up):
    open(os.path.join(env["STUB_DIR"], "st", "systemctl.calls"), "w").close()
    with open(os.path.join(env["CONARY_SRC"], "untracked.py"), "w") as f:
        f.write("print(3)\n")
    r = run(env, "up")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "restart conary-repos" in st(env, "systemctl.calls").splitlines()


def test_changed_vhost_restarts_the_server(env, up):
    vhost = os.path.join(env["ROOT"], "etc", "conary-repos", "vhosts", "localhost")
    with open(vhost, "a") as f:
        f.write("# edited by hand\n")
    open(os.path.join(env["STUB_DIR"], "st", "systemctl.calls"), "w").close()
    r = run(env, "up")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "edited by hand" not in open(vhost).read()
    assert "restart conary-repos" in st(env, "systemctl.calls").splitlines()


def test_up_waits_until_healthy(env, up):
    os.unlink(os.path.join(env["STUB_DIR"], "st", "ping.count"))
    r = run(dict(env, STUB_PING_FAILS="2"), "up")
    assert r.returncode == 0, r.stdout + r.stderr
    assert int(st(env, "ping.count")) >= 3


@pytest.mark.parametrize("poll", ["0", "0.1", "x"])
def test_bad_poll(env, poll):
    r = run(dict(env, POLL=poll), "status")
    assert r.returncode != 0, r.stdout + r.stderr
    assert "POLL" in r.stderr


def test_real_nginx_template_renders_without_tokens(env):
    real = ""
    for base in (os.environ.get("CONARY_REAL_SRC"), "/src", os.path.join(HERE, "..", "conary")):
        if base and os.path.isdir(os.path.join(base, "extra", "repos")):
            real = os.path.join(base, "extra", "repos")
            break
    if not real:
        pytest.skip("no conary checkout next to conary-distro")
    for name in os.listdir(real):
        shutil.copy(os.path.join(real, name), os.path.join(env["CONARY_SRC"], "extra", "repos", name))
    r = run(env, "up")
    assert r.returncode == 0, r.stdout + r.stderr


# --- admin password on the host --------------------------------------------

def test_admin_password_is_copied_to_the_host_once(env, up):
    pw = os.path.join(env["WORK"], "repo-vm", "admin-password")
    vm = os.path.join(env["ROOT"], "etc/conary-repos/secret/admin-password")
    assert open(pw).read() == open(vm).read() != ""
    assert os.stat(pw).st_mode & 0o777 == 0o600
    assert "repo-vm: hostpw: done" in up.stdout.splitlines()
    again = run(env, "up")
    assert "hostpw: already done" in again.stdout
    # a changed password in the VM is copied over
    with open(vm, "w") as f:
        f.write("another-password\n")
    third = run(env, "up")
    assert "repo-vm: hostpw: done" in third.stdout.splitlines()
    assert open(pw).read() == "another-password\n"
    assert os.stat(pw).st_mode & 0o777 == 0o600
    assert not [f for f in os.listdir(os.path.join(env["WORK"], "repo-vm")) if f.startswith("pw.")]


def test_empty_vm_password_is_an_error(env, up):
    vm = os.path.join(env["ROOT"], "etc/conary-repos/secret/admin-password")
    open(vm, "w").close()
    r = run(env, "up")
    assert r.returncode != 0
    assert "empty" in r.stderr
    assert open(os.path.join(env["WORK"], "repo-vm", "admin-password")).read() != ""


# --- admin probe -----------------------------------------------------------

def test_psql_error_is_not_no_admin(env):
    r = run(env, "up", STUB_PSQL_FAIL="1")
    assert r.returncode != 0
    assert "step admin failed" in r.stderr, r.stdout + r.stderr
    assert "cannot query the database" in r.stdout + r.stderr
    assert not os.path.exists(os.path.join(env["STUB_DIR"], "st", "adduser.argv"))
    assert not os.path.exists(os.path.join(env["WORK"], "repo-vm", "admin-password"))


def test_deploy_noise_is_still_nothing_to_deploy(env, up):
    run(env, "deploy")
    open(os.path.join(env["STUB_DIR"], "st", "systemctl.calls"), "w").close()
    r = run(env, "deploy", STUB_WARN="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nothing to deploy" in r.stdout, r.stdout + r.stderr
    changing = [c for c in st(env, "systemctl.calls").splitlines()
                if c.split()[0] in ("restart", "reload", "enable", "start")]
    assert changing == []


def test_fresh_database_gets_the_admin(env, up):
    assert st(env, "pg.users").splitlines() == ["admin"]
    assert "admin: done" in up.stdout


# --- deploy ----------------------------------------------------------------

def clear(env, name):
    open(os.path.join(env["STUB_DIR"], "st", name), "w").close()


def test_deploy_ships_rebuilds_restarts_and_runs_status(env, up):
    clear(env, "systemctl.calls")
    ncurl = len(open(os.path.join(env["STUB_DIR"], "curl.calls")).read().splitlines())
    with open(os.path.join(env["CONARY_SRC"], "untracked.py"), "w") as f:
        f.write("print(4)\n")
    r = run(env, "deploy")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "source: done" in r.stdout and "build: done" in r.stdout
    assert "nothing to deploy" not in r.stdout
    restarts = [c for c in st(env, "systemctl.calls").splitlines() if c.startswith("restart")]
    assert restarts == ["restart conary-repos"]
    assert len(open(os.path.join(env["STUB_DIR"], "curl.calls")).read().splitlines()) > ncurl
    assert "status: ok" in r.stdout
    src = os.path.join(env["ROOT"], "opt/conary/src/untracked.py")
    assert open(src).read() == "print(4)\n"


def test_deploy_brings_a_stopped_server_back(env, up):
    os.unlink(os.path.join(env["STUB_DIR"], "st", "active.conary-repos"))
    r = run(env, "deploy")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "start: done" in r.stdout
    assert os.path.exists(os.path.join(env["STUB_DIR"], "st", "active.conary-repos"))


def test_deploy_unchanged_tree_does_nothing(env, up):
    clear(env, "systemctl.calls")
    n = len(calls(env))
    r = run(env, "deploy")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nothing to deploy" in r.stdout
    changing = [c for c in st(env, "systemctl.calls").splitlines()
                if c.split()[0] in ("restart", "reload", "daemon-reload", "enable", "start")]
    assert changing == []
    assert not [c for c in calls(env)[n:] if "source-extract" in c]


@pytest.mark.parametrize("prep", ["missing", "stopped"])
def test_deploy_needs_a_running_instance(env, prep):
    if prep == "stopped":
        assert run(env, "up").returncode == 0
        assert run(env, "down").returncode == 0
    r = run(env, "deploy")
    assert r.returncode != 0
    assert "up" in r.stderr
    assert not [c for c in calls(env) if c[0] in ("create", "start")
                and prep == "missing"]
    if prep == "stopped":
        assert [c[0] for c in calls(env)].count("start") == 1
        assert open(os.path.join(env["STUB_DIR"], "instance")).read().strip() == "Stopped"


# --- status ----------------------------------------------------------------

def test_status_healthy(env, up):
    r = run(env, "status")
    assert r.returncode == 0, r.stdout + r.stderr
    curl = open(os.path.join(env["STUB_DIR"], "curl.calls")).read().splitlines()[-1]
    assert "--cacert" in curl and "ca.crt" in curl
    assert "-k" not in curl.split() and "--insecure" not in curl.split()
    assert "https://127.0.0.1:18443/conary/" in curl


@pytest.mark.parametrize("unit", UNITS)
def test_status_names_the_unit_that_is_down(env, up, unit):
    r = run(env, "status", STUB_DOWN=unit)
    assert r.returncode == 3
    assert unit in r.stdout
    others = [u for u in UNITS if u != unit]
    assert not any("unit %s " % u in r.stdout for u in others)


def test_status_fails_when_the_ping_fails(env, up):
    r = run(env, "status", STUB_PING_RC="1")
    assert r.returncode == 3
    assert "ping" in r.stdout


def test_status_fails_when_the_forward_does_not_verify(env, up):
    r = run(env, "status", STUB_CURL_RC="60")
    assert r.returncode == 3
    assert "verified TLS" in r.stdout


def test_status_fails_when_the_instance_is_stopped(env, up):
    run(env, "down")
    r = run(env, "status")
    assert r.returncode == 3
    assert "Stopped" in r.stdout


def test_status_without_instance(env):
    r = run(env, "status")
    assert r.returncode == 3
    assert "missing" in r.stdout


# --- down / destroy --------------------------------------------------------

@pytest.mark.parametrize("answer", ["", "yes\n", "other-vm-b\n", "conary-repo-x\n"])
def test_destroy_without_confirmation_deletes_nothing(env, up, answer):
    r = run(env, "destroy", stdin=answer)
    assert r.returncode == 4
    assert not [x for x in calls(env) if x[0] == "delete"]
    assert "type conary-repo to confirm" in r.stderr
    assert os.path.exists(os.path.join(env["STUB_DIR"], "instance"))


def test_destroy_with_typed_name_deletes(env, up):
    r = run(env, "destroy", stdin="conary-repo\n")
    assert r.returncode == 0, r.stderr
    assert [x for x in calls(env) if x[0] == "delete"] == [["delete", "-f", "conary-repo"]]
    assert not os.path.exists(os.path.join(env["WORK"], "repo-vm", "ca.crt"))
    assert not os.path.exists(os.path.join(env["WORK"], "repo-vm", "admin-password"))


def test_destroy_yes_skips_the_prompt(env, up):
    r = run(env, "destroy", "--yes")
    assert r.returncode == 0, r.stderr
    assert "confirm" not in r.stderr
    assert [x for x in calls(env) if x[0] == "delete"] == [["delete", "-f", "conary-repo"]]


def test_destroy_without_instance_deletes_nothing(env):
    r = run(env, "destroy", "--yes")
    assert r.returncode == 0
    assert not [x for x in calls(env) if x[0] == "delete"]


# --- safety ----------------------------------------------------------------

def test_every_limactl_call_names_only_conary_repo(env, up):
    run(env, "status")
    run(env, "deploy")
    run(env, "down")
    run(env, "deploy")
    run(env, "up")
    run(env, "destroy", "--yes")
    seen = set()
    for c in calls(env):
        seen.add(c[0])
        if c[0] == "list":
            assert c[-1] == "conary-repo" and "other-vm-a" not in c and "other-vm-b" not in c
        elif c[0] == "create":
            assert "--name=conary-repo" in c
        elif c[0] in ("start", "stop", "delete"):
            assert c[-1] == "conary-repo"
            assert "--all" not in c
        elif c[0] == "shell":
            rest = c[1:]
            if rest[:1] == ["--workdir"]:
                rest = rest[2:]
            assert rest[0] == "conary-repo"
        else:
            raise AssertionError(c)
        assert not any(a in ("other-vm-a", "other-vm-b") for a in c)
    assert {"list", "create", "start", "stop", "delete", "shell"} <= seen


@pytest.mark.parametrize("path", [SCRIPT, GUEST])
def test_scripts_never_mention_the_other_instances(path):
    text = open(path).read()
    assert "other-vm-a" not in text and "other-vm-b" not in text


def test_script_never_iterates_over_instances():
    text = open(SCRIPT).read()
    assert "--all" not in text
    assert "limactl list" not in text


def test_no_generated_secret_leaks(env, up):
    outs = [up]
    outs.append(run(env, "up"))
    outs.append(run(env, "status"))
    outs.append(run(env, "deploy"))                    # unchanged
    with open(os.path.join(env["CONARY_SRC"], "untracked.py"), "w") as f:
        f.write("print(99)\n")
    outs.append(run(env, "deploy"))                    # changed
    outs.append(run(env, "down"))
    for r in outs:
        assert r.returncode == 0, r.stdout + r.stderr
    password = open(os.path.join(env["ROOT"], "etc/conary-repos/secret/admin-password")).read()
    assert password.strip()
    # the password reached --add-user on stdin and nowhere else
    assert st(env, "adduser.stdin") == password
    assert password.strip() not in st(env, "adduser.argv")
    cakey = open(os.path.join(env["ROOT"], "etc/pki/conary-repos/ca.key")).read()
    srvkey = open(os.path.join(env["ROOT"], "etc/pki/tls/private/conary-repos.key")).read()
    secrets = [password.strip()] + [k.splitlines()[1] for k in (cakey, srvkey)]
    assert all(len(s) > 20 for s in secrets)
    stub = env["STUB_DIR"]
    blob = "\n".join(r.stdout + r.stderr for r in outs)
    for name in ("limactl.calls", "curl.calls"):
        blob += open(os.path.join(stub, name)).read()
    for name in ("systemctl.calls", "make.calls"):
        blob += st(env, name)
    for d, _, files in os.walk(env["WORK"]):
        for f in files:
            if f == "admin-password" and d == os.path.join(env["WORK"], "repo-vm"):
                continue
            blob += open(os.path.join(d, f), errors="replace").read()
    for s in secrets:
        assert s not in blob
    # stdin of every shell call (the script, the tar, nothing else)
    for f in os.listdir(stub):
        if f.startswith("stdin."):
            data = open(os.path.join(stub, f), errors="replace").read()
            for s in secrets:
                assert s not in data
    # the ping script reads the password from a file, never from its argv
    assert st(env, "ping.pwfile").strip().endswith("etc/conary-repos/secret/admin-password")
    # the host copy is the one allowed place, and only the password is there
    assert open(os.path.join(env["WORK"], "repo-vm", "admin-password")).read() == password
    assert not [f for f in os.listdir(os.path.join(env["WORK"], "repo-vm")) if f.endswith(".key")]


def test_secret_files_and_work_dir_modes(env, up):
    root = env["ROOT"]
    for rel in ("etc/conary-repos/secret/admin-password", "etc/pki/conary-repos/ca.key",
                "etc/pki/tls/private/conary-repos.key"):
        assert os.stat(os.path.join(root, rel)).st_mode & 0o077 == 0, rel
    assert os.stat(os.path.join(root, "etc/conary-repos/secret")).st_mode & 0o077 == 0
    assert os.stat(os.path.join(env["WORK"], "repo-vm")).st_mode & 0o777 == 0o700
    assert os.stat(os.path.join(env["WORK"], "repo-vm", "ca.crt")).st_mode & 0o077 == 0
    pw = os.path.join(env["WORK"], "repo-vm", "admin-password")
    assert os.stat(pw).st_mode & 0o777 == 0o600


def test_server_certificate_names_and_chain(env, up):
    root = env["ROOT"]
    crt = os.path.join(root, "etc/pki/tls/certs/conary-repos.crt")
    ca = os.path.join(root, "etc/pki/conary-repos/ca.crt")
    ok = subprocess.run(["openssl", "verify", "-CAfile", ca, crt], capture_output=True, text=True)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    san = subprocess.run(["openssl", "x509", "-in", crt, "-noout", "-ext", "subjectAltName"],
                         capture_output=True, text=True).stdout
    assert "127.0.0.1" in san and "host.docker.internal" in san and "localhost" in san
    # the CA key is not copied anywhere the host can see
    assert not [f for f in os.listdir(os.path.join(env["WORK"], "repo-vm")) if f.endswith(".key")]


@pytest.mark.parametrize("path", [SCRIPT, GUEST])
def test_shellcheck(path):
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck is not installed")
    r = subprocess.run(["shellcheck", path], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
