#!/usr/bin/env bash
# Boot the bootstrap image and check the selftest line.
# Runs on the macOS HOST, not in the container; works with bash 3.2.
#
#   boot-vm.sh qemu IMAGE    QEMU/HVF boot; powers itself off after the selftest
#   boot-vm.sh lima IMAGE    Lima (vz) instance; stays up, then is deleted
#
# Both runners boot a clone (cp -c) of IMAGE, never IMAGE itself, and remove it
# on every exit path.  The expected trove count is N+2 from work/manifest.tsv
# (N RPM capsules + the conary trove + group-bootstrap), never hard-coded.
# Exit: 0 ok, 1 FAIL / count mismatch / no poweroff / start failed,
#       2 usage, 124 timeout.
#
# Environment (defaults in parentheses):
#   WORK (this directory's work/)   logs, clones, the Lima yaml
#   TIMEOUT (300)                   seconds to the selftest line
#   EXPECTED (manifest lines + 2)   test override of the expected count only
#   POLL (1)  SHUTDOWN_WAIT (60)  KILL_GRACE (5)   seconds
#   QEMU (qemu-system-aarch64)  QEMU_SHARE (/opt/homebrew/share/qemu)
#   EDK2_CODE  EDK2_VARS (from QEMU_SHARE)             qemu runner
#   LIMACTL (limactl)  LIMA_HOME (~/.lima)  LIMA_MODE (full|plain)  lima runner
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
CHECK=$HERE/boot_check.py
PY=${PYTHON:-python3}
WORK=${WORK:-$HERE/work}
TIMEOUT=${TIMEOUT:-300}
POLL=${POLL:-1}
SHUTDOWN_WAIT=${SHUTDOWN_WAIT:-60}
KILL_GRACE=${KILL_GRACE:-5}
QEMU=${QEMU:-qemu-system-aarch64}
QEMU_SHARE=${QEMU_SHARE:-/opt/homebrew/share/qemu}
EDK2_CODE=${EDK2_CODE:-$QEMU_SHARE/edk2-aarch64-code.fd}
if [ -z "${EDK2_VARS:-}" ]; then
    EDK2_VARS=$QEMU_SHARE/edk2-aarch64-vars.fd
    # its name before qemu 11.2
    [ -f "$EDK2_VARS" ] || [ ! -f "$QEMU_SHARE/edk2-arm-vars.fd" ] ||
        EDK2_VARS=$QEMU_SHARE/edk2-arm-vars.fd
fi
LIMACTL=${LIMACTL:-limactl}

usage() { echo "usage: $0 qemu|lima IMAGE" >&2; exit 2; }
die() { echo "boot-vm: $*" >&2; exit 1; }
say() { echo "boot-vm: $*"; }

[ $# -eq 2 ] || usage
runner=$1
IMAGE=$2
case $runner in qemu | lima) ;; *) usage ;; esac
case $TIMEOUT in '' | *[!0-9]*) die "TIMEOUT must be a number of seconds" ;; esac
[ -f "$IMAGE" ] || die "no image $IMAGE"
[ -f "$WORK/manifest.tsv" ] || die "no $WORK/manifest.tsv (run fetch-rpms.sh)"
IMAGE=$(cd "$(dirname "$IMAGE")" && pwd)/$(basename "$IMAGE")
mkdir -p "$WORK"
WORK=$(cd "$WORK" && pwd)

if [ -n "${EXPECTED:-}" ]; then
    expected=$EXPECTED
else
    expected=$("$PY" "$CHECK" expected "$WORK/manifest.tsv")
fi
say "expecting $expected troves (manifest lines + conary + group-bootstrap)"

# APFS clone: instant and no extra space; a plain copy elsewhere
clone() { cp -c "$1" "$2" 2> /dev/null || cp "$1" "$2"; }

# stop a process: TERM, then KILL after KILL_GRACE seconds
stop_pid() {
    local pid=$1 i=0
    kill -0 "$pid" 2> /dev/null || return 0
    kill "$pid" 2> /dev/null || true
    while kill -0 "$pid" 2> /dev/null && [ "$i" -lt "$((KILL_GRACE * 10))" ]; do
        sleep 0.1
        i=$((i + 1))
    done
    kill -0 "$pid" 2> /dev/null && kill -9 "$pid" 2> /dev/null
    wait "$pid" 2> /dev/null || true
    return 0
}

