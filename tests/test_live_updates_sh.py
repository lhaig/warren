"""live-updates.sh with a fake limactl and a fake devenv/run.

Nothing is booted: the stubs answer with canned guest output.  Under test are
the verdict and the exit code, the cloned image, the cleanup (only the
instance the script made, on every exit path), what is sent to the guest, the
container part that makes the changesets, and the guest script's test for a
reported failed restart.
"""
import os
import re
import signal
import subprocess
import time

import pytest

from script_stub import HERE, script_copy

SCRIPT = os.path.join(HERE, "live-updates.sh")
GUEST = os.path.join(HERE, "lib", "live-updates-guest.sh")
RUN = ("preflight install start update-unit-and-config config-merge "
       "update-program failed-start opted-out formats").split()
AFTER = ("after-reboot remove-running reinstall stays-stopped "
         "remove-handlers").split()
FILES = (["warren-tag-handlers.ccs"]
         + ["warren-test-service-%d.ccs" % n for n in range(1, 7)])
SECRET = "marker-password-7f3a"

LIMA_STUB = r"""#!/bin/bash
echo "$@" >> "$STUB_DIR/limactl.calls"
case $1 in
    list)
        echo "NAME STATUS"
        echo "other-vm-a Stopped"
        echo "conary-repo Running"
        ;;
    start)
        for a in "$@"; do yaml=$a; done
        for a in "$@"; do case $a in --name=*) echo "${a#--name=}" > "$STUB_DIR/lima.name" ;; esac; done
        disk=$(sed -n 's/^- location: "\(.*\)"/\1/p' "$yaml")
        echo "$disk" > "$STUB_DIR/lima.disk.path"
        cp "$disk" "$STUB_DIR/lima.disk"
        [ -z "${STUB_HANG_START:-}" ] || { : > "$STUB_DIR/starting"; sleep 3; }
        exit "${STUB_START_RC:-0}"
        ;;
    shell)
        shift 4
        [ "$1" = sudo ] || exit 9
        shift
        case "$1 $2" in
            "install -D")
                cat >> "$STUB_DIR/sent"
                for a in "$@"; do last=$a; done
                echo "$last" >> "$STUB_DIR/sent.names"
                ;;
            "bash /var/tmp/live-updates/guest.sh")
                cat "$STUB_DIR/$3.out"
                [ -z "${STUB_HANG_PHASE:-}" ] || { : > "$STUB_DIR/in-phase"; sleep 3; }
                exit "$(cat "$STUB_DIR/$3.rc" 2> /dev/null || echo 0)"
                ;;
            "cat /proc/sys/kernel/random/boot_id")
                if [ -e "$STUB_DIR/rebooted" ]; then
                    echo "${STUB_NEW_BOOT:-boot-two}"
                else
                    echo boot-one
                fi
                ;;
            "systemctl reboot") : > "$STUB_DIR/rebooted"; exit 255 ;;
            "sh -c") echo "==> logs/list-units.log <==" ;;
        esac
        ;;
esac
exit 0
"""

DEVENV_STUB = r"""#!/bin/bash
echo "$PWD: $*" >> "$STUB_DIR/devenv.calls"
mkdir -p "$WORK/live-updates"
for f in $STUB_MAKES; do echo "changeset $f" > "$WORK/live-updates/$f"; done
exit "${STUB_DEVENV_RC:-0}"
"""


def phase_output(phase, names, status="OK"):
    return "".join("CHECK %s %s: detail\n" % (status, n) for n in names) + \
        "PHASE %s END\n" % phase


@pytest.fixture
def env(tmp_path):
    stub = tmp_path / "stub"
    stub.mkdir()
    work = tmp_path / "work"
    (work / "repo-vm").mkdir(parents=True)
    (work / "repo-vm" / "admin-password").write_text(SECRET + "\n")
    (work / "image.raw").write_bytes(b"IMAGE")
    (tmp_path / "conary").mkdir()
    for name, body in (("limactl", LIMA_STUB), ("devenv", DEVENV_STUB)):
        path = stub / name
        path.write_text(body)
        path.chmod(0o755)
    (stub / "run.out").write_text(phase_output("run", RUN))
    (stub / "after-reboot.out").write_text(phase_output("after-reboot", AFTER))
    (tmp_path / "limahome").mkdir()
    return dict(os.environ, STUB_DIR=str(stub), WORK=str(work),
                CONARY_SRC=str(tmp_path / "conary"), STUB_MAKES=" ".join(FILES),
                DEVENV=str(stub / "devenv"), LIMACTL=str(stub / "limactl"),
                LIMA_HOME=str(tmp_path / "limahome"), POLL="0.1",
                REBOOT_WAIT="2")


