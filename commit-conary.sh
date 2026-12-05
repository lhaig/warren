#!/bin/bash
# Commit and cook conary itself, from a git archive of the conary checkout.
#
# Usage (in the container):  commit-conary.sh WORKDIR
#   devenv/run bash /distro/commit-conary.sh /distro/work
#
# The version is <Makefile VERSION>_git<12 hex digits of HEAD> (conary_state.py)
# of the checkout at $SRC.  Only committed files are in the tarball: a dirty
# checkout prints a warning.  Same version already cooked on the label: print
# "skip" and exit 0.  Otherwise write WORKDIR/conary/conary-<version>.tar.gz
# (deterministic: git archive | gzip -n) and the rendered recipe, commit both
# as conary:source and cook.  Log: $BOOT/logs/conary.log.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"

[ $# -eq 1 ] || { echo "usage: $0 WORKDIR" >&2; exit 2; }
[ -d "$1" ] || { echo "no directory $1" >&2; exit 2; }
WORK=$(cd "$1" && pwd)
STATE=$HERE/conary_state.py
TEMPLATE=$HERE/recipes/conary/conary.recipe
OUT=$WORK/conary
LOG=$BOOT/logs/conary.log

commit=$(git -C "$SRC" rev-parse --short=12 HEAD)
version=$(python3 "$STATE" version "$SRC/Makefile" "$commit")
echo "commit-conary: conary $version (commit $commit of $SRC)"
if [ -n "$(git -C "$SRC" status --porcelain --untracked-files=no)" ]; then
    echo "commit-conary: WARNING: $SRC has uncommitted changes; they are NOT in the tarball" >&2
fi

repo_init
trap repo_stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
repo_start

RQ=$BOOT/rq-conary.txt
repo_conary rq --labels > "$RQ"
action=$(python3 "$STATE" plan "$version" "$REPO_LABEL" < "$RQ")
if [ "$action" = skip ]; then
    echo "commit-conary: skip, conary=$version is already on $REPO_LABEL"
    exit 0
fi
echo "commit-conary: $action"

tarball=conary-$version.tar.gz
dir=$BOOT/checkouts/conary

# every step is chained with && / || return: the caller runs it in an `if`
do_one() {
    local f
    mkdir -p "$OUT" || return 1
    git -C "$SRC" archive --format=tar --prefix="conary-$version/" HEAD |
        gzip -n > "$OUT/$tarball.part" &&
        mv "$OUT/$tarball.part" "$OUT/$tarball" || return 1
    python3 "$STATE" render "$TEMPLATE" "$version" > "$OUT/conary.recipe.part" &&
        mv "$OUT/conary.recipe.part" "$OUT/conary.recipe" || return 1
    rm -rf "$dir"
    case $action in
    full)
        mkdir -p "$dir" || return 1
        # copies: /build is another filesystem, a hard link cannot work
        cp "$OUT/conary.recipe" "$OUT/$tarball" "$dir"/ || return 1
        (cd "$dir" && repo_cvc newpkg --dir . conary &&
            repo_cvc add "$tarball" &&
            repo_cvc commit -m "conary $version") || return 1
        ;;
    resync)
        (cd "$BOOT/checkouts" && repo_cvc checkout --dir "$dir" conary) ||
            return 1
        (cd "$dir" && for f in *; do
            case $f in
            CONARY|*.recipe) ;;
            *) repo_cvc remove "$f" || exit 1 ;;
            esac
        done) || return 1
        cp "$OUT/conary.recipe" "$OUT/$tarball" "$dir"/ || return 1
        (cd "$dir" && repo_cvc add "$tarball" &&
            repo_cvc commit -m "conary $version") || return 1
        ;;
    esac
    (cd "$BOOT/tmp" && repo_cvc cook conary) || return 1
    rm -rf "$dir"
}

if ! do_one > "$LOG" 2>&1; then
    echo "FAILED conary, log $LOG" >&2
    exit 1
fi
echo "commit-conary: cooked conary=$version, log $LOG"
