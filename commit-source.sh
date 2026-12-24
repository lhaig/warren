#!/bin/bash
# The repository side of build-source.sh: what the label holds, and the commit
# of a recipe as the :source of the package.  Runs as the owner of the state
# directory (Conary refuses to cook as root; build-source.sh uses setpriv).
#
#   commit-source.sh recipe-state NAME   -> unchanged | commit
#   commit-source.sh dir-state NAME      -> unchanged | commit, comparing every
#                                        file of recipes/NAME (recipe-state
#                                        compares the recipe only)
#   commit-source.sh commit NAME         commit recipes/NAME/NAME.recipe, and the
#                                        other files of recipes/NAME (the sources
#                                        it adds), as the next count of
#                                        NAME:source (a package that is a capsule
#                                        so far has its rpm and capsule recipe
#                                        removed)
#   commit-source.sh decision NAME       -> build|skip TAB reason
#   commit-source.sh rq ARGS...          conary rq ARGS...
#   commit-source.sh showcs FILE ARGS... conary showcs FILE ARGS...
#   commit-source.sh capsule-files NAME  the capsule files (rpm names) of NAME on
#                                        REPO_LABEL, none for a source build
#
# Environment: BOOT (a scratch directory in the container's /tmp), REPO_MODE=
# hosted, REPO_URL, REPO_CA, REPO_PWFILE, REPO_LABEL (default
# localhost@bootstrap:fc45).
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[ "${REPO_MODE:-}" = hosted ] || { echo "commit-source: REPO_MODE must be hosted" >&2; exit 2; }
# shellcheck source=lib/repo.sh
. "$HERE/lib/repo.sh"

cmd=${1:-}
[ $# -eq 0 ] || shift
name=${1:-}
case $cmd in
recipe-state | dir-state | commit | decision | capsule-files)
    [[ $name =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]] || { echo "usage: $0 $cmd NAME" >&2; exit 2; }
    ;;
rq | showcs) ;;
*) echo "usage: $0 recipe-state|dir-state|commit|decision|capsule-files NAME | rq ARGS... | showcs FILE ARGS..." >&2; exit 2 ;;
esac
RECIPE=$HERE/recipes/${name:-none}/${name:-none}.recipe
case $cmd in
rq | showcs) ;;
*) [ -f "$RECIPE" ] || { echo "commit-source: no $RECIPE" >&2; exit 2; } ;;
esac

repo_init
repo_probe
dir=$BOOT/checkouts/$name-source
mkdir -p "$BOOT/logs"

# extras: the files of recipes/NAME other than the recipe, one per line: the
# sources the recipe adds (patches, check scripts, lists).  All are text, and
# are added with --text: cvc cannot tell an assembler source (hello.s) from a
# binary and refuses to add it without.
extras() {
    local f
    for f in "$HERE/recipes/$name"/*; do
        [ -f "$f" ] && [ "$(basename "$f")" != "$name.recipe" ] && basename "$f"
    done
    return 0
}

# have_source: the :source trove is on the label
have_source() {
    repo_conary rq "$name:source" --install-label "$REPO_LABEL" > "$BOOT/rq-source.txt" 2>/dev/null &&
        [ -s "$BOOT/rq-source.txt" ]
}
checkout() {
    rm -rf "$dir"
    (cd "$BOOT/checkouts" && repo_cvc checkout --dir "$dir" "$name=$REPO_LABEL") >&2
}

case $cmd in
recipe-state | dir-state)
    if ! have_source; then echo commit; exit 0; fi
    checkout || exit 1
    if [ "$cmd" = dir-state ]; then
        python3 "$HERE/source_state.py" dir-decision "$HERE/recipes/$name" "$dir"
    else
        python3 "$HERE/source_state.py" recipe-decision "$RECIPE" "$dir/$name.recipe"
    fi
    rm -rf "$dir"
    ;;
commit)
    version=$(python3 "$HERE/source_state.py" recipe-version "$RECIPE")
    if have_source; then
        checkout || exit 1
        # the capsule's files go: the rpm and anything else that is not the
        # recipe (CONARY is conary's state file, not a source file)
        keep=$(extras)
        for f in "$dir"/*; do
            [ -e "$f" ] || continue
            case $(basename "$f") in
            CONARY | "$name.recipe") continue ;;
            esac
            ! grep -qxF "$(basename "$f")" <<< "$keep" || continue
            (cd "$dir" && repo_cvc remove "$(basename "$f")") >&2 || exit 1
        done
        cp "$RECIPE" "$dir/$name.recipe"
        for e in $keep; do
            new=
            [ -e "$dir/$e" ] || new=1
            cp "$HERE/recipes/$name/$e" "$dir/$e"
            [ -z "$new" ] || (cd "$dir" && repo_cvc add --text "$e") >&2 || exit 1
        done
        (cd "$dir" && repo_cvc commit -m "$name $version: build from source") >&2 || exit 1
    else
        rm -rf "$dir"
        mkdir -p "$dir"
        cp "$RECIPE" "$dir/"
        (cd "$dir" && repo_cvc newpkg --dir . "$name") >&2 || exit 1
        for e in $(extras); do
            cp "$HERE/recipes/$name/$e" "$dir/$e"
            (cd "$dir" && repo_cvc add --text "$e") >&2 || exit 1
        done
        (cd "$dir" && repo_cvc commit -m "$name $version: build from source") >&2 || exit 1
    fi
    rm -rf "$dir"
    ;;
decision)
    repo_conary rq "$name:source" --all-versions --install-label "$REPO_LABEL" > "$BOOT/rq-src.txt"
    repo_conary rq "$name" --troves --all-versions --install-label "$REPO_LABEL" > "$BOOT/rq-bin.txt" || true
    python3 "$HERE/source_state.py" build-decision "$name" "$BOOT/rq-src.txt" "$BOOT/rq-bin.txt"
    ;;
rq)
    repo_conary rq "$@"
    ;;
showcs)
    repo_conary showcs "$@"
    ;;
capsule-files)
    repo_conary changeset "$name=$REPO_LABEL" "$BOOT/label.ccs" >&2
    repo_conary showcs "$BOOT/label.ccs" --capsules --ls
    rm -f "$BOOT/label.ccs"
    ;;
esac
