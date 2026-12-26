#!/bin/bash
# Check the stage-1 gcc in a root that holds no Fedora toolchain: install gcc
# from repo.warrenlinux.org@warren:1-stage1 into an empty root with conary update, refuse
# the root if a toolchain capsule is in it, then compile and run a C and a C++
# program in it.
#
# Usage (as root: file ownership, chroot; CAP_SYS_ADMIN is not needed):
#   devenv/run --root env REPO_MODE=hosted bash /distro/check-stage1-chroot.sh [CHANGESET] [--force]
#
# CHANGESET, when given, is installed instead of gcc from the label: the
# changeset of a dry run (build-source.sh, KEEP_DRY_CHANGESET), so that the
# packaged gcc can be checked before it is committed.
#
# The install label path is repo.warrenlinux.org@warren:1-stage1 then
# localhost@bootstrap:fc45: no tools and no fc45-devel, so no capsule compiler
# can be picked.  fc45 capsules that are not toolchain (filesystem and what it
# needs) are allowed; the deny set is that of docs/build-roots.md
# (source_state.py refuse-toolchain-capsules), checked before anything runs in
# the root.  The repository is only read: this script commits nothing.
#
# ROOT is /build/stage1-chroot (the ROOT environment variable overrides it).
# It must be absent or empty; --force removes and recreates it
# (lib/root_guard.sh).  It is left in place.  The repository password is read
# by lib/repo.sh from its file into a 0600 rc file in a scratch directory
# outside ROOT, which is removed at exit.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

[ "${REPO_MODE:-}" = hosted ] || { echo "check-stage1-chroot: REPO_MODE must be hosted" >&2; exit 2; }
force=0
changeset=
for a in "$@"; do
    case $a in
    --force) force=1 ;;
    -*) echo "usage: $0 [CHANGESET] [--force]" >&2; exit 2 ;;
    *)
        [ -z "$changeset" ] && [ -f "$a" ] || { echo "check-stage1-chroot: no changeset file $a" >&2; exit 2; }
        changeset=$a ;;
    esac
done
[ "$(id -u)" -eq 0 ] || { echo "check-stage1-chroot: run as root (devenv/run --root)" >&2; exit 2; }
ROOT=${ROOT:-/build/stage1-chroot}
# shellcheck source=repository.conf
. "$HERE/repository.conf"
STAGE1=$WARREN_HOST@warren:1-stage1
FC45=$CAPSULE_HOST@bootstrap:fc45

# a scratch state directory of its own, removed at exit: never the caller's
# BOOT, which holds another run's state
BOOT=$(mktemp -d /tmp/stage1-chroot.XXXXXX)
REPO_LABEL=$STAGE1
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"
# shellcheck source=lib/root_guard.sh
. "$HERE/lib/root_guard.sh"
trap 'rm -rf -- "$BOOT"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

root_prepare "$ROOT" "$force"
repo_init
repo_probe
echo "installLabelPath $STAGE1 $FC45" >> "$BOOT/conaryrc"

what=${changeset:-gcc=$STAGE1}
echo "check-stage1-chroot: install label path $STAGE1 $FC45, root $ROOT"
echo "check-stage1-chroot: conary update $what filesystem"
rc=0
repo_conary update "$what" filesystem --resolve --root "$ROOT" > "$BOOT/update.log" 2>&1 || rc=$?
cat "$BOOT/update.log"
# gcc does not require glibc:runtime, which has /sbin/ldconfig: conary logs
# one error line for each job that adds libraries and exits 1 after applying
# them all.  Nothing needs ld.so.cache here (the libraries are in /usr/lib64),
# so that line, and only that line, is accepted
if [ "$rc" -ne 0 ]; then
    errors=$(grep -i -E '^(error|Traceback)' "$BOOT/update.log" | sort -u) || true
    [ "$errors" = "error: /sbin/ldconfig is not available" ] ||
        { echo "check-stage1-chroot: FAILED: conary update exit $rc" >&2; exit 1; }
    echo "check-stage1-chroot: accepted: conary update exit $rc for the absent ldconfig only"
fi

repo_conary query --full-versions --root "$ROOT" > "$BOOT/troves.txt"
echo "check-stage1-chroot: the troves of the root:"
sed 's/^/check-stage1-chroot: trove: /' "$BOOT/troves.txt"
python3 "$HERE/source_state.py" refuse-toolchain-capsules "$BOOT/troves.txt" ||
    { echo "check-stage1-chroot: FAILED: the root is not free of the Fedora toolchain" >&2; exit 1; }
if [ -z "$changeset" ]; then
    grep -q "^gcc=/\{0,1\}$STAGE1/" "$BOOT/troves.txt" ||
        { echo "check-stage1-chroot: FAILED: gcc is not from $STAGE1" >&2; exit 1; }
fi

mkdir -p "$ROOT/root"
cp "$HERE/recipes/gcc/hello.c" "$HERE/recipes/gcc/hello.cc" "$ROOT/root/"
# in_root CMD...: in the root, with no library or compiler path of the caller
chroot_cmd=$(command -v chroot)
in_root() {
    env -u LD_LIBRARY_PATH -u LIBRARY_PATH -u GCC_EXEC_PREFIX -u COMPILER_PATH \
        -u CPATH -u C_INCLUDE_PATH -u CPLUS_INCLUDE_PATH \
        PATH=/usr/bin "$chroot_cmd" "$ROOT" "$@"
}

# build OUT COMPILER SOURCE [FLAG...]: compile in the root, print the
# libraries the loader resolves, run, and check the output
build() {
    local out=$1 compiler=$2 source=$3 want got
    shift 3
    echo "check-stage1-chroot: $compiler${*:+ $*} -o $out $source"
    in_root "$compiler" "$@" -o "/root/$out" "/root/$source"
    case " $* " in
    *" -static "*) ;;
    *) in_root /usr/lib/ld-linux-aarch64.so.1 --list "/root/$out" ;;
    esac
    got=$(in_root "/root/$out")
    echo "$got"
    case $source in
    *.cc) want='caught thrown 1 2 3' ;;
    *) want='hello from stage-1 gcc ' ;;
    esac
    grep -q "^$want" <<< "$got" ||
        { echo "check-stage1-chroot: FAILED: $out did not print '$want'" >&2; exit 1; }
}
build hello-c /usr/bin/gcc hello.c
build hello-cc /usr/bin/g++ hello.cc
# the static libraries survived stripping
build hello-cc-static-libs /usr/bin/g++ hello.cc -static-libstdc++ -static-libgcc
build hello-c-static /usr/bin/gcc hello.c -static
echo "check-stage1-chroot: all checks passed"
