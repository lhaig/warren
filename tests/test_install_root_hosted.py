"""install-root.sh in hosted mode leaves no ROOT.ok after a failure.

A byte copy of the script runs against a stub lib/repo.sh and PATH stubs for
id (so the root gate passes unprivileged), rpm and chroot; see script_stub.py.
The fixture is green in local mode (the positive control), so each failure
test fails only through the guard it names.  The source-built name s is
installed as a capsule, so check 3 never needs glibc's rpm.
"""
import os
import subprocess

import pytest

import manifest
from script_stub import run_copy, script_copy, stub_tools

SHA = "0" * 64
LABEL = "localhost@bootstrap:fc45"
ENTRIES = [manifest.Entry("aaa", "0", "1.0", "1.fc45", "aarch64", SHA),
           manifest.Entry("s", "0", "2.0", "1.fc45", "aarch64", SHA)]

# The update fills ROOT/etc even when it fails, so in local mode (green
# fixture) only the update guard stops a run that would write ROOT.ok.  The query lists manifest + 2 troves; s has an :rpm component.
STUB_REPO = r'''
repo_conary() {
    _log repo_conary "$@"
    case "$*" in
    "update group-bootstrap=$REPO_LABEL --root $ROOT")
        mkdir -p "$ROOT/etc"
        printf 'root:x:0:0::/root:/bin/sh\nsshd:x:74:74::/:/sbin/nologin\nsystemd-x:x:990:990::/:/sbin/nologin\n' > "$ROOT/etc/passwd"
        printf 'root:x:0:\nsshd:x:74:\nsystemd-x:x:990:\n' > "$ROOT/etc/group"
        return "${UPDATE_RC:-0}" ;;
    "update ${ROOT_CHANGESET:-none} --root $ROOT" | "update group-warren-test=$REPO_LABEL --root $ROOT")
        mkdir -p "$ROOT/etc" "$ROOT/var/lib/warren"
        cp -R "$BOOT/stub-root/." "$ROOT/" ;;
    "query chrony --full-versions --root $ROOT")
        echo "chrony=/repo.warrenlinux.org@warren:1-test/${CHRONY_VERSION:-4.9-1-1}" ;;
    "query group-warren-test --full-versions --root $ROOT")
        echo "group-warren-test=/repo.warrenlinux.org@warren:1-test/test_1-1-1" ;;
    "verify group-warren-test --root $ROOT" | "verify --all --root $ROOT")
        [ -n "${VERIFY_EMPTY:-}" ] || cat "$BOOT/stub-verify.txt" ;;
    "query --root $ROOT") cat "$BOOT/stub-query.txt" ;;
    "query s --troves --root $ROOT") printf 's=2.0-1-1\n  s:rpm=2.0-1-1\n' ;;
    "query aaa --troves --root $ROOT") printf 'aaa=1.0-1-1\n  aaa:rpm=1.0-1-1\n' ;;
    *) return 99 ;;
    esac
}
'''

TOOLS = {
    "id": '[ "$1" = -u ] && { echo 0; exit 0; }; exec /usr/bin/id "$@"',
    "rpm": 'case "$*" in *FILEFLAGS*) ;; *) cat "$BOOT/stub-rpmqa.txt" ;; esac',
    "chroot": 'case "$*" in *--version*) echo 2.5.9 ;; '
              '*) cat "$BOOT/stub-query.txt" ;; esac',
}


def run_script(tmp_path, mode, update_rc=0, stale_marker=False, verify="",
               extra_query=(), stub_root=None, env_extra=None):
    """Run install-root.sh; returns (process, calls.log text, ROOT.ok path)."""
    w = script_copy(tmp_path, "install-root.sh", STUB_REPO,
                    links=("lib/root_guard.sh", "root_checks.py",
                           "source_state.py"))
    (w / "source-built.txt").write_text("s\n")
    work = tmp_path / "work"
    work.mkdir()
    manifest.write_manifest(ENTRIES, str(work / "manifest.tsv"))
    boot = tmp_path / "boot"
    boot.mkdir()
    (boot / "stub-query.txt").write_text(
        "".join("%s=1-1-1\n" % n
                for n in ("aaa", "s", "conary", "group") + tuple(extra_query)))
    (boot / "stub-verify.txt").write_text(verify)
    (boot / "stub-root").mkdir()
    if stub_root:
        stub_root(boot / "stub-root")
    (boot / "stub-rpmqa.txt").write_text(
        "".join("%s\t%s\t%s\t%s\t%s\n" % (e.name, e.epoch, e.version,
                                          e.release, e.arch)
                for e in ENTRIES))
    root = tmp_path.resolve() / "root"     # the update stub fills it
    marker = tmp_path.resolve() / "root.ok"
    if stale_marker:
        marker.write_text("")
    stubs = stub_tools(tmp_path, TOOLS)
    env = dict(REPO_MODE=mode, REPO_LABEL=LABEL, ROOT=str(root),
               UPDATE_RC=str(update_rc),
               PATH=str(stubs) + os.pathsep + os.environ["PATH"])
    env.update(env_extra or {})
    p, calls = run_copy(w, "install-root.sh", boot, [work], **env)
    return p, calls, marker


