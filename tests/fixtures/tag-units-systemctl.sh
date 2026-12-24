#!/usr/bin/bash
# A stand-in systemctl for the handler order tests: when the units handler
# applies a preset it says what the handlers before it have left behind.
# Builtins only.
case $1 in
is-enabled)
    echo disabled
    exit 1
    ;;
preset)
    user=no
    while IFS=: read -r name rest; do
        [ "$name" != warrentest ] || user=yes
    done < /etc/passwd
    dir=no
    [ ! -d /var/lib/warrentest ] || dir=yes
    echo "units called: user=$user directory=$dir"
    ;;
esac
