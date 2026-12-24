#!/usr/bin/bash
# A stand-in systemctl for the units handler tests.  It logs every call to
# /systemctl.log, hands preset and is-enabled to the real one, and plays the
# running manager for the rest.  A service is /stub/services/NAME, a shell
# file: state, fragment, dropins, program and on_restart ("fail": try-restart
# fails; "die": it succeeds and the service is failed right after; "warn": it
# fails and the service runs).  /stub/fail holds verbs that fail.  The output
# of list-units and show is made from the lines systemd 262 printed on a booted
# system (units-systemctl-real.txt, installed as /stub/real.txt).  "late" is
# what a real Type=simple service does whose program fails at once: it still
# answers "active" right after try-restart, and is failed a moment later, here
# after the next call of the stand-in sleep.  "ran": a oneshot, which is
# inactive after its restart.
# Builtins only.
echo "$*${SYSTEMD_OFFLINE:+ [offline]}" >> /systemctl.log
verb=$1
shift
load() {
    state=inactive fragment= dropins= program= on_restart= type=simple
    [ ! -f "/stub/services/$1" ] || . "/stub/services/$1"
}
# real PREFIX: set line to the captured line that starts with PREFIX
real() {
    while IFS= read -r line; do
        [[ $line != "$1"* ]] || return 0
    done < /stub/real.txt
    echo "no captured line $1" >&2
    exit 1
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
        [[ ,$wanted, != *",$state,"* ]] || {
            real "warrentestd.service "
            line=${line/#warrentestd.service/"${file##*/}"}
            echo "${line/ active / $state }"
        }
    done
    ;;
show)
    load "${!#}"
    echo "FragmentPath=$fragment"
    # every service has the drop-in Fedora's systemd ships
    real DropInPaths=
    read -r fedora rest <<< "$line"
    echo "$fedora${dropins:+ $dropins}"
    real ExecStart=
    echo "${line//\/usr\/bin\/warrentestd/"$program"}"
    echo "Type=$type"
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
        late) echo "$unit" >> /stub/late ;;
        ran) echo state=inactive >> "/stub/services/$unit" ;;
        *) echo state=active >> "/stub/services/$unit" ;;
        esac
    done
    exit $status
    ;;
is-active)
    load "${!#}"
    echo "$state"
    [ "$state" = active ] || exit 3
    ;;
stop)
    for unit in "$@"; do
        [ ! -e "/usr/lib/systemd/system/$unit" ] ||
            echo "stopped while on disk: $unit" >> /systemctl.log
    done
    ;;
esac
