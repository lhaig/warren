#!/bin/bash
# The guest side of `BOOT_SERVICE_CHECK=1 boot-vm.sh lima`: the service
# packages of an image of group-warren-test after its first boot.  Runs as root
# in a throwaway VM, never anywhere else, and changes nothing.
#
# It takes want, verdict and record from live-updates-guest.sh next to it, so
# each check prints "CHECK OK name: detail" or "CHECK FAIL name: reasons
# (detail)".  It ends with "PHASE services END".  The raw output of the
# commands is printed and kept in logs/ next to the script.
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/live-updates-guest.sh
. "$HERE/live-updates-guest.sh"

SERVICES="chronyd.service warrentestd.service"
UNITS="chrony-wait.service chronyd-restricted.service chronyd.service warrentestd.service"

# answer CMD...: what CMD printed, without its exit status
answer() { "$@" 2> /dev/null; true; }
perms() { stat -c '%a %U:%G' "$1" 2> /dev/null; }
want_perms() { want "$1 is '$(perms "$1")', not $2" is "$(perms "$1")" "$2"; }

system_running() {
    record system-running timeout 600 systemctl is-system-running --wait
    local state
    state=$(answer systemctl is-system-running)
    want "the system is '$state'" is "$state" running
    verdict system-running "$state"
}

failed_units() {
    record failed-units systemctl --failed --no-legend --plain
    local failed
    if failed=$(systemctl --failed --no-legend --plain 2> /dev/null); then
        want "failed: $failed" is "$failed" ""
    else
        want "systemctl --failed failed" false
    fi
    verdict failed-units "none expected"
}

services_active() {
    local unit state got=
    for unit in $SERVICES; do
        record active systemctl is-active "$unit"
        state=$(answer systemctl is-active "$unit")
        want "$unit is '$state'" is "$state" active
        got="$got $unit=$state"
    done
    verdict active "${got# }"
}

units_enabled() {
    local pair unit state got=
    for pair in chronyd.service=enabled warrentestd.service=enabled \
        chronyd-restricted.service=disabled chrony-wait.service=disabled \
        systemd-timesyncd.service=disabled; do
        unit=${pair%=*}
        record enabled systemctl is-enabled "$unit"
        state=$(answer systemctl is-enabled "$unit")
        want "$unit is '$state', not ${pair#*=}" is "$state" "${pair#*=}"
        got="$got $unit=$state"
    done
    verdict enabled "${got# }"
}

# the effective user of the main process, from /proc: ps need not be there
chronyd_user() {
    local pid uid chrony
    pid=$(answer systemctl show -p MainPID --value chronyd.service)
    want "no MainPID" running_pid "$pid"
    record chronyd-process grep -E '^(Name|Uid|Gid):' "/proc/$pid/status"
    uid=$(awk '$1 == "Uid:" {print $3}' "/proc/$pid/status" 2> /dev/null)
    chrony=$(answer id -u chrony)
    want "no user chrony" test -n "$chrony"
    want "chronyd runs as uid '$uid', chrony is '$chrony'" is "$uid" "$chrony"
    verdict chronyd-user "MainPID $pid, effective uid $uid"
}

tracking() {
    record tracking chronyc tracking
    want "chronyc tracking does not answer" chronyc tracking
    verdict tracking "chronyc answers; a time server need not be reachable"
}

chrony_files() {
    local path
    record chrony-files stat -c '%n %a %U:%G born %w' /var/lib/chrony \
        /var/log/chrony /etc/chrony.keys
    record chrony-files uptime -s
    for path in /var/lib/chrony /var/log/chrony; do
        want_perms "$path" "750 chrony:chrony"
    done
    want_perms /etc/chrony.keys "640 root:chrony"
    record chrony-files conary verify chrony
    verdict chrony-files "directories 750 chrony:chrony, keys 640 root:chrony"
}

test_service() {
    record test-service getent passwd warrentest
    record test-service stat -c '%n %a %U:%G born %w' "$STATE" "$STATE/status"
    record test-service cat "$STATE/status"
    want "no user warrentest" getent passwd warrentest
    want_perms "$STATE" "750 warrentest:warrentest"
    want "the program of version 6 wrote no status" grep -qx program=6 "$STATE/status"
    verdict test-service "user, state directory, status of the program"
}

journal() {
    local errors
    record journal journalctl -b --no-pager -o short-monotonic \
        -u systemd-sysusers -u systemd-tmpfiles-setup -u chronyd -u warrentestd
    if errors=$(journalctl -b -q --no-pager -p err -u systemd-sysusers \
        -u systemd-tmpfiles-setup -u chronyd -u warrentestd); then
        want "errors: $errors" is "$errors" ""
    else
        want "journalctl failed" false
    fi
    verdict journal "no error from sysusers, tmpfiles and the two services"
}

# an empty machine-id and an empty /run must change nothing: each service
# started once, no preset run over the units, the known list as installed
first_boot() {
    local unit starts stops known messages got=
    record first-boot cat /var/lib/warren/units
    record first-boot sh -c 'find /etc/systemd/system -type l -path "*.wants/*" | sort'
    known=$(sort /var/lib/warren/units 2> /dev/null | tr '\n' ' ')
    want "the known list is '$known'" is "${known% }" "$UNITS"
    messages=$(journalctl -b -q --no-pager -o cat _PID=1) || want "journalctl failed" false
    want "PID 1 logged nothing" test -n "$messages"
    record first-boot grep -Ei 'first boot|preset|machine id' <<< "$messages"
    want "systemd ran a first-boot preset" \
        lacks 'Populated /etc with preset' <(printf '%s\n' "$messages")
    for unit in $SERVICES; do
        starts=$(grep -c "^Started $unit " <<< "$messages")
        stops=$(grep -c "^Stopped $unit " <<< "$messages")
        want "$unit: $starts starts, $stops stops" is "$starts $stops" "1 0"
        got="$got $unit: $starts start, $stops stop;"
    done
    want "a list of pending restarts" absent "$PENDING"
    verdict first-boot "${got# }"
}

services_main() {
    mkdir -p "$LOGS"
    system_running
    failed_units
    services_active
    units_enabled
    chronyd_user
    tracking
    chrony_files
    test_service
    journal
    first_boot
    echo "PHASE services END"
}

[ "${BASH_SOURCE[0]}" != "$0" ] || services_main
