#!/bin/bash
# Install group-bootstrap into an empty root and check the result (US-006).
#
# Usage (as root: file ownership, chroot for scriptlets, device nodes):
#   devenv/run --root bash /distro/install-root.sh /distro/work [--force]
#
# Needs the repository filled by commit-capsules.sh, commit-conary.sh and
# commit-group.sh.  ROOT is /build/root (the ROOT environment variable
# overrides it, for the tests).  It must be absent or empty; --force removes
# and recreates it (lib/root_guard.sh; nothing else is ever removed).
#
# Runs `conary update group-bootstrap=LABEL --root ROOT` with dependency
# checking on (no --no-deps, no --resolve), then the checks of root_checks.py:
#   1. conary query --root lists manifest lines + 2 troves
#   2. rpm --root -qa NEVRAs equal the manifest's
#   3. conary verify --all --root: no difference except rpm %ghost files and
#      the accepted ones (root_checks.py ACCEPTED, each with its reason)
#   4. /etc/passwd and /etc/group hold root, sshd and the systemd-* users
#   5. chroot conary --version prints the version, chroot conary query lists
#      manifest lines + 2 troves
# Every check is run and printed; the exit status is 1 if any failed.
# On success it writes the marker $ROOT.ok (removed first thing on every run);
# make-image.sh needs it.
# Log: $BOOT/logs/install-root.log (the install), install-root-checks.log.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"
# shellcheck source=lib/root_guard.sh
. "$HERE/lib/root_guard.sh"

force=0
args=()
for a in "$@"; do
    case $a in
    --force) force=1 ;;
    *) args+=("$a") ;;
    esac
done
[ ${#args[@]} -eq 1 ] || { echo "usage: $0 WORKDIR [--force]" >&2; exit 2; }
[ -d "${args[0]}" ] || { echo "no directory ${args[0]}" >&2; exit 2; }
WORK=$(cd "${args[0]}" && pwd)
MANIFEST=$WORK/manifest.tsv
[ -f "$MANIFEST" ] || { echo "no manifest $MANIFEST" >&2; exit 2; }
[ "$(id -u)" -eq 0 ] || { echo "install-root: run as root (devenv/run --root)" >&2; exit 2; }
ROOT=${ROOT:-/build/root}
CHECKS=$HERE/root_checks.py
LOG=$BOOT/logs/install-root.log
CLOG=$BOOT/logs/install-root-checks.log
GROUP=group-bootstrap

# a failed or interrupted install must not leave a root that looks complete
root_ok_clear "$ROOT"
root_prepare "$ROOT" "$force"

repo_init
trap repo_stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
repo_start

echo "install-root: $GROUP=$REPO_LABEL into $ROOT"
start=$SECONDS
rc=0
repo_conary update "$GROUP=$REPO_LABEL" --root "$ROOT" > "$LOG" 2>&1 || rc=$?
elapsed=$((SECONDS - start))
if [ "$rc" -ne 0 ]; then
    tail -40 "$LOG" >&2
    echo "install-root: FAILED (exit $rc after ${elapsed}s), log $LOG" >&2
    exit 1
fi
echo "install-root: installed in ${elapsed}s, log $LOG"
du -sxh "$ROOT" | sed 's/^/install-root: root size: /'

: > "$CLOG"
failed=0
# check LABEL CMD...: run, print the output, count a failure
check() {
    local label=$1 crc=0
    shift
    echo "--- $label" | tee -a "$CLOG"
    "$@" > "$BOOT/logs/check.step" 2>&1 || crc=$?
    tee -a "$CLOG" < "$BOOT/logs/check.step"
    if [ "$crc" -ne 0 ]; then
        echo "CHECK FAILED: $label (exit $crc)" | tee -a "$CLOG"
        failed=$((failed + 1))
    else
        echo "check ok: $label" | tee -a "$CLOG"
    fi
}

# the commands that produce a check's input are run first so that their own
# failure fails the check instead of being hidden in a pipe
c1() {
    repo_conary query --root "$ROOT" > "$BOOT/logs/ir-query.txt" &&
        python3 "$CHECKS" count "$MANIFEST" 2 < "$BOOT/logs/ir-query.txt"
}
c2() {
    rpm --root "$ROOT" -qa --qf '%{NAME}\t%{EPOCHNUM}\t%{VERSION}\t%{RELEASE}\t%{ARCH}\n' \
        > "$BOOT/logs/ir-rpmqa.txt" &&
        python3 "$CHECKS" nevra-diff "$MANIFEST" < "$BOOT/logs/ir-rpmqa.txt"
}
c3() {
    local vrc=0
    # stdout is the list of differences; the warnings go to stderr
    repo_conary verify --all --root "$ROOT" > "$BOOT/logs/ir-verify.txt" \
        2> "$BOOT/logs/ir-verify.err" || vrc=$?
    echo "conary verify exit status $vrc; output $BOOT/logs/ir-verify.txt, $BOOT/logs/ir-verify.err"
    if [ "$vrc" -ne 0 ]; then return 1; fi
    # the rpm %ghost files: rpm owns them but does not install their content
    rpm --root "$ROOT" -qa --qf '[%{FILEFLAGS:fflags}\t%{FILENAMES}\n]' \
        > "$BOOT/logs/ir-ghosts.txt" &&
        python3 "$CHECKS" verify-classify "$BOOT/logs/ir-ghosts.txt" \
            < "$BOOT/logs/ir-verify.txt"
}
c4() { python3 "$CHECKS" passwd-check "$ROOT"; }
c5() {
    chroot "$ROOT" conary --version > "$BOOT/logs/ir-version.txt" 2>&1 &&
        python3 "$CHECKS" version 2.5.9 < "$BOOT/logs/ir-version.txt" &&
        chroot "$ROOT" conary query > "$BOOT/logs/ir-chroot-query.txt" 2>&1 &&
        python3 "$CHECKS" count "$MANIFEST" 2 < "$BOOT/logs/ir-chroot-query.txt"
}
check "1 conary query --root lists manifest + 2 troves" c1
check "2 rpm -qa NEVRAs equal the manifest" c2
check "3 conary verify --all: only accepted differences" c3
check "4 /etc/passwd and /etc/group" c4
check "5 chroot conary --version and query" c5
rm -f "$BOOT/logs/check.step"

if [ "$failed" -ne 0 ]; then
    echo "install-root: $failed check(s) FAILED, log $CLOG" >&2
    exit 1
fi
root_ok_set "$ROOT"
echo "install-root: all checks passed (install ${elapsed}s)"
