#!/bin/bash
# Generate, commit and cook group-warren-test on repo.warrenlinux.org@warren:1-test:
# group-bootstrap plus the packages of services.txt, each pinned to its full
# latest version.
#
# Usage (in the container):  commit-test-group.sh WORKDIR
#   devenv/run env DRY_RUN=1 bash /distro/commit-test-group.sh /distro/work
#   devenv/run bash /distro/commit-test-group.sh /distro/work
#
# DRY_RUN=1 cooks the recipe FILE into $DRY_DIR/group-warren-test.ccs and
# commits nothing.  Both runs write WORKDIR/group-warren-test/: the recipe and
# extras.txt, the troves a root of this group holds beyond group-bootstrap's
# (install-root.sh ROOT_EXTRAS, boot-vm.sh BOOT_EXTRAS).  The group version is
# a content digest (service_group.py): the same members print "skip".  After
# the cook the members must be exactly the pinned ones.
#
# Environment (defaults in parentheses): BOOT (/build/warren-test/bootstrap),
# REPO_MODE (hosted), DRY_DIR (/build/warren-test/dry).  The label is always
# 1-test: the group holds test packages.  Log: $BOOT/logs/test-group.log.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
: "${BOOT:=/build/warren-test/bootstrap}"
: "${REPO_MODE:=hosted}"
: "${DRY_DIR:=/build/warren-test/dry}"
# shellcheck source=repository.conf
. "$HERE/repository.conf"
REPO_LABEL=$WARREN_HOST@warren:1-test
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"
# shellcheck source=lib/group_commit.sh
. "$HERE/lib/group_commit.sh"

[ $# -eq 1 ] || { echo "usage: $0 WORKDIR" >&2; exit 2; }
[ -d "$1" ] || { echo "no directory $1" >&2; exit 2; }
# anything but these is refused: a mistyped dry run must not commit
case ${DRY_RUN:-0} in
0 | 1) ;;
*) echo "commit-test-group: DRY_RUN must be 0 or 1, not '$DRY_RUN'" >&2; exit 2 ;;
esac
WORK=$(cd "$1" && pwd)
STATE=$HERE/service_group.py
SERVICES=$HERE/services.txt
GROUP=group-warren-test
OUT=$WORK/$GROUP
LOG=$BOOT/logs/test-group.log

repo_init
trap repo_stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
repo_start

members=$(python3 "$STATE" members "$SERVICES")
while read -r name label; do
    # without --all-versions: the latest by Conary's order, not by name
    repo_conary rq "$name=$label" --full-versions < /dev/null > "$BOOT/rq-$name.txt" || {
        echo "commit-test-group: no $name on $label" >&2
        exit 1
    }
done <<< "$members"
version=$(python3 "$STATE" version "$SERVICES" "$BOOT")
mkdir -p "$OUT"
for kind in render extras; do
    case $kind in render) file=$OUT/$GROUP.recipe ;; extras) file=$OUT/extras.txt ;; esac
    python3 "$STATE" "$kind" "$SERVICES" "$BOOT" > "$file.part"
    mv "$file.part" "$file"
done
echo "commit-test-group: $GROUP $version"
cat "$OUT/extras.txt"

# the dry run ends here: nothing below it is reached
if [ "${DRY_RUN:-0}" = 1 ]; then
    scratch=$BOOT/tmp/dry-$GROUP
    rm -rf "${scratch:?}"
    mkdir -p "$scratch" "$DRY_DIR"
    rm -f "${DRY_DIR:?}/$GROUP.ccs"
    cp "$OUT/$GROUP.recipe" "$scratch"/
    # a recipe FILE: cvc writes a changeset and commits nothing
    if ! (cd "$scratch" && repo_cvc cook "./$GROUP.recipe") > "$LOG" 2>&1; then
        tail -40 "$LOG" >&2
        echo "FAILED $GROUP (dry run), log $LOG" >&2
        exit 1
    fi
    mv "$scratch/$GROUP-$version.ccs" "$DRY_DIR/$GROUP.ccs"
    rm -rf "${scratch:?}"
    echo "commit-test-group: dry run, nothing committed: $DRY_DIR/$GROUP.ccs"
    exit 0
fi

verify_group() {
    repo_conary rq "$GROUP=$REPO_LABEL" --troves --full-versions \
        > "$BOOT/rq-$GROUP-troves.txt" &&
        python3 "$STATE" verify "$SERVICES" "$BOOT" < "$BOOT/rq-$GROUP-troves.txt"
}

RQ=$BOOT/rq-test-group.txt
repo_conary rq --labels > "$RQ"
action=$(python3 "$STATE" plan "$version" < "$RQ")
if [ "$action" = skip ]; then
    echo "commit-test-group: skip, $GROUP=$version is already on $REPO_LABEL"
    verify_group || { echo "FAILED $GROUP: members do not match the pins" >&2; exit 1; }
    exit 0
fi
echo "commit-test-group: $action"
if ! group_commit_cook "$GROUP" "$OUT/$GROUP.recipe" "$version" "$action" > "$LOG" 2>&1; then
    echo "FAILED $GROUP, log $LOG" >&2
    exit 1
fi
echo "commit-test-group: cooked $GROUP=$version, log $LOG"
verify_group || { echo "FAILED $GROUP: members do not match the pins" >&2; exit 1; }
