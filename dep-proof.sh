#!/bin/bash
# Dependency proof: an rpm requirement is carried as a Conary dependency.
#
# Usage (as root, for rpm's chroot):
#   devenv/run --root bash /distro/dep-proof.sh /distro/work
#
# Needs the repository filled by commit-capsules.sh.  Picks a capsule A whose
# rpm requires exactly one other package B of the set (depproof.py; neither
# has scriptlets, an empty root has no /bin/sh), then runs against an empty
# scratch root under $BOOT:
#   1. conary update A         must fail, naming the unresolved requirement
#   2. conary update A --resolve
#   3. conary update A B       (after a clean root)
# Steps 2 and 3 are reported, not asserted.  Full output goes to
# $BOOT/logs/dep-proof.log and is repeated on stdout.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"

[ $# -eq 1 ] || { echo "usage: $0 WORKDIR" >&2; exit 2; }
WORK=$(cd "$1" && pwd)
ROOT=$BOOT/depproof-root

repo_init
trap repo_stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
repo_start

read -r A B < <(python3 "$HERE/depproof.py" pick "$WORK/rpms")
echo "dep-proof: A=$A requires B=$B"
LOG=$BOOT/logs/dep-proof.log
: > "$LOG"

fresh_root() { rm -rf "$ROOT"; mkdir -p "$ROOT"; }

# run LABEL CMD...: run, print the command and output, record the status
run() {
    local label=$1 rc=0
    shift
    echo "--- $label: $*" | tee -a "$LOG"
    "$@" > "$BOOT/logs/dep-proof.step" 2>&1 || rc=$?
    tee -a "$LOG" < "$BOOT/logs/dep-proof.step"
    echo "--- exit status $rc" | tee -a "$LOG"
    return "$rc"
}

fresh_root
rc=0
run "1 update without the dependency" \
    repo_conary update "$A" --root "$ROOT" || rc=$?
if [ "$rc" -eq 0 ]; then
    echo "dep-proof: FAIL, update of $A succeeded without $B" >&2
    exit 1
fi
if ! grep -q "$B" "$BOOT/logs/dep-proof.step"; then
    echo "dep-proof: FAIL, the failure does not name $B" >&2
    exit 1
fi
echo "dep-proof: PASS, the update failed and names $B"

fresh_root
run "2 update with --resolve" \
    repo_conary update "$A" --resolve --root "$ROOT" || true
fresh_root
run "3 update both" \
    repo_conary update "$A" "$B" --root "$ROOT" || true
rm -rf "$ROOT"
