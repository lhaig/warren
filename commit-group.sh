#!/bin/bash
# Generate, commit and cook group-bootstrap: the 220 capsules plus conary.
#
# Usage (in the container):  commit-group.sh WORKDIR
#   devenv/run bash /distro/commit-group.sh /distro/work
#
# WORKDIR holds manifest.tsv.  The recipe is generated into
# WORKDIR/group-bootstrap/group-bootstrap.recipe (group_state.py render): one
# r.add per manifest line plus conary, each pinned to its upstream version on
# the label.  conary's version is read from the label (run commit-conary.sh
# first); it is not derived from the checkout's HEAD, which can be ahead of
# the cooked conary.  The group version is a content digest (group_state.py
# version): the same content prints "skip", a changed manifest, conary or
# recipe setting recooks.  Dependency checking and path-conflict checking are
# on (see docs/build-notes.md).  After the cook the group's members must be the
# manifest names plus conary.  Log: $BOOT/logs/group.log.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"

[ $# -eq 1 ] || { echo "usage: $0 WORKDIR" >&2; exit 2; }
[ -d "$1" ] || { echo "no directory $1" >&2; exit 2; }
WORK=$(cd "$1" && pwd)
MANIFEST=$WORK/manifest.tsv
[ -f "$MANIFEST" ] || { echo "no manifest $MANIFEST" >&2; exit 2; }
STATE=$HERE/group_state.py
OUT=$WORK/group-bootstrap
LOG=$BOOT/logs/group.log
GROUP=group-bootstrap

repo_init
trap repo_stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
repo_start

RQ=$BOOT/rq-group.txt
repo_conary rq --labels > "$RQ"

# the checkout's own version, only to warn when the cooked conary differs
head_version=
if commit=$(git -C "$SRC" rev-parse --short=12 HEAD 2>/dev/null); then
    head_version=$(python3 "$HERE/conary_state.py" version "$SRC/Makefile" \
        "$commit" 2>/dev/null) || head_version=
fi
conary_version=$(python3 "$STATE" conary "$REPO_LABEL" ${head_version:+"$head_version"} < "$RQ") || {
    echo "commit-group: cannot pick conary's version from $REPO_LABEL" >&2
    exit 1
}
if [ "$conary_version" != "$head_version" ]; then
    echo "commit-group: WARNING: conary on the label is $conary_version, the checkout at $SRC is ${head_version:-unknown}; the group pins the label's" >&2
fi
version=$(python3 "$STATE" version "$MANIFEST" "$conary_version" "$REPO_LABEL")
echo "commit-group: $GROUP $version (conary $conary_version)"

# the cooked group's members against the manifest; prints the count line
verify_group() {
    repo_conary rq "$GROUP=$REPO_LABEL" --troves > "$BOOT/rq-group-troves.txt" &&
        python3 "$STATE" verify "$MANIFEST" "$conary_version" \
            < "$BOOT/rq-group-troves.txt"
}

action=$(python3 "$STATE" plan "$version" "$REPO_LABEL" < "$RQ")
if [ "$action" = skip ]; then
    echo "commit-group: skip, $GROUP=$version is already on $REPO_LABEL"
    verify_group || { echo "FAILED $GROUP: members do not match the manifest" >&2; exit 1; }
    exit 0
fi
echo "commit-group: $action"

dir=$BOOT/checkouts/$GROUP

# every step is chained with && / || return: the caller runs it in an `if`
do_one() {
    mkdir -p "$OUT" || return 1
    python3 "$STATE" render "$MANIFEST" "$conary_version" "$REPO_LABEL" \
        > "$OUT/$GROUP.recipe.part" &&
        mv "$OUT/$GROUP.recipe.part" "$OUT/$GROUP.recipe" || return 1
    rm -rf "$dir"
    case $action in
    full)
        mkdir -p "$dir" || return 1
        # a copy: /build is another filesystem, a hard link cannot work;
        # newpkg adds a recipe that is already in the directory
        cp "$OUT/$GROUP.recipe" "$dir"/ || return 1
        (cd "$dir" && repo_cvc newpkg --dir . "$GROUP" &&
            repo_cvc commit -m "$GROUP $version") || return 1
        ;;
    resync)
        (cd "$BOOT/checkouts" && repo_cvc checkout --dir "$dir" "$GROUP") ||
            return 1
        cp "$OUT/$GROUP.recipe" "$dir"/ || return 1
        (cd "$dir" && repo_cvc commit -m "$GROUP $version") || return 1
        ;;
    esac
    (cd "$BOOT/tmp" && repo_cvc cook "$GROUP") || return 1
    rm -rf "$dir"
}

if ! do_one > "$LOG" 2>&1; then
    echo "FAILED $GROUP, log $LOG" >&2
    exit 1
fi
echo "commit-group: cooked $GROUP=$version, log $LOG"
if ! verify_group; then
    echo "FAILED $GROUP: members do not match the manifest" >&2
    exit 1
fi
echo "commit-group: cook warnings (count per class, from $LOG):"
python3 "$HERE/capsule_state.py" warnings "$LOG"
