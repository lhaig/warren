# shellcheck shell=bash
# root_prepare ROOT FORCE: make ROOT an empty directory, or refuse.
#
# Source this file; it only defines functions.  ROOT is the only path that is
# ever removed, and only after the checks below, never a path built from other
# variables:
#   - absolute, no "." / ".." / empty components, at least two components
#   - not a symlink, and the same as its realpath
#   - an existing ROOT must be a directory; it must be empty unless FORCE=1,
#     in which case ROOT itself is removed (rm -rf -- ROOT) and recreated
root_prepare() {
    local root=$1 force=${2:-0} real
    case $root in
    /*) ;;
    *) echo "root: $root is not an absolute path" >&2; return 1 ;;
    esac
    case $root in
    */./* | */../* | */. | */.. | *//* | */)
        echo "root: $root is not a normalised path" >&2; return 1 ;;
    esac
    case ${root#/} in
    '' | */) echo "root: refusing $root" >&2; return 1 ;;
    */*) ;;
    *) echo "root: refusing $root, it is a top level directory" >&2; return 1 ;;
    esac
    if [ -L "$root" ]; then
        echo "root: $root is a symlink, refusing" >&2
        return 1
    fi
    if [ -e "$root" ]; then
        real=$(realpath -- "$root") || return 1
        if [ "$real" != "$root" ]; then
            echo "root: $root resolves to $real, refusing" >&2
            return 1
        fi
        if [ ! -d "$root" ]; then
            echo "root: $root exists and is not a directory" >&2
            return 1
        fi
        if [ -n "$(ls -A -- "$root")" ]; then
            if [ "$force" != 1 ]; then
                echo "root: $root is not empty; use --force to recreate it" >&2
                return 1
            fi
            echo "root: removing $root (--force)" >&2
            rm -rf -- "$root" || return 1
        fi
    fi
    mkdir -p -- "$root"
}
