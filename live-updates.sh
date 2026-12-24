#!/usr/bin/env bash
# Show the service tag handlers on a running systemd: boot a Lima VM from a
# clone of an image, install warren-tag-handlers and warren-test-service from
# changeset files, update and remove them, reboot, and check the results.
# Runs on the macOS HOST; works with bash 3.2.
#
#   live-updates.sh [IMAGE]       (default: work/image.raw)
#   live-updates.sh changesets    used by the script itself, in the container:
#                                 the changeset files into work/live-updates/
#
# The image may already hold the two packages: the checks then remove the test
# service first.  The guest gets the changeset files and
# lib/live-updates-guest.sh, no repository and no secret.  The VM and its disk
# are removed on every exit path.  Output of the guest, the raw captures and the
# Conary and journal logs go to work/live-updates/.
# Exit: 0 every check OK, 1 a FAIL or a step that did not finish, 2 usage.
#
# Environment (defaults in parentheses):
#   WORK (this directory's work/)     logs, changesets, clone, Lima yaml
#   CONARY_SRC (../conary)  DEVENV ($CONARY_SRC/devenv/run)
#   LIMACTL (limactl)  LIMA_HOME (~/.lima)  LIMA_MODE (full|plain)
#   REBOOT_WAIT (300)  POLL (2)       seconds
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PY=${PYTHON:-python3}
WORK=${WORK:-$HERE/work}
CONARY_SRC=${CONARY_SRC:-$HERE/../conary}
DEVENV=${DEVENV:-$CONARY_SRC/devenv/run}
LIMACTL=${LIMACTL:-limactl}
REBOOT_WAIT=${REBOOT_WAIT:-300}
POLL=${POLL:-2}
LABEL=localhost@warren:1-test
# the changeset files: package, version, file
WANTED="warren-tag-handlers 1.0 warren-tag-handlers.ccs
warren-test-service 1 warren-test-service-1.ccs
warren-test-service 2 warren-test-service-2.ccs
warren-test-service 3 warren-test-service-3.ccs
warren-test-service 4 warren-test-service-4.ccs
warren-test-service 5 warren-test-service-5.ccs
warren-test-service 6 warren-test-service-6.ccs"
RUN_CHECKS="preflight install start update-unit-and-config config-merge update-program failed-start opted-out formats"
AFTER_CHECKS="after-reboot remove-running reinstall stays-stopped remove-handlers"
GUEST=/var/tmp/live-updates

usage() { echo "usage: $0 [IMAGE]" >&2; exit 2; }
die() { echo "live-updates: $*" >&2; exit 1; }
say() { echo "live-updates: $*"; }

# --- the container part ------------------------------------------------------
# The changeset of each wanted version, absolute (Conary keeps the contents of
# config files itself, so an update from one still merges).  A file is made
# again only when the version on the label is not the one recorded for it.
changesets() {
    local out=$HERE/work/live-updates name version file full record
    mkdir -p "$out"
    # a scratch directory of this container: the default is the shared build
    # state, and the rc file holds the password
    BOOT=$(mktemp -d)
    trap 'rm -rf "${BOOT:?}"' EXIT
    export BOOT REPO_MODE=hosted REPO_LABEL=$LABEL
    # shellcheck source=lib/repo.sh
    . "$HERE/lib/repo.sh"
    repo_init
    repo_probe
    repo_conary rq warren-tag-handlers warren-test-service --all-versions \
        --full-versions --install-label "$LABEL" > "$BOOT/rq.txt"
    : > "$out/versions.new"
    while read -r name version file; do
        full=$(grep -E "^$name=/$LABEL/${version//./\\.}-[0-9]+-[0-9]+\$" "$BOOT/rq.txt" |
            sort -V | tail -n 1) || die "no $name $version on $LABEL"
        record="$file $full"
        if ! { [ -s "$out/$file" ] && grep -qxF "$record" "$out/versions.log" 2> /dev/null; }; then
            rm -f "${out:?}/${file:?}"
            repo_conary changeset "$full" "$out/$file" < /dev/null
            [ -s "$out/$file" ] || die "no changeset for $full"
        fi
        echo "$record" >> "$out/versions.new"
    done <<< "$WANTED"
    mv "$out/versions.new" "$out/versions.log"
}

# --- the host part -----------------------------------------------------------
# guest CMD...: CMD as root in the VM
guest() { "$LIMACTL" shell --workdir / "$name" sudo "$@" < /dev/null; }
# send FILE NAME: copy FILE into the guest as NAME
send() { "$LIMACTL" shell --workdir / "$name" sudo install -D -m 0644 /dev/stdin "$GUEST/$2" < "$1"; }

