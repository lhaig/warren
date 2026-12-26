#!/bin/bash
# Commit conary and conary-policy to the Warren tools label, repo.warrenlinux.org@warren:tools,
# which the rMake chroot of the source stage cooks against (build-source.sh).
#
# Usage (in the container, not as root: Conary does not cook as root):
#   devenv/run env REPO_MODE=hosted bash /distro/commit-tools.sh /distro/work
#
# REPO_MODE=local (the default) prints a skip: the source stage builds nothing
# there.  Hosted mode:
#   1. conary: commit-conary.sh with the label pinned to repo.warrenlinux.org@warren:tools
#      (its trees go to WORKDIR/tools/conary)
#   2. conary-policy: <Makefile VERSION>_git<12 hex digits of HEAD> of the
#      checkout at $POLICY_SRC, a git archive of its policy/ directory, the recipe
#      recipes/conary-policy/conary-policy.recipe; committed as conary-policy:source
#      and cooked.  Already on the label: skip, nothing is committed.
# The label is set here and never taken from the environment: nothing else on
# the repository is written.  State and logs are in $BOOT/tools (not $BOOT), so
# the conary stage's logs, checkouts and conaryrc are left alone.
# Log: $BOOT/tools/logs/conary-policy.log.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_MODE=${REPO_MODE:-local}
if [ "$(python3 "$HERE/source_state.py" mode "$REPO_MODE")" = skip ]; then
    echo "commit-tools: skip, --repo local builds no source packages; nothing is committed to the tools label"
    exit 0
fi
[ $# -eq 1 ] || { echo "usage: $0 WORKDIR" >&2; exit 2; }
[ -d "$1" ] || { echo "no directory $1" >&2; exit 2; }
WORK=$(cd "$1" && pwd)

# REPO_HOST is derived from the label when lib/repo.sh is sourced
# shellcheck source=repository.conf
. "$HERE/repository.conf"
export REPO_LABEL=$WARREN_HOST@warren:tools
export BOOT=${BOOT:-/build/bootstrap}/tools
mkdir -p "$BOOT" "$WORK/tools"
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"

echo "commit-tools: label $REPO_LABEL"
bash "$HERE/commit-conary.sh" "$WORK/tools" || exit 1

# the conary-policy checkout ($POLICY of lib/repo.sh is its policy/ directory)
POLICY_SRC=${POLICY_SRC:-/policy}
STATE=$HERE/conary_state.py
TEMPLATE=$HERE/recipes/conary-policy/conary-policy.recipe
OUT=$WORK/tools/conary-policy
LOG=$BOOT/logs/conary-policy.log

commit=$(git -C "$POLICY_SRC" rev-parse --short=12 HEAD)
makever=$(sed -n 's/^VERSION=//p' "$POLICY_SRC/Makefile")
[ -n "$makever" ] || { echo "commit-tools: no VERSION= line in $POLICY_SRC/Makefile" >&2; exit 1; }
version=${makever}_git$commit
echo "commit-tools: conary-policy $version (commit $commit of $POLICY_SRC)"
if [ -n "$(git -C "$POLICY_SRC" status --porcelain --untracked-files=no)" ]; then
    echo "commit-tools: WARNING: $POLICY_SRC has uncommitted changes; they are NOT in the tarball" >&2
fi

repo_init
trap repo_stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
repo_start

RQ=$BOOT/rq-policy.txt
repo_conary rq --labels > "$RQ"
action=$(python3 "$STATE" plan "$version" "$REPO_LABEL" conary-policy < "$RQ")
if [ "$action" = skip ]; then
    echo "commit-tools: skip, conary-policy=$version is already on $REPO_LABEL"
    exit 0
fi
echo "commit-tools: conary-policy $action"

tarball=conary-policy-$version.tar.gz
dir=$BOOT/checkouts/conary-policy

# every step is chained with && / || return: the caller runs it in an `if`
do_policy() {
    local f
    mkdir -p "$OUT" || return 1
    git -C "$POLICY_SRC" archive --format=tar --prefix="conary-policy-$version/" HEAD policy |
        gzip -n > "$OUT/$tarball.part" &&
        mv "$OUT/$tarball.part" "$OUT/$tarball" || return 1
    python3 "$STATE" render "$TEMPLATE" "$version" > "$OUT/conary-policy.recipe.part" &&
        mv "$OUT/conary-policy.recipe.part" "$OUT/conary-policy.recipe" || return 1
    rm -rf "$dir"
    case $action in
    full)
        mkdir -p "$dir" || return 1
        cp "$OUT/conary-policy.recipe" "$OUT/$tarball" "$dir"/ || return 1
        (cd "$dir" && repo_cvc newpkg --dir . conary-policy &&
            repo_cvc add "$tarball" &&
            repo_cvc commit -m "conary-policy $version") || return 1
        ;;
    resync)
        (cd "$BOOT/checkouts" && repo_cvc checkout --dir "$dir" conary-policy) ||
            return 1
        (cd "$dir" && for f in *; do
            case $f in
            CONARY|*.recipe) ;;
            *) repo_cvc remove "$f" || exit 1 ;;
            esac
        done) || return 1
        cp "$OUT/conary-policy.recipe" "$OUT/$tarball" "$dir"/ || return 1
        (cd "$dir" && repo_cvc add "$tarball" &&
            repo_cvc commit -m "conary-policy $version") || return 1
        ;;
    esac
    (cd "$BOOT/tmp" && repo_cvc cook conary-policy) || return 1
    rm -rf "$dir"
}

if ! do_policy > "$LOG" 2>&1; then
    echo "FAILED conary-policy, log $LOG" >&2
    exit 1
fi
echo "commit-tools: cooked conary-policy=$version, log $LOG"
