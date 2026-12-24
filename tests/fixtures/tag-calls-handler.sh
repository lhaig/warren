#!/bin/sh
# Tag handler that changes nothing: it logs how Conary called it to
# /tagcalls.log, with every standard input line and whether a named file is on
# disk at that moment.  For a daemon it also logs which units run it, matching
# ExecStart through symlinks.  Shell builtins only: it runs in a root that
# holds nothing but the shell.

units_running() {
    for unit in /usr/lib/systemd/system/*.service; do
        [ -f "$unit" ] || continue
        while IFS= read -r setting; do
            case $setting in
            ExecStart=*)
                command=${setting#ExecStart=}
                command=${command#"${command%%[!@:+!-]*}"}
                command=${command%% *}
                if [ "$command" -ef "$1" ]; then echo "    run by $unit"; fi
                ;;
            esac
        done < "$unit"
    done
}

{
    echo "CALL $*"
    while IFS= read -r line; do
        case $line in
        /*)
            if [ -e "$line" ]; then
                echo "  $line present"
                case $line in /usr/sbin/*) units_running "$line" ;; esac
            else
                echo "  $line absent"
            fi
            ;;
        *) echo "  tags $line" ;;
        esac
    done
} >> /tagcalls.log