# --- qemu -------------------------------------------------------------------
run_qemu() {
    command -v "$QEMU" > /dev/null || die "$QEMU not found"
    [ -f "$EDK2_CODE" ] || die "no firmware $EDK2_CODE"
    [ -f "$EDK2_VARS" ] || die "no firmware vars template $EDK2_VARS"
    local log=$WORK/boot-qemu.log
    # globals: the EXIT trap runs after this function has returned
    tmp='' pid=''
    tmp=$(mktemp -d "$WORK/boot-qemu.XXXXXX")
    cleanup() {
        local rc=$?
        [ -z "$pid" ] || stop_pid "$pid"
        [ -z "$tmp" ] || rm -rf "$tmp"
        exit "$rc"
    }
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    clone "$IMAGE" "$tmp/image.raw"
    # the vars file must be writable and as large as the code file
    cp "$EDK2_VARS" "$tmp/vars.fd"
    : > "$log"
    # The SMBIOS type 11 string becomes the systemd credential
    # bootstrap.selftest.poweroff: the unit powers off only when it exists.
    # virtio-net user networking is always attached so that networkd and
    # cloud-init do not wait for a link.  The serial port goes to a file
    # (no tty, so a background job cannot stop on SIGTTIN).
    "$QEMU" -M virt -accel hvf -cpu host -m 2G \
        -drive if=pflash,format=raw,readonly=on,file="$EDK2_CODE" \
        -drive if=pflash,format=raw,file="$tmp/vars.fd" \
        -drive if=virtio,format=raw,file="$tmp/image.raw" \
        -nic user,model=virtio-net-pci \
        -smbios type=11,value=io.systemd.credential:bootstrap.selftest.poweroff=1 \
        -display none -monitor none -serial "file:$log" \
        < /dev/null > "$tmp/qemu.out" 2>&1 &
    pid=$!
    say "qemu pid $pid, serial log $log, timeout ${TIMEOUT}s"

    local start=$SECONDS rc msg
    while :; do
        rc=0
        msg=$("$PY" "$CHECK" check "$log" "$expected") || rc=$?
        case $rc in
            0) break ;;
            3) ;;
            *) say "$msg"; return 1 ;;
        esac
        if ! kill -0 "$pid" 2> /dev/null; then
            say "qemu exited without a BOOTSTRAP-SELFTEST line (see $tmp/qemu.out)"
            cat "$tmp/qemu.out" >&2 || true
            return 1
        fi
        if [ $((SECONDS - start)) -ge "$TIMEOUT" ]; then
            say "timeout: no BOOTSTRAP-SELFTEST line in ${TIMEOUT}s"
            return 124
        fi
        sleep "$POLL"
    done
    local took=$((SECONDS - start))
    say "$msg"
    say "boot to the selftest line: ${took}s"
    say "failed units seen by the selftest: $("$PY" "$CHECK" failed-units "$log")"

    # the unit powers off after the line: qemu must exit by itself
    local waited=0
    while kill -0 "$pid" 2> /dev/null; do
        if [ "$waited" -ge "$SHUTDOWN_WAIT" ]; then
            say "qemu still running ${SHUTDOWN_WAIT}s after the selftest: no poweroff"
            return 1
        fi
        sleep "$POLL"
        waited=$((waited + 1))
    done
    say "qemu powered off ${waited}s after the line"
    # a second selftest line (or a late FAIL) would only show up now
    rc=0
    msg=$("$PY" "$CHECK" check "$log" "$expected") || rc=$?
    [ "$rc" -eq 0 ] || { say "final log check: $msg"; return 1; }
    return 0
}

# --- lima -------------------------------------------------------------------
run_lima() {
    command -v "$LIMACTL" > /dev/null || die "$LIMACTL not found"
    local home=${LIMA_HOME:-$HOME/.lima} log=$WORK/boot-lima.log
    name='' yaml='' disk='' started=0   # globals: the EXIT trap runs after return
    # fixed before the trap exists: the trap only ever touches this one name
    name=conary-proof-$$-$(date +%s)
    case $name in *[!a-z0-9-]*) die "bad instance name $name" ;; esac
    yaml=$WORK/lima-$name.yaml
    disk=$WORK/lima-$name.raw
    cleanup() {
        local rc=$?
        if [ "$started" -eq 1 ]; then
            "$LIMACTL" stop -f "$name" > /dev/null 2>&1 || true
            "$LIMACTL" delete -f "$name" > /dev/null 2>&1 || true
            say "instance $name stopped and deleted; limactl list after:"
            "$LIMACTL" list 2>&1 | tee "$WORK/boot-lima-list-after.txt" || true
        fi
        rm -f "$yaml" "$disk"
        exit "$rc"
    }
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    say "limactl list before:"
    "$LIMACTL" list 2>&1 | tee "$WORK/boot-lima-list-before.txt" || true
    clone "$IMAGE" "$disk"
    "$PY" "$CHECK" lima-yaml "$disk" "${LIMA_MODE:-full}" > "$yaml"
    : > "$log"
    say "starting instance $name from $yaml"
    local start=$SECONDS
    started=1
    "$LIMACTL" start --name="$name" --tty=false --timeout=10m "$yaml" || {
        copy_serial "$home/$name" "$log"
        say "limactl start failed"
        return 1
    }
    say "limactl start returned after $((SECONDS - start))s"

    # the selftest runs after cloud-final: wait for its line in the serial log
    local rc msg
    while :; do
        copy_serial "$home/$name" "$log"
        rc=0
        msg=$("$PY" "$CHECK" check "$log" "$expected") || rc=$?
        case $rc in
            0) break ;;
            3) ;;
            *) say "$msg"; return 1 ;;
        esac
        if [ $((SECONDS - start)) -ge "$TIMEOUT" ]; then
            say "timeout: no BOOTSTRAP-SELFTEST line in ${TIMEOUT}s"
            return 124
        fi
        sleep "$POLL"
    done
    say "$msg"
    say "boot to the selftest line: $((SECONDS - start))s (including limactl start)"

    local shell_log=$WORK/boot-lima-shell.log out
    {
        echo "--- systemctl --failed"
        "$LIMACTL" shell "$name" systemctl --failed --no-legend --plain || true
        echo "--- cloud-init status --long"
        "$LIMACTL" shell "$name" cloud-init status --long || true
    } > "$shell_log" 2>&1
    cat "$shell_log"
    say "failed units seen by the selftest: $("$PY" "$CHECK" failed-units "$log")"
    out=$("$LIMACTL" shell "$name" sudo conary query) || { say "conary query failed in the guest"; return 1; }
    out=$(printf '%s\n' "$out" | wc -l)
    if ! "$PY" "$CHECK" same-count "$out" "$expected"; then
        say "conary query | wc -l is $out, expected $expected"
        return 1
    fi
    say "limactl shell conary query | wc -l = $expected"
    # still up: the selftest did not power the guest off
    "$LIMACTL" shell "$name" true || { say "guest not reachable after the selftest"; return 1; }
    return 0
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

case $runner in
    qemu) run_qemu ;;
    lima) run_lima ;;
esac
