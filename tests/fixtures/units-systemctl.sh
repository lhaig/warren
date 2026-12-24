#!/usr/bin/bash
# A stand-in systemctl for the units handler tests.  It logs every call to
# /systemctl.log, hands preset and is-enabled to the real one, and plays the
# running manager for the rest.  A service is /stub/services/NAME, a shell
# file: state, fragment, dropins, program and on_restart ("fail": try-restart
# fails; "die": it succeeds and the service is failed right after; "warn": it
# fails and the service runs).  /stub/fail holds verbs that fail.  The output
# of list-units and show is what the handler assumes the real one prints.
# Builtins only.
echo "$*${SYSTEMD_OFFLINE:+ [offline]}" >> /systemctl.log
verb=$1
shift
load() {
    state=inactive fragment= dropins= program= on_restart=
    [ ! -f "/stub/services/$1" ] || . "/stub/services/$1"
}
fail=
[ ! -f /stub/fail ] || fail=$(< /stub/fail)
[[ " $fail " != *" $verb "* ]] || exit 1
case $verb in
preset | is-enabled) exec /usr/local/real/systemctl "$verb" "$@" ;;
is-system-running)
    if [ -e /stub/offline ]; then
        echo offline
        exit 1
    fi
    echo running
    ;;
list-units)
    wanted=
    for option in "$@"; do
        [[ $option != --state=* ]] || wanted=${option#--state=}
    done
    for file in /stub/services/*; do
        [ -f "$file" ] || continue
        load "${file##*/}"
        [[ ,$wanted, != *",$state,"* ]] ||
            echo "${file##*/} loaded $state running A test service"
    done
    ;;
show)
    load "${!#}"
    echo "FragmentPath=$fragment"
    echo "DropInPaths=$dropins"
    echo "ExecStart={ path=$program ; argv[]=$program --flag ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }"
    ;;
try-restart)
    status=0
    for unit in "$@"; do
        [ "$unit" != -- ] || continue
        load "$unit"
        case $on_restart in
        fail)
            echo state=failed >> "/stub/services/$unit"
            status=1
            ;;
        die) echo state=failed >> "/stub/services/$unit" ;;
        warn) status=1 ;;
        *) echo state=active >> "/stub/services/$unit" ;;
        esac
    done
    exit $status
    ;;
is-active)
    load "${!#}"
    echo "$state"
    [ "$state" = active ]
    ;;
stop)
    for unit in "$@"; do
        [ ! -e "/usr/lib/systemd/system/$unit" ] ||
            echo "stopped while on disk: $unit" >> /systemctl.log
    done
    ;;
esac