def run(env, *args, **extra):
    return subprocess.run(["bash", SCRIPT, *args], env=dict(env, **extra),
                          stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=60)


def stub_file(env, name):
    path = os.path.join(env["STUB_DIR"], name)
    return open(path).read() if os.path.exists(path) else ""


def set_phase(env, phase, text, rc=0):
    stub = env["STUB_DIR"]
    with open(os.path.join(stub, phase + ".out"), "w") as f:
        f.write(text)
    with open(os.path.join(stub, phase + ".rc"), "w") as f:
        f.write(str(rc))


def assert_cleaned_up(env):
    """Stop and delete for the one instance the script started, nothing else,
    and neither its disk nor its yaml is left."""
    name = stub_file(env, "lima.name").strip()
    assert re.fullmatch(r"conary-proof-[0-9]+-[0-9]+", name)
    calls = stub_file(env, "limactl.calls").splitlines()
    assert [c for c in calls if c.split()[0] in ("stop", "delete")] == [
        "stop -f " + name, "delete -f " + name]
    for call in calls:
        assert "other-vm-a" not in call and "conary-repo" not in call
        assert call.split()[0] in ("list", "start", "shell", "stop", "delete")
        if call.startswith("shell "):
            assert call.split()[3] == name
    assert sorted(os.listdir(env["WORK"])) == ["image.raw", "live-updates",
                                               "repo-vm"]
    assert open(os.path.join(env["WORK"], "image.raw"), "rb").read() == b"IMAGE"


def test_all_checks_ok(env):
    r = run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all checks passed" in r.stdout
    calls = stub_file(env, "limactl.calls").splitlines()
    assert calls[0] == "list" and calls[-1] == "list"
    assert stub_file(env, "lima.disk") == "IMAGE"
    assert stub_file(env, "lima.disk.path").strip() != \
        os.path.join(env["WORK"], "image.raw")
    assert "list-units.log" in open(os.path.join(
        env["WORK"], "live-updates", "guest-logs.log")).read()
    assert stub_file(env, "devenv.calls").strip().endswith(
        "conary: bash /distro/live-updates.sh changesets")
    assert_cleaned_up(env)


def test_another_image_as_the_argument(env, tmp_path):
    other = tmp_path / "other.raw"
    other.write_bytes(b"OTHER")
    r = run(env, str(other))
    assert r.returncode == 0, r.stdout + r.stderr
    assert stub_file(env, "lima.disk") == "OTHER"
    assert stub_file(env, "lima.disk.path").strip() != str(other)


def test_only_named_files_and_no_secret_reach_the_guest(env):
    r = run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert stub_file(env, "sent.names").split() == [
        "/var/tmp/live-updates/" + f for f in FILES + ["guest.sh"]]
    assert stub_file(env, "sent") == "".join(
        "changeset %s\n" % f for f in FILES) + open(GUEST).read()
    for text in (stub_file(env, "limactl.calls"), stub_file(env, "sent"),
                 stub_file(env, "devenv.calls"), r.stdout, r.stderr):
        assert SECRET not in text
    logs = os.path.join(env["WORK"], "live-updates")
    for name in os.listdir(logs):
        path = os.path.join(logs, name)
        if os.path.isfile(path):
            assert SECRET not in open(path).read(), name


@pytest.mark.parametrize("phase", ["run", "after-reboot"])
@pytest.mark.parametrize("what", ["a check fails", "no end marker",
                                  "a check is missing", "a check twice",
                                  "shell status", "nothing"])
