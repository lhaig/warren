#!/bin/bash
# The guest side of live-updates.sh: installs warren-tag-handlers and
# warren-test-service from the changeset files next to it, updates and removes
# them on the running systemd and checks what happened.  Runs as root in a
# throwaway VM, never anywhere else.
#
#   live-updates-guest.sh run            from a fresh boot to the opt-out update
#   live-updates-guest.sh after-reboot   the reboot, removal and reinstall
#
# Every check prints "CHECK OK name: detail" or "CHECK FAIL name: reasons
# (detail)", and the phase ends with "PHASE name END".  No -e: a failing command
# becomes a FAIL line and the later checks still run.  What systemd and Conary
# printed goes to logs/ next to the script.
set -uo pipefail
export LC_ALL=C

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
LOGS=$HERE/logs
SVC=warrentestd.service
ROUNDS=${ROUNDS:-10}
UNIT_DIR=/etc/systemd/system
PENDING=/run/warren/units-pending
STATE=/var/lib/warrentest
CONF=/etc/warrentestd.conf

why=
# want WHAT CMD...: WHAT is a reason for a FAIL when CMD fails
want() {
    local what=$1
    shift
    "$@" > /dev/null 2>&1 || why="$why; $what"
}

# verdict NAME DETAIL: the line of one check
verdict() {
    if [ -z "$why" ]; then
        echo "CHECK OK $1: $2"
    else
        echo "CHECK FAIL $1: ${why#; } ($2)"
    fi
    why=
}

# record NAME CMD...: the raw output and the exit status of CMD, shown and added
# to logs/NAME.log
record() {
    local log=$LOGS/$1.log rc=0 out
    shift
    out=$("$@" 2>&1) || rc=$?
    {
        printf '$'
        printf ' %q' "$@"
        printf '\n'
        [ -z "$out" ] || printf '%s\n' "$out"
        echo "(exit $rc)"
    } | tee -a "$log"
}

prop() { systemctl show -p "$1" --value "$SVC"; }
active() { systemctl is-active "$SVC" 2> /dev/null; }
enabled() { systemctl is-enabled "$SVC" 2> /dev/null; }
version_of() {
    conary query "$1" 2> /dev/null | sed -n "s/^$1=\([^-]*\)-.*/\1/p"
}
installed() { [ -n "$(version_of "$1")" ]; }
is() { [ "$1" = "$2" ]; }
differs() { [ "$1" != "$2" ]; }
running_pid() { [ -n "$1" ] && [ "$1" != 0 ]; }
absent() { [ ! -e "$1" ] && [ ! -L "$1" ]; }
lacks() { ! grep -q "$1" "$2"; }

# status_is PROGRAM CONFIG GREETING: what the program wrote.  Type=simple
# returns before the program has run, so wait a few seconds for it.
status_is() {
    local expected i
    expected=$(printf 'program=%s\nconfig=%s\ngreeting=%s' "$1" "$2" "$3")
    for i in $(seq 50); do
        [ "$(cat "$STATE/status" 2> /dev/null)" != "$expected" ] || return 0
        sleep 0.1
    done
    return 1
}

# detected FILE: the handler reported that the restart failed.  The line that
# only announces the restart names the unit too and does not count.
detected() {
    grep -Eq 'warrentestd\.service[^:]* is not active after the restart|the restart of .*warrentestd\.service.* failed' "$1"
}

cursor=
mark() {
    journalctl --sync
    cursor=$(journalctl -n 0 --show-cursor | sed -n 's/^-- cursor: //p')
}
journal_since() {
    journalctl --sync
    journalctl --after-cursor="$cursor" --no-pager -o cat "$@"
}
count() { grep -c "$1" "$journal" || true; }

# job TAG CMD...: one Conary job; job_rc, job_log and what PID 1 did meanwhile
job() {
    local tag=$1
    shift
    job_log=$LOGS/$tag.conary.log
    journal=$LOGS/$tag.journal.log
    mark
    job_rc=0
    "$@" > "$job_log" 2>&1 || job_rc=$?
    journal_since _PID=1 > "$journal"
    reloads=$(count '^Reloading finished in')
    starts=$(count '^Started warrentestd\.service ')
    stops=$(count '^Stopped warrentestd\.service ')
    echo "--- $*: exit $job_rc, $reloads reload(s), $stops stop(s), $starts start(s)"
    sed 's/^/  /' "$job_log"
}

