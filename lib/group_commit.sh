# shellcheck shell=bash
# Put a generated group recipe on the build label and cook the group, for
# commit-group.sh and commit-test-group.sh.  Source it after lib/repo.sh; it
# defines a function and does nothing else.

# group_commit_cook GROUP RECIPE VERSION ACTION: ACTION is the plan: full (new
# source), resync (new commit of the source) or cook (the source is there).
# Every step is chained with && / || return: the caller runs it in an `if`.
group_commit_cook() {
    local group=$1 recipe=$2 version=$3 action=$4 dir=$BOOT/checkouts/$1
    rm -rf "${dir:?}"
    case $action in
    full)
        mkdir -p "$dir" || return 1
        # a copy: /build is another filesystem, a hard link cannot work;
        # newpkg adds a recipe that is already in the directory
        cp "$recipe" "$dir"/ || return 1
        (cd "$dir" && repo_cvc newpkg --dir . "$group" &&
            repo_cvc commit -m "$group $version") || return 1
        ;;
    resync)
        (cd "$BOOT/checkouts" && repo_cvc checkout --dir "$dir" "$group") ||
            return 1
        cp "$recipe" "$dir"/ || return 1
        (cd "$dir" && repo_cvc commit -m "$group $version") || return 1
        ;;
    esac
    (cd "$BOOT/tmp" && repo_cvc cook "$group") || return 1
    rm -rf "${dir:?}"
}
