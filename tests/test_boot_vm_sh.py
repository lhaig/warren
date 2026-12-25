"""boot-vm.sh with a fake qemu-system-aarch64 and a fake limactl on PATH.

Nothing is booted: the stubs write canned console output.  The shell logic
under test is the decision, the exit codes, the cloned image and the cleanup
(qemu killed, instance deleted by its exact name, no temp files left).
"""
import os
import re
import signal
import subprocess
import time

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "boot-vm.sh")
OK4 = "BOOTSTRAP-SELFTEST OK troves=4\r\n"

QEMU_STUB = r"""#!/bin/bash
echo "$@" > "$STUB_DIR/qemu.args"
echo $$ > "$STUB_DIR/qemu.pid"
for a in "$@"; do case $a in file:*) serial=${a#file:} ;; esac; done
for a in "$@"; do case $a in if=pflash,format=raw,file=*) cp "${a##*file=}" "$STUB_DIR/vars.seen" ;; esac; done
cat "$STUB_CONSOLE" >> "$serial"
case ${STUB_MODE:-exit} in
    exit) exit 0 ;;
    hang) exec sleep 600 ;;
    deaf) trap '' TERM; while :; do sleep 1; done ;;
esac
"""

LIMA_STUB = r"""#!/bin/bash
echo "$@" >> "$STUB_DIR/limactl.calls"
case $1 in
    list)
        echo "NAME STATUS"
        echo "other-vm-a Stopped"
        echo "other-vm-b Stopped"
        ;;
    start)
        for a in "$@"; do case $a in --name=*) name=${a#--name=} ;; esac; done
        echo "$name" > "$STUB_DIR/lima.name"
        for a in "$@"; do yaml=$a; done
        cp "$yaml" "$STUB_DIR/lima.yaml"
        sed -n 's/^- location: "\(.*\)"/\1/p' "$yaml" > "$STUB_DIR/lima.disk.path"
        cp "$(cat "$STUB_DIR/lima.disk.path")" "$STUB_DIR/lima.disk"
        mkdir -p "$LIMA_HOME/$name"
        cat "$STUB_CONSOLE" > "$LIMA_HOME/$name/serialv.log"
        exit "${STUB_START_RC:-0}"
        ;;
    shell)
        if [ "$2" = --workdir ]; then shift 4; else shift 2; fi
        case "$*" in
            "sudo install -D"*)
                for a in "$@"; do last=$a; done
                echo "$last" >> "$STUB_DIR/sent.names"
                cat > /dev/null
                ;;
            "sudo bash /var/tmp/service-check/guest.sh")
                cat "$STUB_DIR/services.out"
                [ -z "${STUB_HANG_PHASE:-}" ] || { : > "$STUB_DIR/in-phase"; sleep 3; }
                exit "${STUB_GUEST_RC:-0}"
                ;;
            "sudo conary query") for i in $(seq "${STUB_QUERY_LINES:-4}"); do echo "t$i=1"; done ;;
            "systemctl --failed"*) ;;
            "cloud-init"*) echo "status: done" ;;
            true) exit "${STUB_SHELL_TRUE_RC:-0}" ;;
        esac
        ;;
esac
exit 0
"""