# update TAG VERSION: that version of the test service, from its changeset
update() {
    job "$1" conary update "$HERE/warren-test-service-$2.ccs"
    want "conary exit $job_rc" is "$job_rc" 0
    want "installed version is '$(version_of warren-test-service)', not $2" \
        is "$(version_of warren-test-service)" "$2"
    want "the pending list is still there" absent "$PENDING"
}

start_service() {
    systemctl reset-failed "$SVC" 2> /dev/null || true
    systemctl start "$SVC"
}

wait_for_boot() {
    record is-system-running-early systemctl is-system-running
    record is-system-running-booted timeout 600 systemctl is-system-running --wait
}

preflight() {
    local -a new=()
    local dependencies="dependencies not tested, both packages are installed"
    want "no conary" command -v conary
    want "conary query fails as root" conary query filesystem
    want "no systemd-sysusers" command -v systemd-sysusers
    want "no final 'disable *' preset" grep -qx 'disable \*' \
        /usr/lib/systemd/system-preset/99-default-disable.preset
    installed warren-tag-handlers || new+=("$HERE/warren-tag-handlers.ccs")
    installed warren-test-service || new+=("$HERE/warren-test-service-1.ccs")
    if [ ${#new[@]} -gt 0 ]; then
        record preflight-dependencies conary update --test "${new[@]}"
        want "the dependencies do not resolve" \
            grep -qx '(exit 0)' "$LOGS/preflight-dependencies.log"
        dependencies="dependencies without --no-deps"
    fi
    verdict preflight "conary, systemd-sysusers, preset, $dependencies"
}

install_first() {
    local scenario user=created
    ! getent passwd warrentest > /dev/null || user="existed already: its creation is not shown"
    # an image that holds the packages: its service runs, and goes first
    if installed warren-test-service; then
        want "erasing the installed test service failed" \
            conary erase warren-test-service
    fi
    if installed warren-tag-handlers; then
        scenario="handlers installed before, version 1 alone"
        job install conary update "$HERE/warren-test-service-1.ccs"
    else
        scenario="handlers and version 1 in one job"
        job install conary update "$HERE/warren-tag-handlers.ccs" \
            "$HERE/warren-test-service-1.ccs"
    fi
    want "conary exit $job_rc" is "$job_rc" 0
    want "version 1 is not installed" is "$(version_of warren-test-service)" 1
    want "no user warrentest" getent passwd warrentest
    want "state directory is '$(stat -c '%a %U:%G' "$STATE" 2> /dev/null)'" \
        is "$(stat -c '%a %U:%G' "$STATE" 2> /dev/null)" "750 warrentest:warrentest"
    want "unit is '$(enabled)', not enabled" is "$(enabled)" enabled
    want "unit is '$(active)': the update started it" is "$(active)" inactive
    want "the journal shows a start" is "$starts" 0
    verdict install "$scenario; user $user"
}

first_start() {
    want "systemctl start fails" start_service
    want "no status file of version 1" status_is 1 1 hello
    want "unit is '$(active)'" is "$(active)" active
    verdict start "started by hand, the program wrote its status"
}

# restarted TAG VERSION PROGRAM CONFIG GREETING NAME: an update that must give
# one reload and one restart
restarted() {
    local pid invocation
    pid=$(prop MainPID) invocation=$(prop InvocationID)
    want "not running before the update" running_pid "$pid"
    update "$1" "$2"
    want "$reloads daemon-reloads, not 1" is "$reloads" 1
    want "$stops stops, not 1" is "$stops" 1
    want "$starts starts, not 1" is "$starts" 1
    want "no MainPID" running_pid "$(prop MainPID)"
    want "MainPID unchanged" differs "$(prop MainPID)" "$pid"
    want "InvocationID unchanged" differs "$(prop InvocationID)" "$invocation"
    want "unit is '$(active)'" is "$(active)" active
    want "status file does not show $3/$4/$5" status_is "$3" "$4" "$5"
    verdict "$6" "MainPID $pid -> $(prop MainPID), $reloads reload, $stops stop, $starts start"
}

updates() {
    sed -i 's/^greeting=hello$/greeting=edited-locally/' "$CONF"
    restarted update-2 2 1 2 edited-locally update-unit-and-config
    want "local greeting line lost" grep -qx greeting=edited-locally "$CONF"
    want "shipped revision 2 missing" grep -qx revision=2 "$CONF"
    verdict config-merge "$(grep -v '^#' "$CONF" | tr '\n' ' ')"
    restarted update-3 3 3 2 edited-locally update-program
}

failed_start() {
    local i hits=0 first second version hit
    for i in $(seq "$ROUNDS"); do
        if [ "$i" -gt 1 ]; then
            systemctl reset-failed "$SVC" 2> /dev/null || true
            job "round-$i-to-3" conary update "$HERE/warren-test-service-3.ccs"
        fi
        start_service
        want "round $i: version 3 did not start" status_is 3 2 edited-locally
        want "round $i: unit is '$(active)' before the update" is "$(active)" active
        # manual starts count against the start limit too
        systemctl reset-failed "$SVC" 2> /dev/null || true
        job "round-$i-to-4" conary update "$HERE/warren-test-service-4.ccs"
        first=$(active)
        sleep 1
        second=$(active)
        version=$(version_of warren-test-service)
        hit=no
        if detected "$job_log"; then
            hit=yes
            hits=$((hits + 1))
        fi
        echo "round $i: exit $job_rc, reported $hit, is-active $first then $second, installed $version" |
            tee -a "$LOGS/failed-start.log"
        want "round $i: installed version $version, not 4" is "$version" 4
        want "round $i: unit is '$second', not failed" is "$second" failed
        # a start refused for coming too often would look like a detection
        want "round $i: systemd refused a start as too frequent" \
            lacks 'start-limit\|repeated too quickly' "$journal"
    done
    want "reported in only $hits of $ROUNDS rounds" is "$hits" "$ROUNDS"
    verdict failed-start "reported in $hits of $ROUNDS rounds"
}

opted_out() {
    local pid invocation
    systemctl reset-failed "$SVC" 2> /dev/null || true
    update update-5 5
    start_service
    want "version 5 did not start" status_is 5 2 edited-locally
    pid=$(prop MainPID) invocation=$(prop InvocationID)
    want "not running before the update" running_pid "$pid"
    update update-6 6
    want "MainPID changed" is "$(prop MainPID)" "$pid"
    want "InvocationID changed" is "$(prop InvocationID)" "$invocation"
    want "$reloads daemon-reloads, not 1" is "$reloads" 1
    want "$stops stops, $starts starts" is "$stops $starts" "0 0"
    want "NeedDaemonReload is not no" is "$(prop NeedDaemonReload)" no
    record opted-out-unit systemctl cat "$SVC"
    want "systemd does not show unit revision 6" \
        grep -qx '# unit revision 6' "$LOGS/opted-out-unit.log"
    want "the handler did not say that it leaves it" \
        grep -q "not restarting $SVC" "$job_log"
    verdict opted-out "MainPID $pid kept, $reloads reload, unit revision 6 loaded"
}

# the real formats of what the handler reads, for the systemctl stand-in
formats() {
    local dropin=$UNIT_DIR/$SVC.d/50-live-updates.conf
    mkdir -p "$UNIT_DIR/$SVC.d"
    printf '[Service]\nEnvironment=LIVE_UPDATES=1\n' > "$dropin"
    systemctl daemon-reload
    record list-units systemctl list-units --type=service \
        --state=active,reloading,activating --plain --no-legend --full --no-pager
    record show systemctl show -p FragmentPath -p DropInPaths -p ExecStart -- "$SVC"
    want "list-units does not list the service" \
        grep -q "^$SVC  *loaded active running " "$LOGS/list-units.log"
    want "show: no FragmentPath" grep -q '^FragmentPath=/usr/lib/systemd/system/' "$LOGS/show.log"
    want "show: the drop-in is not in DropInPaths" \
        grep -q '^DropInPaths=.*50-live-updates\.conf' "$LOGS/show.log"
    want "show: ExecStart without path=" \
        grep -q '^ExecStart={ path=/usr/bin/warrentestd ;' "$LOGS/show.log"
    rm "${dropin:?}"

    printf '[Service]\nExecStart=/usr/bin/sleep infinity\n' > "$UNIT_DIR/t@.service"
    printf '[Service]\nType=oneshot\nExecStart=/usr/bin/true\n' > "$UNIT_DIR/live-done.service"
    printf '[Service]\nType=oneshot\nExecStart=/usr/bin/sleep 5\n' > "$UNIT_DIR/live-busy.service"
    systemctl daemon-reload
    record template-stop systemctl stop -- 't@*.service'
    record oneshot-finished systemctl start live-done.service
    record oneshot-finished systemctl try-restart -- live-done.service
    record oneshot-finished systemctl is-active -- live-done.service
    record oneshot-activating systemctl start --no-block live-busy.service
    sleep 1
    record oneshot-activating systemctl list-units --type=service \
        --state=activating --plain --no-legend --full --no-pager
    record oneshot-activating systemctl try-restart -- live-busy.service
    record oneshot-activating systemctl is-active -- live-busy.service
    rm "${UNIT_DIR:?}/t@.service" "${UNIT_DIR:?}/live-done.service" \
        "${UNIT_DIR:?}/live-busy.service"
    systemctl daemon-reload
    verdict formats "captured list-units, show, template stop and oneshot"
}

after_reboot() {
    want "unit is '$(active)' after the reboot" is "$(active)" active
    want "no MainPID" running_pid "$(prop MainPID)"
    want "unit is '$(enabled)'" is "$(enabled)" enabled
    want "a pending list after the boot" absent "$PENDING"
    want "status file does not show the program of version 6" status_is 6 2 edited-locally
    verdict after-reboot "MainPID $(prop MainPID), program 6"
}

remove_running() {
    local marker=$UNIT_DIR/$SVC.d/60-live-updates.conf links conf=gone
    mkdir -p "$UNIT_DIR/$SVC.d"
    cat > "$marker" <<'UNIT'
[Service]
ExecStop=+/usr/bin/sh -c 'if [ -f /usr/bin/warrentestd ] && [ -f /usr/lib/systemd/system/warrentestd.service ]; then echo live-updates-marker: files present; else echo live-updates-marker: files gone; fi'
UNIT
    systemctl daemon-reload
    want "not running before the removal" is "$(active)" active
    job remove conary erase warren-test-service
    journal_since > "$LOGS/remove.all-journal.log"
    grep -E 'warrentestd|live-updates-marker' "$LOGS/remove.all-journal.log" | sed 's/^/  /'
    want "conary exit $job_rc" is "$job_rc" 0
    want "still installed" is "$(version_of warren-test-service)" ""
    want "the files were not there when it stopped" \
        grep -qx 'live-updates-marker: files present' "$LOGS/remove.all-journal.log"
    want "$stops stops, not 1" is "$stops" 1
    want "unit is '$(active)'" differs "$(active)" active
    want "unit is still enabled" differs "$(enabled)" enabled
    links=$(find "$UNIT_DIR" -type l -name "$SVC")
    want "links left: $links" is "$links" ""
    want "user gone" getent passwd warrentest
    want "state directory gone" test -d "$STATE"
    [ ! -e "$CONF" ] || conf=kept
    verdict remove-running "stopped with its files on disk; user and state stay; edited $CONF $conf"
    rm "${marker:?}"
    rmdir "$UNIT_DIR/$SVC.d" 2> /dev/null || true
    systemctl daemon-reload
}

reinstall() {
    update reinstall 1
    want "unit is '$(enabled)', not enabled" is "$(enabled)" enabled
    want "unit is '$(active)': the install started it" is "$(active)" inactive
    want "$starts starts" is "$starts" 0
    verdict reinstall "handlers installed before, version 1 alone: enabled, not started; user existed already"
}

stays_stopped() {
    want "unit is '$(active)' before the update" is "$(active)" inactive
    update stopped-to-2 2
    want "unit is '$(active)'" is "$(active)" inactive
    want "$stops stops, $starts starts" is "$stops $starts" "0 0"
    want "$reloads daemon-reloads, not 1" is "$reloads" 1
    verdict stays-stopped "unit changed while stopped: still inactive, $reloads reload"
}

remove_handlers() {
    local pid
    start_service
    want "not running before the removal" is "$(active)" active
    pid=$(prop MainPID)
    job remove-handlers conary erase warren-tag-handlers
    want "conary exit $job_rc" is "$job_rc" 0
    want "still installed" is "$(version_of warren-tag-handlers)" ""
    want "unit is '$(active)'" is "$(active)" active
    want "MainPID changed" is "$(prop MainPID)" "$pid"
    want "unit is '$(enabled)'" is "$(enabled)" enabled
    verdict remove-handlers "MainPID $pid kept, still enabled"
}

main() {
    mkdir -p "$LOGS"
    case ${1:-} in
    run)
        wait_for_boot
        preflight
        install_first
        first_start
        updates
        failed_start
        opted_out
        formats
        ;;
    after-reboot)
        wait_for_boot
        after_reboot
        remove_running
        reinstall
        stays_stopped
        remove_handlers
        ;;
    *) echo "usage: $0 run|after-reboot" >&2; exit 2 ;;
    esac
    echo "PHASE $1 END"
}

[ "${BASH_SOURCE[0]}" != "$0" ] || main "$@"
