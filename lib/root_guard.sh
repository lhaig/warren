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

# Completion marker: ROOT.ok, a sibling of ROOT (never inside it, so it is
# not in the image).  install-root.sh removes it before it touches ROOT and
# writes it only after every check passed; make-image.sh refuses the default
# root without it, so a half-installed root is never imaged.
root_ok_clear() { rm -f -- "$1.ok"; }
root_ok_set() { : > "$1.ok"; }
# Is the marker required for ROOT?  REQUIRE_ROOT_OK=1/0 decides; unset, only
# the default /build/root needs it.
root_ok_needed() {
    case "${REQUIRE_ROOT_OK:-}" in
        1) return 0 ;;
        0) return 1 ;;
    esac
    [ "$1" = /build/root ]
}
root_ok_require() {
    if [ ! -f "$1.ok" ]; then
        echo "root: no completion marker $1.ok: $1 is missing or half-installed (run install-root.sh)" >&2
        return 1
    fi
}