@pytest.fixture
def env(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    stub = tmp_path / "stub"
    stub.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    (work / "manifest.tsv").write_text("a\t0\nb\t0\n")  # expected = 4
    (tmp_path / "image.raw").write_bytes(b"IMAGE")
    (tmp_path / "code.fd").write_bytes(b"CODE")
    (tmp_path / "vars.fd").write_bytes(b"VARS")
    console = tmp_path / "console"
    console.write_bytes(b"booting\r\n" + OK4.encode())
    for name, body in (("qemu-system-aarch64", QEMU_STUB), ("limactl", LIMA_STUB)):
        p = bin_ / name
        p.write_text(body)
        p.chmod(0o755)
    (tmp_path / "limahome").mkdir()
    e = dict(os.environ, PATH=str(bin_) + os.pathsep + os.environ["PATH"],
             STUB_DIR=str(stub), STUB_CONSOLE=str(console), WORK=str(work),
             EDK2_CODE=str(tmp_path / "code.fd"), EDK2_VARS=str(tmp_path / "vars.fd"),
             LIMA_HOME=str(tmp_path / "limahome"),
             TIMEOUT="20", POLL="0.1", SHUTDOWN_WAIT="2", KILL_GRACE="1")
    e.pop("EXPECTED", None)
    return e


def image_of(env):
    return os.path.join(os.path.dirname(env["WORK"]), "image.raw")


def boot(env, runner, **extra):
    return subprocess.run(["bash", SCRIPT, runner, image_of(env)],
                          env=dict(env, **extra), capture_output=True, text=True,
                          timeout=60)


def set_console(env, text):
    with open(env["STUB_CONSOLE"], "wb") as f:
        f.write(text.encode())


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def stub_pid(env):
    return int(open(os.path.join(env["STUB_DIR"], "qemu.pid")).read())


def wait_dead(pid):
    for _ in range(50):
        if not alive(pid):
            return True
        time.sleep(0.1)
    return False


def leftovers(env):
    """Anything in WORK that is not a log: clones, vars copies, yaml."""
    keep = ("manifest.tsv", "boot-qemu.log", "boot-lima.log", "boot-lima-shell.log",
            "boot-lima-list-before.txt", "boot-lima-list-after.txt",
            "boot-lima-services.log")
    return sorted(n for n in os.listdir(env["WORK"]) if n not in keep)


# --- arguments --------------------------------------------------------------

def test_usage(env):
    assert subprocess.run(["bash", SCRIPT], env=env, capture_output=True).returncode == 2
    assert subprocess.run(["bash", SCRIPT, "vmware", "x"], env=env,
                          capture_output=True).returncode == 2


def test_missing_image_and_manifest(env):
    r = subprocess.run(["bash", SCRIPT, "qemu", "/nonexistent.raw"], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 1 and "no image" in r.stderr
    os.remove(os.path.join(env["WORK"], "manifest.tsv"))
    r = boot(env, "qemu")
    assert r.returncode == 1 and "manifest.tsv" in r.stderr


def test_bad_timeout(env):
    assert boot(env, "qemu", TIMEOUT="soon").returncode == 1


# --- qemu -------------------------------------------------------------------

def test_qemu_ok(env):
    r = boot(env, "qemu")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "expecting 4 troves" in r.stdout
    assert "BOOTSTRAP-SELFTEST OK troves=4" in r.stdout
    assert "boot to the selftest line" in r.stdout
    assert "powered off" in r.stdout
    log = os.path.join(env["WORK"], "boot-qemu.log")
    assert "BOOTSTRAP-SELFTEST OK troves=4" in open(log).read()
    assert leftovers(env) == []                 # clone and vars copy removed
    args = open(os.path.join(env["STUB_DIR"], "qemu.args")).read()
    assert image_of(env) not in args            # qemu got a clone, not the image
    assert open(image_of(env), "rb").read() == b"IMAGE"


def test_qemu_arguments(env):
    boot(env, "qemu")
    args = open(os.path.join(env["STUB_DIR"], "qemu.args")).read()
    for want in ("-M virt", "-accel hvf", "-cpu host", "-m 2G",
                 "-nic user,model=virtio-net-pci", "-display none",
                 "-monitor none", "-serial file:" + env["WORK"] + "/boot-qemu.log",
                 "-smbios type=11,value=io.systemd.credential:bootstrap.selftest.poweroff=1",
                 "if=pflash,format=raw,readonly=on,file=" + env["EDK2_CODE"],
                 "if=virtio,format=raw,file=" + env["WORK"] + "/boot-qemu."):
        assert want in args, want
    # the writable vars file is a per-run copy, not the template
    m = re.search(r"if=pflash,format=raw,file=(\S+)", args)
    assert m and m.group(1) != env["EDK2_VARS"] and m.group(1).startswith(env["WORK"])
    assert open(env["EDK2_VARS"], "rb").read() == b"VARS"


@pytest.mark.parametrize("names,used", [
    (["edk2-aarch64-vars.fd"], "edk2-aarch64-vars.fd"),    # qemu 11.2
    (["edk2-arm-vars.fd"], "edk2-arm-vars.fd"),            # before
    (["edk2-aarch64-vars.fd", "edk2-arm-vars.fd"], "edk2-aarch64-vars.fd"),
    ([], None),
])
def test_qemu_vars_template_by_either_name(env, tmp_path, names, used):
    share = tmp_path / "share"
    share.mkdir()
    for n in names:
        (share / n).write_bytes(n.encode())
    del env["EDK2_VARS"]
    env["QEMU_SHARE"] = str(share)
    r = boot(env, "qemu")
    if used is None:
        assert r.returncode == 1
        assert "no firmware vars template " + str(share) in r.stderr
    else:
        assert r.returncode == 0, r.stdout + r.stderr
        seen = os.path.join(env["STUB_DIR"], "vars.seen")
        assert open(seen, "rb").read() == used.encode()


def test_qemu_fail_line_exits_1_and_kills_qemu(env):
    set_console(env, "x\r\nBOOTSTRAP-SELFTEST FAIL conary query exited 1\r\n")
    r = boot(env, "qemu", STUB_MODE="hang")
    assert r.returncode == 1
    assert "guest reports FAIL: conary query exited 1" in r.stdout
    assert wait_dead(stub_pid(env))
    assert leftovers(env) == []


def test_qemu_count_mismatch_exits_1(env):
    set_console(env, "BOOTSTRAP-SELFTEST OK troves=3\r\n")
    r = boot(env, "qemu", STUB_MODE="hang")
    assert r.returncode == 1 and "guest counts 3 troves, expected 4" in r.stdout
    assert wait_dead(stub_pid(env))


def test_qemu_expected_override(env):
    r = boot(env, "qemu", EXPECTED="999")
    assert r.returncode == 1 and "expected 999" in r.stdout


def test_qemu_timeout_exits_124_and_kills_qemu(env):
    set_console(env, "booting\r\nlogin: \r\n")
    r = boot(env, "qemu", STUB_MODE="hang", TIMEOUT="1")
    assert r.returncode == 124 and "timeout" in r.stdout
    assert wait_dead(stub_pid(env))
    assert leftovers(env) == []


def test_qemu_must_power_off(env):
    r = boot(env, "qemu", STUB_MODE="hang", SHUTDOWN_WAIT="1")
    assert r.returncode == 1 and "no poweroff" in r.stdout
    assert wait_dead(stub_pid(env))


def test_qemu_exits_without_a_line(env):
    set_console(env, "kernel panic\r\n")
    r = boot(env, "qemu")
    assert r.returncode == 1 and "without a BOOTSTRAP-SELFTEST line" in r.stdout


def test_qemu_duplicate_line_fails(env):
    set_console(env, OK4 + OK4)
    r = boot(env, "qemu")
    assert r.returncode == 1 and "2 BOOTSTRAP-SELFTEST lines" in r.stdout


def test_qemu_description_echo_is_not_a_result(env):
    set_console(env, "[  OK  ] Finished x.service - BOOTSTRAP-SELFTEST OK troves=4\r\n")
    r = boot(env, "qemu")
    assert r.returncode == 1 and "without a BOOTSTRAP-SELFTEST line" in r.stdout


def test_qemu_deaf_to_term_is_killed(env):
    set_console(env, "booting\r\n")
    r = boot(env, "qemu", STUB_MODE="deaf", TIMEOUT="1")
    assert r.returncode == 124
    assert wait_dead(stub_pid(env))


def test_qemu_sigterm_to_the_script_cleans_up(env):
    set_console(env, "booting\r\n")
    p = subprocess.Popen(["bash", SCRIPT, "qemu", image_of(env)],
                         env=dict(env, STUB_MODE="hang"), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    for _ in range(50):
        if os.path.exists(os.path.join(env["STUB_DIR"], "qemu.pid")):
            break
        time.sleep(0.1)
    pid = stub_pid(env)
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=20) == 143
    assert wait_dead(pid)
    assert leftovers(env) == []


# --- lima -------------------------------------------------------------------

def calls(env):
    path = os.path.join(env["STUB_DIR"], "limactl.calls")
    return open(path).read().splitlines() if os.path.exists(path) else []


def instance(env):
    return open(os.path.join(env["STUB_DIR"], "lima.name")).read().strip()


def assert_deleted_exactly(env):
    name = instance(env)
    assert re.fullmatch(r"conary-proof-[0-9]+-[0-9]+", name)
    c = calls(env)
    assert c.count("delete -f " + name) == 1
    assert c.count("stop -f " + name) == 1
    for line in c:
        if line.split()[0] in ("stop", "delete"):
            assert line.split()[-1] == name, line
        assert "other-vm-a" not in line and "other-vm-b" not in line
        assert "prune" not in line and "factory-reset" not in line
    assert leftovers(env) == []


def test_lima_ok(env):
    r = boot(env, "lima")
    assert r.returncode == 0, r.stdout + r.stderr
    name = instance(env)
    c = calls(env)
    start = [l for l in c if l.startswith("start ")][0]
    assert "--name=" + name in start and "--tty=false" in start
    assert "--timeout=10m" in start and start.endswith(".yaml")
    assert "limactl shell conary query | wc -l = 4" in r.stdout
    log = open(os.path.join(env["WORK"], "boot-lima.log")).read()
    assert "BOOTSTRAP-SELFTEST OK troves=4" in log
    assert "status: done" in open(os.path.join(env["WORK"], "boot-lima-shell.log")).read()
    assert c.index("list") < c.index("delete -f " + name)
    assert c.count("list") == 2                 # before and after
    assert_deleted_exactly(env)


def test_lima_yaml_and_disk(env):
    assert boot(env, "lima").returncode == 0
    y = open(os.path.join(env["STUB_DIR"], "lima.yaml")).read()
    assert "vmType: vz" in y and "mounts: []" in y
    # a clone of the image, not the image
    assert open(os.path.join(env["STUB_DIR"], "lima.disk"), "rb").read() == b"IMAGE"
    assert open(os.path.join(env["STUB_DIR"], "lima.disk.path")).read().strip() != image_of(env)


def test_lima_fail_line_deletes_instance(env):
    set_console(env, "BOOTSTRAP-SELFTEST FAIL conary query exited 1\r\n")
    r = boot(env, "lima")
    assert r.returncode == 1 and "guest reports FAIL" in r.stdout
    assert_deleted_exactly(env)


def test_lima_start_failure_deletes_instance(env):
    r = boot(env, "lima", STUB_START_RC="1")
    assert r.returncode == 1 and "limactl start failed" in r.stdout
    assert_deleted_exactly(env)


def test_lima_timeout_deletes_instance(env):
    set_console(env, "booting\r\n")
    r = boot(env, "lima", TIMEOUT="1")
    assert r.returncode == 124
    assert_deleted_exactly(env)


def test_lima_query_count_mismatch(env):
    r = boot(env, "lima", STUB_QUERY_LINES="3")
    assert r.returncode == 1 and "expected 4" in r.stdout
    assert_deleted_exactly(env)


def test_lima_selftest_count_mismatch(env):
    r = boot(env, "lima", EXPECTED="5")
    assert r.returncode == 1 and "guest counts 4 troves, expected 5" in r.stdout
    assert_deleted_exactly(env)


def test_lima_guest_must_stay_up(env):
    r = boot(env, "lima", STUB_SHELL_TRUE_RC="1")
    assert r.returncode == 1 and "not reachable" in r.stdout
    assert_deleted_exactly(env)


def test_lima_usage_error_never_reaches_limactl(env):
    subprocess.run(["bash", SCRIPT, "lima"], env=env, capture_output=True)
    assert calls(env) == []


# --- another group's image ----------------------------------------------------

UNITS = "chronyd.service warrentestd.service"
CHECKS = ("system-running failed-units active enabled chronyd-user tracking "
          "chrony-files test-service journal first-boot").split()
NONE_FAILED = "bootstrap-selftest: failed units: none\r\n"


def started(unit):
    return "[   51.2] systemd[1]: Started %s - a service.\r\n" % unit


def extras_file(env, lines=4):
    path = os.path.join(os.path.dirname(env["WORK"]), "extras.txt")
    with open(path, "w") as f:
        f.write("".join("t%d\n" % n for n in range(lines)))
    return path


def guest_output(env, text):
    with open(os.path.join(env["STUB_DIR"], "services.out"), "w") as f:
        f.write(text)


def all_ok(names=CHECKS):
    return "".join("CHECK OK %s: detail\n" % n for n in names) + \
        "PHASE services END\n"


@pytest.mark.parametrize("runner", ["qemu", "lima"])
def test_each_extra_trove_is_expected(env, runner):
    set_console(env, "BOOTSTRAP-SELFTEST OK troves=8\r\n")
    r = boot(env, runner, BOOT_EXTRAS=extras_file(env), STUB_QUERY_LINES="8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "expecting 8 troves" in r.stdout
    set_console(env, OK4)       # the image without them
    r = boot(env, runner, BOOT_EXTRAS=extras_file(env))
    assert r.returncode == 1 and "expected 8" in r.stdout


@pytest.mark.parametrize("path", ["missing", "empty"])
def test_an_extras_file_that_says_nothing_is_refused(env, path):
    name = extras_file(env, 0) if path == "empty" else "/nonexistent"
    r = boot(env, "qemu", BOOT_EXTRAS=name)
    assert r.returncode == 1 and "no extras file" in r.stderr


@pytest.mark.parametrize("runner", ["qemu", "lima"])
@pytest.mark.parametrize("console,code", [
    (started("chronyd.service") + started("warrentestd.service")
     + NONE_FAILED, 0),
    (started("chronyd.service") + NONE_FAILED, 1),
    (started("chronyd.service") + started("warrentestd.service")
     + "bootstrap-selftest: failed units: x.service\r\n", 1),
    (started("chronyd.service") + started("warrentestd.service"), 1),
])
def test_started_units_and_no_failed_unit(env, runner, console, code):
    set_console(env, console + OK4)
    r = boot(env, runner, BOOT_STARTED=UNITS)
    assert r.returncode == code, r.stdout + r.stderr


def test_failed_units_alone_do_not_fail_without_the_option(env):
    set_console(env, "bootstrap-selftest: failed units: x.service\r\n" + OK4)
    assert boot(env, "qemu").returncode == 0


def test_lima_service_check(env):
    guest_output(env, all_ok())
    r = boot(env, "lima", BOOT_SERVICE_CHECK="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert open(os.path.join(env["STUB_DIR"], "sent.names")).read().split() == [
        "/var/tmp/service-check/live-updates-guest.sh",
        "/var/tmp/service-check/guest.sh"]
    log = os.path.join(env["WORK"], "boot-lima-services.log")
    assert "PHASE services END" in open(log).read()
    assert_deleted_exactly(env)


def test_no_guest_check_without_the_option(env):
    assert boot(env, "lima").returncode == 0
    assert not any("sudo bash" in line or "install -D" in line
                   for line in calls(env))


@pytest.mark.parametrize("output,rc", [
    ("", 0),
    (all_ok(CHECKS[:-1]), 0),
    (all_ok(CHECKS + CHECKS[:1]), 0),
    (all_ok().replace("OK tracking", "FAIL tracking"), 0),
    (all_ok().replace("PHASE services END\n", ""), 0),
    (all_ok(), 255),
], ids=["nothing", "missing", "twice", "fail", "no-end", "status"])
def test_lima_service_check_fails_closed(env, output, rc):
    guest_output(env, output)
    r = boot(env, "lima", BOOT_SERVICE_CHECK="1", STUB_GUEST_RC=str(rc))
    assert r.returncode == 1, r.stdout + r.stderr
    assert_deleted_exactly(env)


def test_lima_interrupted_service_check_removes_the_instance(env):
    guest_output(env, all_ok())
    p = subprocess.Popen(["bash", SCRIPT, "lima", image_of(env)],
                         env=dict(env, BOOT_SERVICE_CHECK="1",
                                  STUB_HANG_PHASE="1"),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    for _ in range(100):
        if os.path.exists(os.path.join(env["STUB_DIR"], "in-phase")):
            break
        time.sleep(0.1)
    os.killpg(p.pid, signal.SIGTERM)
    assert p.wait(timeout=30) == 143
    assert_deleted_exactly(env)


@pytest.mark.parametrize("runner,value", [("qemu", "1"), ("lima", "yes")])
def test_service_check_option_is_refused(env, runner, value):
    r = boot(env, runner, BOOT_SERVICE_CHECK=value)
    assert r.returncode == 1 and "BOOT_SERVICE_CHECK" in r.stderr
    assert calls(env) == []


def test_the_service_guest_prints_the_checks_the_host_expects():
    guest = open(os.path.join(HERE, "lib", "service-check-guest.sh")).read()
    host = open(SCRIPT).read()
    names = re.findall(r"^ +verdict ([a-z][a-z-]*) ", guest, re.M)
    assert names == CHECKS
    assert re.search(r'^SERVICE_CHECKS="(.*)"$', host, re.M).group(1) == \
        " ".join(CHECKS)
