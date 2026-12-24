# shellcheck shell=bash
# One throwaway Lima instance booted from a clone of an image, for boot-vm.sh
# and live-updates.sh.  Runs on the macOS host; works with bash 3.2.
#
# Source this file; it defines functions and does nothing else.  The caller
# sets HERE, WORK (absolute), PY, LIMACTL and a function say.  lima_setup fixes
# the instance name and takes over the EXIT, INT and TERM traps: from then on
# the instance, its yaml and its disk are removed on every exit path, and no
# other instance is touched.

# APFS clone: instant and no extra space; a plain copy elsewhere
clone() { cp -c "$1" "$2" 2> /dev/null || cp "$1" "$2"; }

# lima_setup LISTS: LISTS prefixes the names of the two "limactl list" records
# in WORK.  Sets name, yaml, disk and lima_dir.
lima_setup() {
    name='' yaml='' disk='' lima_started=0 lima_lists=$WORK/$1
    # fixed before the trap exists: the trap only ever touches this one name
    name=conary-proof-$$-$(date +%s)
    case $name in *[!a-z0-9-]*) echo "bad instance name $name" >&2; exit 1 ;; esac
    lima_dir=${LIMA_HOME:-$HOME/.lima}/$name
    yaml=$WORK/lima-$name.yaml
    disk=$WORK/lima-$name.raw
    trap lima_cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
}

lima_cleanup() {
    local rc=$?
    if [ "$lima_started" -eq 1 ]; then
        "$LIMACTL" stop -f "$name" > /dev/null 2>&1 || true
        "$LIMACTL" delete -f "$name" > /dev/null 2>&1 || true
        say "instance $name stopped and deleted; limactl list after:"
        "$LIMACTL" list 2>&1 | tee "$lima_lists-after.txt" || true
    fi
    rm -f "${yaml:?}" "${disk:?}"
    exit "$rc"
}

# Lima names the serial log serialv.log (vz) or serial.log (qemu)
copy_serial() {
    local dir=$1 out=$2 f
    : > "$out.tmp"
    for f in "$dir"/serial*.log; do
        [ -f "$f" ] && cat "$f" >> "$out.tmp"
    done
    mv "$out.tmp" "$out"
}

# lima_start IMAGE LOG: boot a clone of IMAGE.  LOG gets the serial log when
# the start fails; lima_started_at is SECONDS at the start.  Callers use
# "lima_start ... || return 1", where set -e does nothing in here.
lima_start() {
    local image=$1 log=$2
    say "limactl list before:"
    "$LIMACTL" list 2>&1 | tee "$lima_lists-before.txt" || true
    clone "$image" "$disk" || { say "cannot clone $image"; return 1; }
    "$PY" "$HERE/boot_check.py" lima-yaml "$disk" "${LIMA_MODE:-full}" > "$yaml" ||
        { say "cannot write $yaml"; return 1; }
    : > "$log" || return 1
    say "starting instance $name from $yaml"
    lima_started_at=$SECONDS
    lima_started=1
    "$LIMACTL" start --name="$name" --tty=false --timeout=10m "$yaml" || {
        copy_serial "$lima_dir" "$log"
        say "limactl start failed"
        return 1
    }
    say "limactl start returned after $((SECONDS - lima_started_at))s"
}