def test_green_fixture_writes_the_marker(tmp_path):
    p, calls, marker = run_script(tmp_path, "local")
    assert p.returncode == 0, p.stdout + p.stderr
    assert marker.exists()
    assert "check ok: 2 rpm -qa NEVRAs equal the manifest" in p.stdout


@pytest.mark.parametrize("mode", ["local", "hosted"])
def test_failed_update_leaves_no_marker_and_runs_no_check(tmp_path, mode):
    p, calls, marker = run_script(tmp_path, mode, update_rc=3,
                                  stale_marker=True)
    assert p.returncode == 1
    assert "install-root: FAILED (exit 3 after" in p.stderr
    assert not marker.exists()
    assert "repo_conary update" in calls
    for later in ("repo_conary query", "repo_conary verify", "rpm ", "chroot "):
        assert later not in calls


def test_hosted_capsule_instead_of_source_build_leaves_no_marker(tmp_path):
    p, calls, marker = run_script(tmp_path, "hosted", stale_marker=True)
    assert p.returncode == 1
    assert "source-built s is not installed as a non-capsule trove" in p.stdout
    assert "CHECK FAILED: 2 rpm -qa NEVRAs equal the manifest" in p.stdout
    assert "install-root: 1 check(s) FAILED" in p.stderr
    assert not marker.exists()


# --- another group's root -----------------------------------------------------

# one line of `conary verify`: setup's passwd after the sysusers files
VERIFY = ("Update  setup (/localhost@bootstrap:fc45/2.15.1-1-1 -> "
          "/localhost@bootstrap:fc45//local@local:LOCAL/2.15.1-1-1)\n"
          "   Mod -rw-r--r--    1 root     root         1130 2026-12-24 "
          "23:44:11 UTC /etc/passwd\n")
UNITS = ("chrony-wait.service", "chronyd-restricted.service",
         "chronyd.service", "warrentestd.service")
EXTRAS = ["group-warren-test",
          "chrony=repo.warrenlinux.org@warren:1-test/4.9-1-1"]


def service_tree(root, enabled=("chronyd.service", "warrentestd.service"),
                 known=UNITS, missing=None):
    """What the offline install of the service packages leaves.  missing: the
    file, passwd or group, that has no chrony."""
    (root / "etc").mkdir()
    names = ("root", "sshd", "systemd-x", "chrony", "warrentest")
    for name, line in (("passwd", "%s:x:1:1::/:/bin/sh\n"),
                       ("group", "%s:x:1:\n")):
        (root / "etc" / name).write_text("".join(
            line % n for n in names if (name, n) != (missing, "chrony")))
    (root / "etc" / "chrony.keys").write_text("")
    (root / "var" / "lib" / "warren").mkdir(parents=True)
    (root / "var" / "lib" / "warren" / "units").write_text(
        "".join(u + "\n" for u in known))
    wants = root / "etc" / "systemd" / "system" / "multi-user.target.wants"
    wants.mkdir(parents=True)
    for unit in enabled:
        (wants / unit).symlink_to("/usr/lib/systemd/system/" + unit)


def run_group(tmp_path, extras=EXTRAS, changeset=False, verify=VERIFY,
              extra_query=("chrony", "group-warren-test"), tree=service_tree,
              **env):
    spec = tmp_path / "extras.txt"
    spec.write_text("".join(e + "\n" for e in extras))
    env = dict(env, ROOT_GROUP="group-warren-test", ROOT_EXTRAS=str(spec))
    if changeset:
        ccs = tmp_path / "group.ccs"
        ccs.write_text("changeset")
        env["ROOT_CHANGESET"] = str(ccs)
    return run_script(tmp_path, "local", verify=verify, stub_root=tree,
                      extra_query=extra_query, env_extra=env)


@pytest.mark.parametrize("changeset", [False, True])
def test_group_root_passes_all_checks(tmp_path, changeset):
    p, calls, marker = run_group(tmp_path, changeset=changeset)
    assert p.returncode == 0, p.stdout + p.stderr
    assert marker.exists()
    assert "troves 6, expected 6" in p.stdout       # checks 1 and 5
    assert p.stdout.count("troves 6, expected 6") == 2
    assert "check ok: 6 the extra troves at their versions" in p.stdout
    assert "check ok: 7 the service packages in the root" in p.stdout
    assert "/var/lib/chrony absent: left to the boot" in p.stdout
    if changeset:
        assert "repo_conary update %s --root" % (tmp_path / "group.ccs") in calls
        assert "repo_conary verify group-warren-test --root" in calls
        assert "verify --all" not in calls
    else:
        assert "repo_conary update group-warren-test=%s --root" % LABEL in calls
        assert "repo_conary verify --all --root" in calls


