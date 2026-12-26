"""check-stage1-chroot.sh: the root of the stage-1 gcc, checked for toolchain
capsules before anything runs in it.  A byte copy of the script runs against
a stub lib/repo.sh and PATH stubs for id and chroot; see script_stub.py."""
import os

import pytest

from script_stub import HERE, run_copy, script_copy, stub_tools

S1 = "repo.warrenlinux.org@warren:1-stage1"
CLEAN = ("gcc=%s/16.2.0-1-1\nglibc=%s/2.44-1-1\n"
         "filesystem=localhost@bootstrap:fc45/3.18-1-1\n" % (S1, S1))

# the script's BOOT is its own scratch directory, removed at exit: the stubs
# log to $TEST_LOG instead
STUB_REPO = r'''
_log() { echo "$*" >> "$TEST_LOG"; }
repo_init() { mkdir -p "$BOOT/logs"; : > "$BOOT/conaryrc"; _log repo_init "$REPO_LABEL"; }
repo_conary() {
    _log repo_conary "$@"
    case "$1" in
    update) mkdir -p "$ROOT/usr/bin" "$ROOT/root"
        printf '%s' "${UPDATE_OUT:-}" >&2; return "${UPDATE_RC:-0}" ;;
    query) cat "$STUB_TROVES" ;;
    *) return 99 ;;
    esac
}
'''

TOOLS = {
    "id": '[ "$1" = -u ] && { echo 0; exit 0; }; exec /usr/bin/id "$@"',
    "chroot": 'echo "chroot $*" >> "$TEST_LOG"; echo "$BOOT" > "$STUB_BOOT"; '
              'cp "$BOOT/conaryrc" "$STUB_RC"; case "$*" in '
              '*hello-c|*hello-c-static) echo "hello from stage-1 gcc 16.2.0" ;; '
              '*hello-cc*) echo "${STUB_CC_OUT-caught thrown 1 2 3}" ;; esac',
}


def check(tmp_path, troves=CLEAN, args=(), mode="hosted", **env):
    w = script_copy(tmp_path, "check-stage1-chroot.sh", STUB_REPO,
                    links=("lib/root_guard.sh", "source_state.py",
                           "recipes/gcc/hello.c", "recipes/gcc/hello.cc"))
    boot = tmp_path / "boot"
    boot.mkdir()
    (tmp_path / "troves").write_text(troves)
    root = tmp_path.resolve() / "root"
    stubs = stub_tools(tmp_path, TOOLS)
    log = tmp_path / "test.log"
    p, _ = run_copy(
        w, "check-stage1-chroot.sh", boot, list(args), REPO_MODE=mode,
        ROOT=str(root), STUB_TROVES=str(tmp_path / "troves"),
        STUB_RC=str(tmp_path / "rc"), STUB_BOOT=str(tmp_path / "scratch"),
        TEST_LOG=str(log),
        PATH=str(stubs) + os.pathsep + os.environ["PATH"], **env)
    return p, log.read_text() if log.exists() else "", root


def test_a_clean_root_compiles_and_runs_both_programs(tmp_path):
    p, calls, root = check(tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    updates = [l for l in calls.splitlines() if l.startswith("repo_conary update")]
    # one update, with dependencies resolved
    assert updates == ["repo_conary update gcc=%s filesystem --resolve --root %s"
                       % (S1, root)]
    assert "--no-deps" not in calls
    # the trove list, with labels, is printed
    assert "glibc=%s/2.44-1-1" % S1 in p.stdout
    for part in ("/usr/bin/gcc -o /root/hello-c /root/hello.c",
                 "/usr/bin/g++ -o /root/hello-cc /root/hello.cc",
                 "-static-libstdc++ -static-libgcc", "/usr/bin/gcc -static "):
        assert part in calls, part
    assert "all checks passed" in p.stdout
    # the programs are those of the recipe
    for f in ("hello.c", "hello.cc"):
        with open(os.path.join(HERE, "recipes", "gcc", f)) as src:
            assert (root / "root" / f).read_text() == src.read()
    # the label path: no tools and no fc45-devel
    assert (tmp_path / "rc").read_text().splitlines()[-1] == (
        "installLabelPath %s localhost@bootstrap:fc45" % S1)
    for word in ("commit", "cook", "erase"):
        assert word not in calls, word


@pytest.mark.parametrize("line", [
    "glibc-devel=localhost@bootstrap:fc45-devel/2.44-1-1\n",
    "libstdc++=localhost@bootstrap:fc45/16.2.1-1-1\n"])
def test_a_toolchain_capsule_stops_before_anything_runs_in_the_root(tmp_path, line):
    p, calls, _ = check(tmp_path, CLEAN + line)
    assert p.returncode == 1
    assert line.split("=")[0] in p.stderr
    assert "chroot " not in calls
    assert "all checks passed" not in p.stdout


def test_the_gcc_of_the_label_must_be_in_the_root(tmp_path):
    p, calls, _ = check(tmp_path, CLEAN.replace("gcc=%s" % S1,
                                                "gcc=localhost@other:x"))
    assert p.returncode == 1 and "gcc is not from" in p.stderr
    assert "chroot " not in calls


def test_a_changeset_of_a_dry_run_is_installed_instead_of_the_label(tmp_path):
    ccs = tmp_path / "dry.ccs"
    ccs.write_text("x")
    p, calls, root = check(tmp_path, CLEAN.replace("gcc=%s" % S1,
                                                   "gcc=local@local:x"),
                           args=(ccs,))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "repo_conary update %s filesystem --resolve --root %s\n" % (ccs, root) in calls


def test_a_failed_update_checks_nothing(tmp_path):
    p, calls, _ = check(tmp_path, UPDATE_RC="1")
    assert p.returncode == 1
    assert "chroot " not in calls and "repo_conary query" not in calls


LDCONFIG = "error: /sbin/ldconfig is not available\n"


def test_the_absent_ldconfig_is_the_one_accepted_update_error(tmp_path):
    p, _, _ = check(tmp_path, UPDATE_RC="1", UPDATE_OUT=LDCONFIG * 2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "for the absent ldconfig only" in p.stdout


@pytest.mark.parametrize("out", [
    LDCONFIG + "error: filesystem: install failed\n",
    "Traceback (most recent call last):\n" + LDCONFIG, "killed\n"])
def test_any_other_update_failure_fails(tmp_path, out):
    p, calls, _ = check(tmp_path, UPDATE_RC="1", UPDATE_OUT=out)
    assert p.returncode == 1 and "conary update exit 1" in p.stderr
    assert "chroot " not in calls


def test_a_wrong_program_output_fails(tmp_path):
    p, _, _ = check(tmp_path, STUB_CC_OUT="")
    assert p.returncode == 1
    assert "all checks passed" not in p.stdout


def test_only_its_own_scratch_directory_is_removed(tmp_path):
    # the caller's BOOT holds another run's state; the script's own scratch
    # directory held the rc file with the password
    p, _, _ = check(tmp_path)
    assert p.returncode == 0, p.stderr
    scratch = (tmp_path / "scratch").read_text().strip()
    assert scratch != str(tmp_path / "boot")
    assert (tmp_path / "boot").is_dir() and not os.path.exists(scratch)


def test_local_mode_is_refused(tmp_path):
    p, calls, _ = check(tmp_path, mode="local")
    assert p.returncode == 2 and "hosted" in p.stderr
    assert calls == ""


def test_a_root_with_content_is_refused_without_force(tmp_path):
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "keep").write_text("x")
    p, calls, root = check(tmp_path)
    assert p.returncode == 1 and (root / "keep").exists()
    assert "repo_conary update" not in calls
