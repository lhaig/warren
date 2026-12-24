#!/usr/bin/bash
# A stand-in units handler for the handler order tests: it says that it was
# called and what the handlers before it have left behind.  Builtins only.
user=no
while IFS=: read -r name rest; do
    [ "$name" != warrentest ] || user=yes
done < /etc/passwd
dir=no
[ ! -d /var/lib/warrentest ] || dir=yes
echo "units called: user=$user directory=$dir"