@pytest.mark.parametrize("kwargs,failed", [
    ({"extra_query": ("chrony",)}, "1 conary query --root lists"),
    ({"CHRONY_VERSION": "4.9-2-1"}, "6 the extra troves"),
    ({"verify": ""}, "3 conary verify --all"),
    ({"verify": VERIFY.replace("/etc/passwd", "/etc/chrony.keys")},
     "3 conary verify --all"),
    ({"tree": lambda r: service_tree(r, enabled=(
        "chronyd.service", "warrentestd.service",
        "chronyd-restricted.service"))}, "7 the service packages"),
    ({"tree": lambda r: service_tree(r, enabled=("warrentestd.service",))},
     "7 the service packages"),
    ({"tree": lambda r: service_tree(r, known=UNITS[1:])},
     "7 the service packages"),
    ({"tree": lambda r: service_tree(r, missing="passwd")},
     "7 the service packages"),
    ({"tree": lambda r: service_tree(r, missing="group")},
     "7 the service packages"),
], ids=["count", "version", "nothing-verified", "difference", "restricted-on",
        "chronyd-off", "known-list", "no-user", "no-group"])
def test_group_root_check_fails(tmp_path, kwargs, failed):
    p, _, marker = run_group(tmp_path, **kwargs)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "CHECK FAILED: " + failed in p.stdout
    assert not marker.exists()


def test_default_root_has_no_extra_checks(tmp_path):
    p, calls, _ = run_script(tmp_path, "local")
    assert "troves 4, expected 4" in p.stdout
    assert "CHECK OK: 6" not in p.stdout and "--- 6 " not in p.stdout
    assert "repo_conary update group-bootstrap=%s --root" % LABEL in calls
    assert "repo_conary verify --all --root" in calls


# stands in for lib/root_guard.sh where ROOT is a real path: whatever the
# script does, nothing outside the test directory is touched
STUB_GUARD = '''
root_ok_clear() { echo "repo_guard_passed $1" >> "$BOOT/calls.log"; exit 9; }
'''


@pytest.mark.parametrize("name", ["ROOT_GROUP", "ROOT_CHANGESET",
                                  "ROOT_EXTRAS"])
@pytest.mark.parametrize("root", ["", "/build/root", "/build/root/x"])
def test_another_group_never_gets_the_default_root(tmp_path, name, root):
    w = script_copy(tmp_path, "install-root.sh", STUB_REPO)
    (w / "lib" / "root_guard.sh").write_text(STUB_GUARD)
    (tmp_path / "manifest.tsv").write_text("")
    env = {name: "x", "ROOT": root,
           "PATH": str(stub_tools(tmp_path, TOOLS)) + os.pathsep
           + os.environ["PATH"]}
    p, calls = run_copy(w, "install-root.sh", tmp_path, [tmp_path], **env)
    assert p.returncode == 2 and "need a ROOT of their own" in p.stderr, p.stderr
    assert "repo_" not in calls


@pytest.mark.parametrize("name,value,message", [
    ("ROOT_CHANGESET", "relative.ccs", "must be an absolute path"),
    ("ROOT_CHANGESET", "/nonexistent.ccs", "must be an absolute path"),
    ("ROOT_EXTRAS", "/nonexistent", "no extras file"),
])
def test_bad_group_option(tmp_path, name, value, message):
    p, calls, _ = run_script(tmp_path, "local", env_extra={name: value})
    assert p.returncode == 2 and message in p.stderr
    assert "repo_" not in calls


@pytest.mark.parametrize("group,boot", [
    ("group-warren-test", "/build/warren-test/bootstrap"), (None, "")])
def test_state_directory_of_another_group(tmp_path, group, boot):
    """Without BOOT: the default of lib/repo.sh, never for another group."""
    w = script_copy(tmp_path, "install-root.sh",
                    'REPO_LABEL=x\nrepo_init() { echo "BOOT=$BOOT"; exit 7; }\n',
                    links=("lib/root_guard.sh",))
    # the stub library wants BOOT: give it the empty default here
    stub = w / "lib" / "repo.sh"
    stub.write_text(stub.read_text().replace(': "${BOOT:?}"', ': "${BOOT:=}"'))
    (tmp_path / "manifest.tsv").write_text("")
    env = dict(os.environ, ROOT=str(tmp_path.resolve() / "root"),
               PATH=str(stub_tools(tmp_path, TOOLS)) + os.pathsep
               + os.environ["PATH"])
    env.pop("BOOT", None)
    env.pop("ROOT_GROUP", None)
    if group:
        env["ROOT_GROUP"] = group
    p = subprocess.run(["bash", str(w / "install-root.sh"), str(tmp_path)],
                       env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 7 and "BOOT=%s\n" % boot in p.stdout, p.stderr
