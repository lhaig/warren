"""lib/service-check-guest.sh: each check passes on a healthy guest and fails
when the one thing it looks at is wrong.

The script is sourced and the programs it asks (systemctl, journalctl, chronyc,
stat, ...) are shell functions that answer from variables, so nothing of this
system is read or changed.
"""
import os
import re
import subprocess

import pytest

from script_stub import HERE

GUEST = os.path.join(HERE, "lib", "service-check-guest.sh")
CHECKS = ("system-running failed-units active enabled chronyd-user tracking "
          "chrony-files test-service journal first-boot").split()

FAKES = r'''
. "$1"
LOGS=$2 STATE=$2/state PENDING=$2/pending
mkdir -p "$STATE"
echo "program=${PROGRAM:-6}" > "$STATE/status"
timeout() { shift; "$@"; }
systemctl() {
    case "$1 ${2-}" in
    "is-system-running "*) echo "${SYSTEM:-running}" ;;
    "--failed "*) echo "${FAILED:-}"; return "${FAILED_RC:-0}" ;;
    "is-active chronyd.service") echo "${CHRONYD:-active}" ;;
    "is-active "*) echo "${TESTD:-active}" ;;
    "is-enabled "*)
        case " ${FLIPPED:-} " in
        *" $2 "*) state=other ;;
        *)
            case $2 in
            chronyd.service | warrentestd.service) state=enabled ;;
            *) state=disabled ;;
            esac ;;
        esac
        echo "$state" ;;
    "show "*) echo "${PID-42}" ;;
    *) return 99 ;;
    esac
}
awk() { echo "${UID_SEEN-994}"; }
id() { echo 994; }
chronyc() { return "${CHRONYC_RC:-0}"; }
stat() {
    local path=${!#}
    case $2 in
    "%a %U:%G")
        [ "$path" != "${WRONG_PATH:-}" ] || { echo "755 root:root"; return; }
        case $path in
        */chrony.keys) echo "640 root:chrony" ;;
        */chrony) echo "750 chrony:chrony" ;;
        *) echo "750 warrentest:warrentest" ;;
        esac ;;
    esac
}
getent() { [ -z "${NO_USER:-}" ]; }
conary() { :; }
uptime() { :; }
sort() { printf '%s\n' ${KNOWN:-chrony-wait.service chronyd-restricted.service chronyd.service warrentestd.service}; }
journalctl() {
    case " $* " in
    *" _PID=1 "*)
        for u in chronyd.service warrentestd.service; do
            echo "Started $u - a service."
        done
        [ -z "${EXTRA_MESSAGE:-}" ] || echo "$EXTRA_MESSAGE" ;;
    *" -p err "*) [ -z "${ERRORS:-}" ] || echo "$ERRORS"
        return "${JOURNAL_RC:-0}" ;;
    esac
}
services_main
'''


def run_guest(tmp_path, **env):
    p = subprocess.run(["bash", "-c", FAKES, "bash", GUEST, str(tmp_path)],
                       env=dict(os.environ, **env), capture_output=True,
                       text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    results = dict((name, result) for result, name in re.findall(
        r"^CHECK (OK|FAIL) ([a-z0-9-]+):", p.stdout, re.M))
    assert list(results) == CHECKS, p.stdout
    assert p.stdout.endswith("PHASE services END\n")
    return [n for n, r in results.items() if r == "FAIL"], p.stdout


def test_healthy_guest_passes_every_check(tmp_path):
    failed, out = run_guest(tmp_path)
    assert failed == [], out


@pytest.mark.parametrize("env,check", [
    ({"SYSTEM": "degraded"}, "system-running"),
    ({"FAILED": "x.service loaded failed"}, "failed-units"),
    ({"FAILED_RC": "1"}, "failed-units"),
    ({"CHRONYD": "activating"}, "active"),
    ({"TESTD": "inactive"}, "active"),
    ({"FLIPPED": "chronyd.service"}, "enabled"),
    ({"FLIPPED": "chronyd-restricted.service"}, "enabled"),
    ({"FLIPPED": "chrony-wait.service"}, "enabled"),
    ({"FLIPPED": "systemd-timesyncd.service"}, "enabled"),
    ({"PID": "0"}, "chronyd-user"),
    ({"UID_SEEN": "0"}, "chronyd-user"),
    ({"UID_SEEN": ""}, "chronyd-user"),
    ({"CHRONYC_RC": "1"}, "tracking"),
    ({"WRONG_PATH": "/var/lib/chrony"}, "chrony-files"),
    ({"WRONG_PATH": "/var/log/chrony"}, "chrony-files"),
    ({"WRONG_PATH": "/etc/chrony.keys"}, "chrony-files"),
    ({"NO_USER": "1"}, "test-service"),
    ({"PROGRAM": "5"}, "test-service"),
    ({"ERRORS": "tmpfiles: failed"}, "journal"),
    ({"JOURNAL_RC": "1"}, "journal"),
    ({"KNOWN": "chronyd.service"}, "first-boot"),
    ({"EXTRA_MESSAGE": "Populated /etc with preset unit settings."},
     "first-boot"),
    ({"EXTRA_MESSAGE": "Stopped chronyd.service - NTP."}, "first-boot"),
    ({"EXTRA_MESSAGE": "Started warrentestd.service - again."}, "first-boot"),
])
def test_a_wrong_guest_fails_that_check_alone(tmp_path, env, check):
    failed, out = run_guest(tmp_path, **env)
    assert failed == [check], out


def test_pending_restarts_fail_the_first_boot(tmp_path):
    (tmp_path / "pending").write_text("1\n")
    assert run_guest(tmp_path)[0] == ["first-boot"]
