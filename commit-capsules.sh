#!/bin/bash
# Commit and cook every capsule recipe of WORKDIR into the bootstrap repository.
#
# Usage (in the container):  commit-capsules.sh WORKDIR
#   devenv/run bash /distro/commit-capsules.sh /distro/work
#
# WORKDIR holds manifest.tsv and recipes/<name>/ (make-capsules.py).  The
# repository, its config and the per-package logs are under $BOOT
# (default /build/bootstrap, see lib/repo.sh and docs/build-notes.md).  Per capsule, in
# manifest order: skip it if the binary trove name=version is already on the
# label and its source holds the manifest's rpm (a Fedora release-only bump
# makes it stale: resync); cook only if its :source is already committed; otherwise check it
# out in a scratch directory under $BOOT/checkouts, add the recipe and the
# rpm, commit, cook.  Stops at the first failure with
# "FAILED <name>, log <path>" and a non-zero exit; a rerun resumes.  The
# server is stopped on exit, INT and TERM.  At the end the label must hold one
# capsule trove per manifest line.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"

[ $# -eq 1 ] || { echo "usage: $0 WORKDIR" >&2; exit 2; }
WORK=$(cd "$1" && pwd)
MANIFEST=$WORK/manifest.tsv
[ -r "$MANIFEST" ] || { echo "no $MANIFEST" >&2; exit 2; }

STATE=$HERE/capsule_state.py
LOGS=$BOOT/logs
START=$(date +%s)

repo_init
trap repo_stop EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
repo_start

# one batch query for the whole run, not one round trip per capsule
RQ=$BOOT/rq.txt
repo_conary rq --labels > "$RQ"
# and one for the rpm files of the latest sources: the Conary version has no
# Fedora release, so a release-only bump is seen by the file name only
FILES=$BOOT/rq-files.txt
repo_conary rq --ls > "$FILES"
# and the rpm epochs (neither the Conary version nor the file names carry them)
EPOCHS=$BOOT/rq-epochs.txt
read_epochs() {
    HOME=$BOOT/home PYTHONPATH=$SRC python3 "$HERE/capsule_epochs.py" "$REPO_LABEL" --rq "$RQ" > "$EPOCHS" ||
        { echo "commit-capsules: cannot read the capsule epochs of $REPO_LABEL" >&2; exit 1; }
}
read_epochs
PLAN=$BOOT/plan.tsv
python3 "$STATE" plan "$MANIFEST" "$REPO_LABEL" --files "$FILES" --epochs "$EPOCHS" \
    --source-built "$HERE/source-built.txt" < "$RQ" > "$PLAN"
# hold: a source-built name whose manifest version moved on; never overwrite the
# source recipe with a capsule
held=$(awk -F'\t' '$3 == "hold" { print $1 "=" $2 }' "$PLAN")
if [ -n "$held" ]; then
    while read -r h; do
        echo "commit-capsules: ${h%%=*} is built from source and the manifest wants ${h#*=}: update recipes/${h%%=*} (version and sha256), then run the source stage" >&2
    done <<< "$held"
    exit 1
fi
total=$(wc -l < "$PLAN")
echo "commit-capsules: $total capsules, label $REPO_LABEL, repository $BOOT/repo"

fail() {
    echo "FAILED $1, log $2" >&2
    exit 1
}

# resync NAME: replace the files of an existing :source with the ones in WORK
resync() {
    local name=$1 dir=$2 f
    repo_cvc checkout --dir "$dir" "$name" || return 1
    # cvc remove works on names inside the checkout
    (cd "$dir" && for f in *; do
        case $f in
        CONARY|*.recipe) ;;
        *) repo_cvc remove "$f" || exit 1 ;;
        esac
    done) || return 1
}

add_rpms() {
    local f
    for f in *.rpm; do repo_cvc add "$f" || return 1; done
}

# do_one NAME ACTION: every step is chained with && / || return, because the
# caller runs it in an `if`, where set -e does not apply
do_one() {
    local name=$1 action=$2 dir=$BOOT/checkouts/$1 src
    src=$WORK/recipes/$name
    rm -rf "$dir"
    case $action in
    full)
        mkdir -p "$dir" || return 1
        # a copy: /build is another filesystem, a hard link cannot work
        cp "$src"/*.recipe "$src"/*.rpm "$dir"/ || return 1
        (cd "$dir" && repo_cvc newpkg --dir . "$name" &&
            add_rpms &&
            repo_cvc commit -m "capsule $name") || return 1
        ;;
    resync)
        (cd "$BOOT/checkouts" && resync "$name" "$dir") || return 1
        cp "$src"/*.recipe "$src"/*.rpm "$dir"/ || return 1
        (cd "$dir" && add_rpms &&
            repo_cvc commit -m "capsule $name") || return 1
        ;;
    esac
    # cvc cook NAME cooks the committed source onto the build label
    (cd "$BOOT/tmp" && repo_cvc cook "$name") || return 1
    rm -rf "$dir"
}

done_n=0
skipped=0
while IFS=$'\t' read -r name version action; do
    if [ "$action" = skip ]; then
        skipped=$((skipped + 1))
        continue
    fi
    log=$LOGS/$name.log
    t0=$(date +%s)
    echo "[$((skipped + done_n + 1))/$total] $name=$version ($action)"
    if ! do_one "$name" "$action" > "$log" 2>&1; then
        fail "$name" "$log"
    fi
    done_n=$((done_n + 1))
    printf '%s\t%s\n' "$name" "$(($(date +%s) - t0))" >> "$LOGS/timings.tsv"
done < "$PLAN"

echo "commit-capsules: $done_n cooked, $skipped skipped"

repo_conary rq --labels > "$RQ"
read_epochs
python3 "$STATE" verify "$MANIFEST" "$REPO_LABEL" --epochs "$EPOCHS" < "$RQ" ||
    { echo "commit-capsules: the label does not match the manifest" >&2; exit 1; }
echo "commit-capsules: done in $(($(date +%s) - START))s"