def test_a_phase_that_is_not_complete_and_ok_fails(env, phase, what):
    names = RUN if phase == "run" else AFTER
    text, rc = phase_output(phase, names), 0
    if what == "a check fails":
        text = text.replace("CHECK OK " + names[1], "CHECK FAIL " + names[1])
    elif what == "no end marker":
        text = text.replace("PHASE %s END\n" % phase, "")
    elif what == "a check is missing":
        text = text.replace("CHECK OK %s: detail\n" % names[-1], "")
    elif what == "a check twice":
        text = "CHECK OK %s: detail\n" % names[0] + text
    elif what == "shell status":
        rc = 255
    else:
        text = ""
    set_phase(env, phase, text, rc)
    r = run(env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "live-updates: FAILED" in r.stdout
    assert "all checks passed" not in r.stdout
    # the other phase still runs
    log = os.path.join(env["WORK"], "live-updates", "after-reboot.log")
    assert os.path.exists(log)
    assert_cleaned_up(env)


def test_a_guest_that_does_not_reboot_fails(env):
    r = run(env, STUB_NEW_BOOT="boot-one")
    assert r.returncode == 1 and "no new boot" in r.stdout
    assert "guest phase after-reboot" not in r.stdout
    assert_cleaned_up(env)


@pytest.mark.parametrize("script", [SCRIPT, os.path.join(HERE, "boot-vm.sh")])
def test_an_image_that_cannot_be_cloned_is_never_booted(env, script):
    write_stub = os.path.join(env["STUB_DIR"], "cp")
    with open(write_stub, "w") as f:
        f.write("#!/bin/sh\nexit 1\n")
    os.chmod(write_stub, 0o755)
    with open(os.path.join(env["WORK"], "manifest.tsv"), "w") as f:
        f.write("one\n")
    env = dict(env, PATH=env["STUB_DIR"] + ":" + env["PATH"])
    args = [] if script == SCRIPT else ["lima", env["WORK"] + "/image.raw"]
    r = subprocess.run(["bash", script] + args, env=env, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 1 and "cannot clone" in r.stdout + r.stderr
    with open(os.path.join(env["STUB_DIR"], "limactl.calls")) as f:
        assert not any(line.startswith("start") for line in f)


def test_a_failed_start_removes_the_instance(env):
    r = run(env, STUB_START_RC="1")
    assert r.returncode == 1 and "limactl start failed" in r.stdout
    assert_cleaned_up(env)


@pytest.mark.parametrize("hang,marker", [("STUB_HANG_START", "starting"),
                                         ("STUB_HANG_PHASE", "in-phase")])
@pytest.mark.parametrize("signum,code", [(signal.SIGTERM, 143),
                                         (signal.SIGINT, 130)])
def test_a_signal_removes_the_instance(env, hang, marker, signum, code):
    p = subprocess.Popen(["bash", SCRIPT], env=dict(env, **{hang: "1"}),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(100):
        if os.path.exists(os.path.join(env["STUB_DIR"], marker)):
            break
        time.sleep(0.1)
    os.killpg(p.pid, signum)
    assert p.wait(timeout=30) == code
    assert_cleaned_up(env)


@pytest.mark.parametrize("extra,message", [
    ({"STUB_DEVENV_RC": "1"}, "making the changesets failed"),
    ({"STUB_MAKES": " ".join(FILES[:-1])}, "no changeset"),
])
def test_no_vm_without_all_changesets(env, extra, message):
    r = run(env, **extra)
    assert r.returncode == 1 and message in r.stderr
    assert stub_file(env, "limactl.calls") == ""


def test_usage_and_missing_image_never_reach_limactl(env):
    assert run(env, "a", "b").returncode == 2
    assert run(env, "--help").returncode == 2
    r = run(env, "/nonexistent.raw")
    assert r.returncode == 1 and "no image" in r.stderr
    assert stub_file(env, "limactl.calls") == ""


def test_the_guest_script_prints_the_checks_the_host_expects():
    text = open(GUEST).read()
    names = re.findall(r"^ +verdict ([a-z][a-z-]*) ", text, re.M)
    # restarted() takes the name of its check as its last argument
    names += re.findall(r"^ +restarted .* ([a-z][a-z-]*)$", text, re.M)
    assert sorted(names) == sorted(RUN + AFTER)


@pytest.mark.parametrize("output,reported", [
    ("30-units: restarting warrentestd.service\n", False),
    ("30-units: restarting warrentestd.service\n"
     "30-units: warrentestd.service is not active after the restart (failed)\n",
     True),
    ("30-units: the restart of warrentestd.service failed\n", True),
    ("30-units: the restart of other.service failed\n", False),
    ("30-units: daemon-reload failed\n"
     "30-units: restarting warrentestd.service\n", False),
])
def test_only_a_report_counts_as_a_detected_failure(tmp_path, output, reported):
    log = tmp_path / "conary.log"
    log.write_text(output)
    r = subprocess.run(["bash", "-c", '. "$1"; detected "$2"', "bash", GUEST,
                        str(log)], timeout=30)
    assert (r.returncode == 0) is reported


# --- the container part ------------------------------------------------------

REPO_STUB = r'''
repo_init() { :; }
repo_conary() {
    echo "$*" >> "$STUB_LOG"
    case $1 in
        rq) cat "$STUB_RQ" ;;
        changeset) echo "$2" > "$3" ;;
    esac
}
'''


def rq_lines(build=1):
    lines = ["warren-tag-handlers=/repo.warrenlinux.org@warren:1-test/1.0-1-1"]
    lines += ["warren-test-service=/repo.warrenlinux.org@warren:1-test/%d-%d-1"
              % (n, build) for n in range(1, 7)]
    return "".join(line + "\n" for line in lines)


def make_changesets(w, tmp_path, rq):
    (tmp_path / "rq").write_text(rq)
    (tmp_path / "calls").write_text("")
    p = subprocess.run(
        ["bash", str(w / "live-updates.sh"), "changesets"],
        env=dict(os.environ, STUB_RQ=str(tmp_path / "rq"),
                 STUB_LOG=str(tmp_path / "calls"), TMPDIR=str(tmp_path)),
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    made = [line.split()[1] for line in
            (tmp_path / "calls").read_text().splitlines()
            if line.startswith("changeset ")]
    return p, made


def test_changesets_by_full_version_and_again_only_when_it_changed(tmp_path):
    w = script_copy(tmp_path, "live-updates.sh", REPO_STUB)
    out = w / "work" / "live-updates"
    p, made = make_changesets(w, tmp_path, rq_lines())
    assert p.returncode == 0, p.stderr
    assert made == [line for line in rq_lines().split()]
    assert sorted(f for f in os.listdir(out) if f.endswith(".ccs")) == FILES
    assert (out / "versions.log").read_text().splitlines() == [
        "%s %s" % pair for pair in zip(FILES, rq_lines().split())]
    p, made = make_changesets(w, tmp_path, rq_lines())
    assert p.returncode == 0 and made == []
    newer = "warren-test-service=/repo.warrenlinux.org@warren:1-test/2-2-1"
    p, made = make_changesets(w, tmp_path, rq_lines() + newer + "\n")
    assert p.returncode == 0 and made == [newer]
    # the scratch directory with the rc file is gone
    assert not [f for f in os.listdir(tmp_path) if f.startswith("tmp.")]


def test_a_version_that_is_not_on_the_label_is_refused(tmp_path):
    w = script_copy(tmp_path, "live-updates.sh", REPO_STUB)
    rq = "".join(line + "\n" for line in rq_lines().split()
                 if "/6-" not in line)
    p, _ = make_changesets(w, tmp_path, rq)
    assert p.returncode == 1
    assert "no warren-test-service 6 on" in p.stderr


@pytest.mark.parametrize("erase_rc,failed", [(0, False), (1, True)])
def test_a_failed_erase_of_the_installed_service_fails_the_install(erase_rc,
                                                                  failed):
    """An image that holds the packages: its test service is erased first."""
    script = r'''
. "$1"
installed() { true; }
getent() { true; }
conary() { [ "$1" = erase ] && return $ERASE_RC; return 0; }
job() { job_rc=0 starts=0; }
version_of() { echo 1; }
stat() { echo "750 warrentest:warrentest"; }
enabled() { echo enabled; }
active() { echo inactive; }
install_first
'''
    r = subprocess.run(["bash", "-c", script, "bash", GUEST],
                       env=dict(os.environ, ERASE_RC=str(erase_rc)),
                       capture_output=True, text=True, timeout=30)
    assert r.stdout.startswith("CHECK %s install:"
                               % ("FAIL" if failed else "OK")), r.stdout
    assert ("erasing the installed test service failed" in r.stdout) is failed