# evaluate LOG PHASE STATUS CHECK...: the phase passed only when the guest
# script exited 0, reached its end and printed OK for exactly these checks
evaluate() {
    local log=$1 phase=$2 status=$3 got ok=0
    shift 3
    got=$(sed -nE 's/^CHECK (OK|FAIL) ([a-z0-9-]+):.*/\2/p' "$log" | tr '\n' ' ')
    if [ "${got% }" != "$*" ]; then
        say "FAIL $phase: checks run were '${got% }', not '$*'"
        ok=1
    fi
    if grep -q '^CHECK FAIL ' "$log"; then
        ok=1
    fi
    if ! grep -qx "PHASE $phase END" "$log"; then
        say "FAIL $phase: the guest script did not reach its end"
        ok=1
    fi
    if [ "$status" -ne 0 ]; then
        say "FAIL $phase: limactl shell exit $status"
        ok=1
    fi
    return "$ok"
}

# phase NAME CHECK...: run it in the guest and judge it
phase() {
    local phase=$1 status=0 log
    shift
    log=$out/$phase.log
    say "guest phase $phase"
    guest bash "$GUEST/guest.sh" "$phase" > "$log" 2>&1 || status=$?
    cat "$log"
    evaluate "$log" "$phase" "$status" "$@"
}

boot_id() { guest cat /proc/sys/kernel/random/boot_id 2> /dev/null; }

# reboot the guest and wait until it answers from a new boot
reboot_guest() {
    local old new start=$SECONDS
    old=$(boot_id) || old=
    if [ -z "$old" ]; then
        say "FAIL reboot: the guest does not answer"
        return 1
    fi
    say "rebooting the guest (boot $old)"
    # the connection goes down with the guest: the status says nothing
    guest systemctl reboot > /dev/null 2>&1 || true
    while [ $((SECONDS - start)) -lt "$REBOOT_WAIT" ]; do
        sleep "$POLL"
        new=$(boot_id) || continue
        if [ -n "$new" ] && [ "$new" != "$old" ]; then
            say "guest is back after $((SECONDS - start))s (boot $new)"
            return 0
        fi
    done
    say "FAIL reboot: no new boot within ${REBOOT_WAIT}s"
    return 1
}

run_vm() {
    local image=$1 package version file failed=0 started=$SECONDS
    command -v "$LIMACTL" > /dev/null || die "$LIMACTL not found"
    [ -f "$image" ] || die "no image $image"
    image=$(cd "$(dirname "$image")" && pwd)/$(basename "$image")
    mkdir -p "$WORK/live-updates"
    WORK=$(cd "$WORK" && pwd)
    out=$WORK/live-updates   # global: used by phase
    rm -f "${out:?}/run.log" "${out:?}/after-reboot.log" "${out:?}/serial.log" \
        "${out:?}/guest-logs.log"

    say "making the changesets in the container"
    (cd "$CONARY_SRC" && "$DEVENV" bash /distro/live-updates.sh changesets < /dev/null) ||
        die "making the changesets failed"
    while read -r package version file; do
        [ -s "$out/$file" ] || die "no changeset $out/$file ($package $version)"
    done <<< "$WANTED"

    lima_setup live-updates/lima-list
    lima_start "$image" "$out/serial.log" || return 1
    # named files only, never a directory
    while read -r package version file; do
        send "$out/$file" "$file" || die "copying $file to the guest failed"
    done <<< "$WANTED"
    send "$HERE/lib/live-updates-guest.sh" guest.sh || die "copying the guest script failed"

    # shellcheck disable=SC2086 # the check names are words
    phase run $RUN_CHECKS || failed=1
    if reboot_guest; then
        # shellcheck disable=SC2086
        phase after-reboot $AFTER_CHECKS || failed=1
    else
        failed=1
    fi

    # one file with a header per log: the guest has no tar
    guest sh -c "tail -v -n +1 $GUEST/logs/*.log" > "$out/guest-logs.log" ||
        say "could not fetch the guest's logs"

    say "results (logs in $out):"
    cat "$out/run.log" "$out/after-reboot.log" 2> /dev/null | grep '^CHECK ' || true
    say "took $((SECONDS - started))s"
    if [ "$failed" -ne 0 ]; then
        say "FAILED"
        return 1
    fi
    say "all checks passed"
}

case ${1:-} in
changesets)
    [ $# -eq 1 ] || usage
    changesets
    ;;
-*) usage ;;
*)
    [ $# -le 1 ] || usage
    # clone, and the Lima instance with its cleanup
    # shellcheck source=lib/lima-vm.sh
    . "$HERE/lib/lima-vm.sh"
    run_vm "${1:-$WORK/image.raw}"
    ;;
esac
